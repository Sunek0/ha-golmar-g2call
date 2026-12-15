"""Sesión de vídeo en vivo con el panel: negociación UST y transporte UDP.

No depende de Home Assistant: `tools/dev/kcp_live.py` usa este mismo código.

Orden, copiado de la app:

  1. Conexión UST (MQTT) abierta hasta el final.
  2. `register`, `sub-device-state` y `update-netinfo`: el panel necesita
     nuestra IP local para probar él la ruta LAN.
  3. Un solo `p2pconnect`. Uno previo «para despertarlo» abre en el panel una
     sesión fantasma que, al caducar a los 20 s, puede cortar la buena.
  4. Tests P2P hasta que el panel reconoce la sesión; vídeo; cierre ordenado.
"""

from __future__ import annotations

import asyncio
import logging
import random
import socket
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import quii, ust

_LOGGER = logging.getLogger(__name__)

MAX_DURATION = 90.0  # la app cierra el visionado a los 90 s (getPreviewTimeout)
PANEL_PORT = 50000
CONNECT_TIMEOUT = 60.0  # recién cerrada otra sesión hay que esperar unos 25 s
PUNCH_TIMEOUT = 10.0
FIRST_MEDIA_TIMEOUT = 15.0
STALL_TIMEOUT = 8.0
CLOSE_TIMEOUT = 2.0
TICK = 0.02
STUN_SERVER = ("stun.home-assistant.io", 3478)
STUN_TIMEOUT = 2.0
STUN_COOKIE = 0x2112A442
DEFAULT_ROUTE_PROBE = "192.0.2.1"  # no se le envía nada: solo elige la interfaz
KCP_PARAM = {
    "mode": "custom", "sndwnd": 150, "rcvwnd": 150, "nodelay": 2, "interval": 10, "resend": 2,
    "nc": 1, "rto": 10, "fastresend": 1, "mtu": 1400, "appCtrl": 0, "kcpVersion": "v1.0",
}

type Address = tuple[str, int]
type FrameHandler = Callable[[quii.Frame, float], None]
type Trace = Callable[[Address, Address, bytes], None]


class LiveError(Exception):
    """No se pudo abrir o mantener el vídeo en vivo."""


@dataclass(frozen=True, slots=True)
class MediaCredentials:
    """Claves de vídeo que da la nube para el panel (caducan a los pocos días)."""

    key: bytes
    dynamic_password: str
    expires: datetime | None = None

    def __repr__(self) -> str:  # que no acaben en un log
        return f"MediaCredentials(expires={self.expires})"


class _Endpoint(asyncio.DatagramProtocol):
    def __init__(self, handler: Callable[[bytes, Address], None]) -> None:
        self._handler = handler

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self._handler(data, addr[:2])

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP: %s", exc)


def local_address(remote: str) -> str:
    """IP propia con la que se llega a `remote` (no envía nada).

    Sin `remote` (aún no se conoce la IP del panel), la de la ruta por defecto.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((remote or DEFAULT_ROUTE_PROBE, 9))
        return probe.getsockname()[0]


def parse_stun(data: bytes, transaction: bytes) -> Address | None:
    """Dirección pública de una respuesta STUN (XOR-MAPPED-ADDRESS)."""
    if len(data) < 20 or data[4:20] != struct.pack(">I", STUN_COOKIE) + transaction:
        return None
    pos = 20
    while pos + 4 <= len(data):
        kind, size = struct.unpack_from(">HH", data, pos)
        if kind == 0x0020 and size >= 8 and pos + 12 <= len(data):
            port, host = struct.unpack_from(">HI", data, pos + 6)
            return socket.inet_ntoa(struct.pack(">I", host ^ STUN_COOKIE)), port ^ 0x2112
        pos += 4 + size + -size % 4
    return None


class PanelSession:
    """Un visionado: se abre con `run()` y termina solo o con `stop()`."""

    def __init__(
        self,
        *,
        client_id: str,
        device_uid: str,
        panel_host: str,
        credentials: MediaCredentials,
        fetch_param: Callable[[], Awaitable[str]],
        on_frame: FrameHandler,
        channel: int = quii.CHANNEL_MAIN_DOOR,
        local_port: int = 0,
        trace: Trace | None = None,
    ) -> None:
        self._client_id = client_id
        self._device_uid = device_uid
        self._panel_host = panel_host
        self._credentials = credentials
        self._fetch_param = fetch_param
        self._on_frame = on_frame
        self._channel = channel
        self._local_port = local_port
        self._trace = trace
        self._stop = asyncio.Event()
        self._transport: asyncio.DatagramTransport | None = None
        self._local: Address = ("0.0.0.0", 0)
        self._stun: tuple[bytes, asyncio.Future[Address]] | None = None
        self._last_media: float | None = None
        self._view_at = 0.0  # inicio de lo que se está viendo
        self.link: ust.UstLink | None = None
        self.quii: quii.LiveSession | None = None
        self.started_at: float | None = None

    def switch(self, channel: int) -> None:
        """Cambia de puerta sin cerrar la sesión; el límite de tiempo empieza de nuevo."""
        self._channel = channel
        self._last_media = None
        self._view_at = time.monotonic()
        if self.quii is not None:
            self.quii.switch(channel)

    def say(self, samples: bytes) -> None:
        """Audio (ley A, 8 kHz) para el altavoz de la puerta que se está viendo."""
        if self.quii is not None:
            self.quii.say(samples)

    def stop(self) -> None:
        """Pide el cierre ordenado; `run()` termina poco después."""
        self._stop.set()
        if self.link is not None:
            self.link.abort()

    async def run(self, max_duration: float = MAX_DURATION) -> str:
        """Abre el vídeo y lo mantiene; devuelve por qué ha terminado."""
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _Endpoint(self._receive), local_addr=("0.0.0.0", self._local_port)
        )
        try:
            sock = self._transport.get_extra_info("socket")
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            self._local = (local_address(self._panel_host), sock.getsockname()[1])
            self.link = await self._open_link()
            info = await self._negotiate(self.link)
            if info is None:
                return "cancelado"
            self.quii = quii.LiveSession(
                info,
                key=self._credentials.key,
                dynamic_password=self._credentials.dynamic_password,
                client_id=self._client_id,
                channel=self._channel,
            )
            await self._punch(info)
            if self._stop.is_set():
                return "cancelado"
            return await self._stream(info, min(max_duration, MAX_DURATION))
        finally:
            self._transport.close()
            if self.link is not None:
                await asyncio.shield(loop.run_in_executor(None, self.link.close))

    # -- negociación
    async def _open_link(self) -> ust.UstLink:
        param = await self._fetch_param()
        future = asyncio.get_running_loop().run_in_executor(
            None, ust.UstLink, self._client_id, param
        )
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            future.add_done_callback(_close_orphan)
            raise
        except OSError as err:
            raise LiveError(f"no se puede conectar con el servidor UST: {err}") from err

    async def _negotiate(self, link: ust.UstLink) -> quii.P2pInfo | None:
        public = await self._public_address() or ("", 0)
        link.publish("register", full=True, own=True)
        link.publish("sub-device-state", {"devid": [self._device_uid]}, full=True)
        await asyncio.sleep(0.5)
        link.publish(
            "update-netinfo",
            {
                "nettype": 4, "netsubtype": 0, "pub-ip": public[0], "pub-udpport": public[1],
                "loc-ip": [self._local[0]], "loc-udp-port": self._local[1],
            },
            full=True,
        )
        await asyncio.sleep(1.0)

        def make_request() -> dict[str, Any]:
            counter = random.randrange(1, 1000)  # nunca 0: es el de las sesiones fantasma
            flag_host, flag_port = public if public[0] else self._local
            return {
                "devid": self._device_uid,
                "session-flag": quii.session_flag(self._device_uid, flag_host, flag_port, counter),
                "requ-session-id": random.randrange(1, 0x10000) << 16 | counter,
                "force-trans": 0, "kcpParam": KCP_PARAM, "devTrans": {"monChn": -1},
            }

        connected = await asyncio.get_running_loop().run_in_executor(
            None, link.connect, self._device_uid, make_request, CONNECT_TIMEOUT
        )
        if self._stop.is_set():
            return None
        if connected is None:
            raise LiveError("el panel no responde a la petición de vídeo")
        request, answer = connected
        host = (answer.get("loc-ip") or [None])[0]
        if not host:
            raise LiveError("la respuesta del panel no trae su IP local")
        return quii.P2pInfo(
            flag=answer.get("session-flag") or request["session-flag"],
            resp_id=int(answer.get("resp-session-id") or 0) & 0xFFFFFFFF,
            requ_id=request["requ-session-id"],
            lan=(host, int(answer.get("loc-udpport") or PANEL_PORT)),
            public=_endpoint(answer.get("pub-ip"), answer.get("pub-udpport")),
            utd=_endpoint(answer.get("utd-pub-ip"), answer.get("utd-pub-udpport")),
        )

    async def _public_address(self) -> Address | None:
        """IP y puerto públicos de este socket; sin ellos también funciona la LAN."""
        loop = asyncio.get_running_loop()
        transaction = random.randbytes(12)
        self._stun = (transaction, loop.create_future())
        try:
            async with asyncio.timeout(STUN_TIMEOUT):
                found = await loop.getaddrinfo(
                    *STUN_SERVER, family=socket.AF_INET, type=socket.SOCK_DGRAM
                )
                request = struct.pack(">HHI", 0x0001, 0, STUN_COOKIE) + transaction
                self._transport.sendto(request, found[0][4])
                return await self._stun[1]
        except OSError as err:  # incluye TimeoutError
            _LOGGER.debug("STUN sin respuesta: %s", err)
            return None
        finally:
            self._stun = None

    async def _punch(self, info: quii.P2pInfo) -> None:
        """Tests P2P cada 200 ms, como la app, hasta que el panel nos reconoce."""
        deadline = time.monotonic() + PUNCH_TIMEOUT
        rounds = 0
        while not self._stop.is_set():
            self._send(info.lan, self.quii.connectivity_test(quii.TEST_LAN))
            if info.public:
                self._send(info.public, self.quii.connectivity_test(quii.TEST_PUBLIC))
            if info.utd and rounds % 5 == 0:
                self._send(info.utd, self.quii.connectivity_test(quii.TEST_UTD))
            rounds += 1
            await asyncio.sleep(0.2)
            if rounds >= 5 and self.quii.kcp.stats["test_replies"]:
                return
            if time.monotonic() > deadline:
                raise LiveError("el panel no responde por la red local")

    # -- vídeo
    async def _stream(self, info: quii.P2pInfo, max_duration: float) -> str:
        session = self.quii
        self.started_at = self._view_at = started = time.monotonic()
        session.start(started)
        probes = [(started + 0.05 + i * 0.03, size) for i, size in enumerate(range(500, 1401, 100))]
        while True:
            now = time.monotonic()
            while probes and now >= probes[0][0]:
                size = probes.pop(0)[1]
                nonce = random.randrange(0x10000)
                self._send(info.lan, quii.build_mtu_probe(info, size, quii.ms(time.time()), nonce))
            self._pump(now)
            viewed = now - self._view_at
            if session.main.closed and not session.switching:
                reason = "el panel cerró la conexión"
            elif self._stop.is_set():
                reason = "cerrado"
            elif viewed >= max_duration:
                reason = "límite de tiempo"
            elif self._last_media is None and viewed > FIRST_MEDIA_TIMEOUT:
                reason = "el panel no envía vídeo"
            elif self._last_media is not None and now - self._last_media > STALL_TIMEOUT:
                reason = "el vídeo se ha parado"
            else:
                await asyncio.sleep(TICK)
                continue
            break

        deadline = time.monotonic() + CLOSE_TIMEOUT
        session.close(time.monotonic(), time.time())
        while not session.closed and (now := time.monotonic()) < deadline:
            self._pump(now)
            await asyncio.sleep(TICK)
        if self._last_media is None and reason != "cerrado":
            raise LiveError(reason)
        return reason

    def _receive(self, data: bytes, address: Address) -> None:
        if self._trace:
            self._trace(address, self._local, data)
        if self._stun is not None:
            found = parse_stun(data, self._stun[0])
            if found and not self._stun[1].done():
                self._stun[1].set_result(found)
                return
        if self.quii is None:
            return
        now = time.monotonic()
        self.quii.receive(data, address, now, time.time())
        for frame in self.quii.frames:
            self._last_media = now
            self._on_frame(frame, now)
        self.quii.frames.clear()
        self._flush(now)

    def _pump(self, now: float) -> None:
        self.quii.tick(now, time.time())
        self._flush(now)

    def _flush(self, now: float) -> None:
        for address, datagram in self.quii.take_output(now):
            self._send(address, datagram)

    def _send(self, address: Address, datagram: bytes) -> None:
        if self._trace:
            self._trace(self._local, address, datagram)
        if self._transport is not None and not self._transport.is_closing():
            self._transport.sendto(datagram, address)

    @property
    def summary(self) -> dict[str, Any]:
        """Estado para diagnóstico, sin direcciones ni credenciales."""
        session = self.quii
        if session is None:
            return {}
        return {
            "kcp": dict(session.kcp.stats),
            "missing_segments": len(session.kcp.missing),
            "unacked": session.kcp.unacked,
            "voice_packets": session.voice_sent,
            "clean_close": session.closed and not session.closed_by_panel,
        }


def _endpoint(host: str | None, port: object) -> Address | None:
    return (host, int(port)) if host and port else None


def _close_orphan(future: asyncio.Future[ust.UstLink]) -> None:
    """La conexión terminó de abrirse después de cancelar la sesión."""
    if not future.cancelled() and future.exception() is None:
        asyncio.get_running_loop().run_in_executor(None, future.result().close)
