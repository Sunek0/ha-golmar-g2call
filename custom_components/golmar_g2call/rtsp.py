"""RTSP mínimo en 127.0.0.1 para go2rtc: imagen, sonido y el micrófono de vuelta.

Solo RTP dentro de la conexión TCP. El audio viaja tal como lo manda el panel
(G.711 ley A, 8 kHz), que los navegadores aceptan sin convertir. La pista de
hablar sigue el «backchannel» de ONVIF: se ofrece a quien la pide con `Require`.

go2rtc corta si pasa 5 s sin recibir nada y el panel puede tardar 40 en
despertar: mientras no hay imagen se le manda un informe RTCP vacío. Para hablar
con el vídeo ya en marcha abre otra conexión, solo con la pista de voz.
"""

from __future__ import annotations

import asyncio
import random
import re
import secrets
import struct
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

VIDEO, AUDIO, VOICE = "video", "audio", "voice"
H264, PCMA = 96, 8  # tipos de carga RTP
BACKCHANNEL = "www.onvif.org/ver20/backchannel"
MAX_PAYLOAD = 1400
IDLE_REPORT = 2.0
SETUP_TIMEOUT = 30.0  # entre peticiones, hasta que empieza a verse
AUDIO_RATE, CLOCK = 8000, 90_000
SLACK = AUDIO_RATE // 5  # 0,2 s de desfase admitido entre sonido e imagen

_SDP = """v=0
o=- 0 0 IN IP4 127.0.0.1
s=Golmar
c=IN IP4 0.0.0.0
t=0 0
a=control:*
m=video 0 RTP/AVP 96
a=rtpmap:96 H264/90000
a=fmtp:96 packetization-mode=1
a=recvonly
a=control:video
m=audio 0 RTP/AVP 8
a=rtpmap:8 PCMA/8000
a=recvonly
a=control:audio
"""
_SDP_VOICE = """m=audio 0 RTP/AVP 8
a=rtpmap:8 PCMA/8000
a=sendonly
a=control:voice
"""


@dataclass(frozen=True, slots=True)
class Media:
    """Una imagen, o un trozo de sonido, para todos los que miran."""

    payload: bytes
    pts: int  # en 1/90000 s
    is_audio: bool = False
    ts: bytes = b""  # la imagen en MPEG-TS, para quien mira por HTTP


type Feed = asyncio.Queue[Media | None]  # None: se acabó


class Viewing(Protocol):
    """Lo que esta conexión necesita del servidor de vídeo."""

    def door(self, ticket: str) -> int | None: ...
    def refusal(self, ticket: str) -> str: ...
    async def join(self, channel: int) -> Feed | None: ...
    def join_talk(self, channel: int) -> Feed | None: ...
    def leave(self, feed: Feed) -> None: ...
    def say(self, channel: int, samples: bytes) -> None: ...


# ------------------------------------------------------------------------- RTP
def nal_units(picture: bytes) -> list[bytes]:
    """Unidades de una imagen Annex B, sin los códigos de inicio."""
    units = (unit.rstrip(b"\0") for unit in picture.split(b"\0\0\1")[1:])
    return [unit for unit in units if unit]


def rtp_payload(packet: bytes) -> bytes:
    """Carga de un paquete RTP; vacía si no es válido."""
    if len(packet) < 12 or packet[0] >> 6 != 2:
        return b""
    start = 12 + 4 * (packet[0] & 0x0F)
    if packet[0] & 0x10:
        if len(packet) < start + 4:
            return b""
        start += 4 + 4 * struct.unpack_from(">H", packet, start + 2)[0]
    return packet[start : len(packet) - (packet[-1] if packet[0] & 0x20 else 0)]


class RtpTrack:
    """Paquetes RTP de una pista, con la cabecera de 4 bytes que llevan por TCP."""

    def __init__(self, channel: int, payload_type: int) -> None:
        self.channel = channel
        self._type = payload_type
        self._seq = random.randrange(0x10000)
        self._ssrc = random.randrange(1, 0x1_0000_0000)
        self._origin = random.randrange(1, 0x8000_0000)  # ffmpeg toma el 0 por «sin hora»
        self._next: int | None = None  # marca de tiempo del próximo sonido

    def encode(self, media: Media) -> bytes:
        return self._sound(media) if media.is_audio else self._picture(media)

    def report(self) -> bytes:
        """Informe RTCP sin contenido: solo dice que la conexión sigue viva."""
        return struct.pack(">BBHBBHI", 0x24, self.channel + 1, 8, 0x80, 201, 1, self._ssrc)

    def _packet(self, payload: bytes, stamp: int, *, marker: bool) -> bytes:
        head = struct.pack(
            ">BBHBBHII", 0x24, self.channel, 12 + len(payload), 0x80, marker << 7 | self._type,
            self._seq, self._origin + stamp & 0xFFFFFFFF, self._ssrc,
        )
        self._seq = (self._seq + 1) & 0xFFFF
        return head + payload

    def _picture(self, media: Media) -> bytes:
        payloads: list[bytes] = []
        for unit in nal_units(media.payload):
            if len(unit) <= MAX_PAYLOAD:
                payloads.append(unit)
                continue
            indicator, kind = unit[0] & 0xE0 | 28, unit[0] & 0x1F  # FU-A
            parts = range(1, len(unit), MAX_PAYLOAD - 2)
            for start in parts:
                edge = (start == parts[0]) << 7 | (start == parts[-1]) << 6
                piece = unit[start : start + MAX_PAYLOAD - 2]
                payloads.append(bytes([indicator, edge | kind]) + piece)
        last = len(payloads) - 1
        return b"".join(
            self._packet(payload, media.pts, marker=number == last)
            for number, payload in enumerate(payloads)
        )

    def _sound(self, media: Media) -> bytes:
        stamp = media.pts * AUDIO_RATE // CLOCK
        if self._next is not None:
            ahead = self._next - stamp
            if ahead > SLACK:
                return b""  # al empezar, el panel suelta de golpe lo que tenía guardado
            if ahead > -SLACK:
                stamp = self._next  # seguido, sin el temblor del reloj del panel
        self._next = stamp + len(media.payload)
        return self._packet(media.payload, stamp, marker=True)


# ------------------------------------------------------------------------ RTSP
@dataclass(frozen=True, slots=True)
class Request:
    method: str
    ticket: str
    track: str
    headers: dict[str, str]

    @classmethod
    def parse(cls, head: bytes) -> Request:
        first, *lines = head.decode("utf-8", "replace").split("\r\n")
        method, target, _version = first.split(" ", 2)
        ticket, _, track = urlsplit(target).path.strip("/").partition("/")
        pairs = (line.partition(":") for line in lines if ":" in line)
        headers = {name.strip().lower(): value.strip() for name, _, value in pairs}
        return cls(method, ticket, track, headers)


class RtspConnection:
    """Una conexión: quien mira, quien habla o las dos cosas."""

    def __init__(
        self, viewing: Viewing, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._viewing = viewing
        self._reader = reader
        self._writer = writer
        self._session = secrets.token_hex(8)
        self._tracks: dict[str, int] = {}  # pista -> canal dentro de la conexión
        self._door: int | None = None
        self._feed: Feed | None = None
        self._sender: asyncio.Task[None] | None = None

    async def serve(self, head: bytes) -> None:
        """Atiende desde la primera petición, ya leída, hasta que se cierra."""
        try:
            while await self._answer(Request.parse(head)):
                head = await self._next_request()
        finally:
            if self._feed is not None:
                self._viewing.leave(self._feed)
            if self._sender is not None:
                self._sender.cancel()
                await asyncio.gather(self._sender, return_exceptions=True)

    async def _next_request(self) -> bytes:
        """Siguiente petición; por el camino recoge lo que se va diciendo."""
        while True:
            async with asyncio.timeout(None if self._sender else SETUP_TIMEOUT):
                first = await self._reader.readexactly(1)
                if first == b"$":
                    channel, size = struct.unpack(">BH", await self._reader.readexactly(3))
                    packet = await self._reader.readexactly(size)
                else:
                    return first + await self._reader.readuntil(b"\r\n\r\n")
            if self._sender and self._door is not None and channel == self._tracks.get(VOICE):
                self._viewing.say(self._door, rtp_payload(packet))

    async def _answer(self, request: Request) -> bool:
        """Contesta; devuelve si la conexión sigue."""
        if size := int(request.headers.get("content-length", 0)):
            await self._reader.readexactly(size)
        if request.method in ("OPTIONS", "GET_PARAMETER", "SET_PARAMETER"):
            public = "OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, TEARDOWN"
            return await self._reply(request, "200 OK", {"Public": public})
        if request.method == "TEARDOWN":
            await self._reply(request, "200 OK")
            return False
        door = self._viewing.door(request.ticket)
        if door is None:
            await self._reply(request, self._viewing.refusal(request.ticket))
            return False
        if request.method == "DESCRIBE":
            sdp = _SDP + (_SDP_VOICE if BACKCHANNEL in request.headers.get("require", "") else "")
            return await self._reply(
                request, "200 OK", {"Content-Type": "application/sdp"},
                sdp.replace("\n", "\r\n").encode(),
            )
        if request.method not in ("SETUP", "PLAY"):
            return await self._reply(request, "405 Method Not Allowed")
        if self._sender is not None:
            return await self._reply(request, "455 Method Not Valid in This State")
        if request.method == "SETUP":
            return await self._setup(request)
        return await self._play(request, door)

    async def _setup(self, request: Request) -> bool:
        transport = request.headers.get("transport", "")
        if request.track not in (VIDEO, AUDIO, VOICE):
            return await self._reply(request, "404 Not Found")
        if "RTP/AVP/TCP" not in transport:
            return await self._reply(request, "461 Unsupported Transport")
        asked = re.search(r"interleaved=(\d+)", transport)
        channel = int(asked[1]) if asked else 2 * len(self._tracks)
        if channel > 254 or channel in self._tracks.values():
            return await self._reply(request, "461 Unsupported Transport")
        self._tracks[request.track] = channel
        chosen = f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1}"
        return await self._reply(request, "200 OK", {"Transport": chosen})

    async def _play(self, request: Request, door: int) -> bool:
        watching = VIDEO in self._tracks or AUDIO in self._tracks
        if watching:
            self._feed = await self._viewing.join(door)
        elif VOICE in self._tracks:  # hablar no abre el panel por sí solo
            self._feed = self._viewing.join_talk(door)
        if self._feed is None:
            return await self._reply(request, "455 Method Not Valid in This State")
        self._door = door
        await self._reply(request, "200 OK", {"Range": "npt=0-"})
        self._sender = asyncio.create_task(self._send(self._feed), name="golmar_rtsp")
        return True

    async def _send(self, feed: Feed) -> None:
        tracks = {
            is_audio: RtpTrack(self._tracks[name], kind)
            for name, kind, is_audio in ((VIDEO, H264, False), (AUDIO, PCMA, True))
            if name in self._tracks
        }
        alive = next(iter(tracks.values()), None) or RtpTrack(self._tracks[VOICE], PCMA)
        try:
            while True:
                try:
                    media = await asyncio.wait_for(feed.get(), IDLE_REPORT)
                except TimeoutError:
                    self._writer.write(alive.report())
                else:
                    if media is None:
                        return
                    if track := tracks.get(media.is_audio):
                        self._writer.write(track.encode(media))
                await self._writer.drain()
        except OSError:
            pass  # se ha ido; lo nota quien lee
        finally:
            self._writer.close()

    async def _reply(
        self, request: Request, status: str, headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> bool:
        lines = [f"RTSP/1.0 {status}", f"CSeq: {request.headers.get('cseq', '0')}"]
        if self._tracks:
            lines.append(f"Session: {self._session};timeout=60")
        lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
        lines.append(f"Content-Length: {len(body)}")
        self._writer.write("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
        await self._writer.drain()
        return True
