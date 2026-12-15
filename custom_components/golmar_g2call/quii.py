"""Protocolo de vídeo en vivo del panel: P2P + KCP + QUII, sin sockets.

Todo lo de aquí sale de comparar byte a byte tres capturas de la app oficial
(`work/captures/app_live_90s.pcap`, `app_resume_30s.pcap` y la del 2026-11-05 de
madrugada). `LiveSession` recibe datagramas y devuelve los que hay que enviar;
no abre sockets ni lee el reloj, así que se puede probar contra las capturas.

Capas, de fuera adentro:

  RBUDP (28 B) ─┬─ tests P2P de 164 B (conectividad y latidos)
                └─ KCP estándar ── RB (conexiones virtuales) ── QUII (AES-CBC)

Dos conexiones virtuales por sesión: `main` (fastplay, media) y `setup`
(setup, play2, resume), que es la de hablar: por ella va nuestra voz. Las dos se
abren con su propio connect.
"""

from __future__ import annotations

import hashlib
import ipaddress
import random
import struct
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"\xc1\xef\xab\xff"
RB_MAGIC = b"\xff\xff\xff\xff"
IV = b"0" * 16  # 16 caracteres ASCII '0', no ceros binarios

# --- KCP
CMD_PUSH, CMD_ACK, CMD_WASK, CMD_WINS = 0x51, 0x52, 0x53, 0x54
KCP_HDR = struct.Struct("<IBBHIIII")  # conv cmd frg wnd ts sn una len
RCV_WND = 1024
MTU = 1400

# --- RB (conexiones virtuales)
RB_CONNECT, RB_DISCONNECT, RB_DATA = 0x120101, 0x120102, 0x120103

# --- QUII
T_KEEPALIVE, T_STOP, T_PLAY2, T_RESUME, T_RESUME2 = 0x00, 0x07, 0x0B, 0x0C, 0x0D
T_SETUP, T_FASTPLAY, T_TRANSPARENT = 0xA9, 0xAA, 0xFE
MEDIA_TYPES = (0xA0, 0xA1, 0xA2, 0xA3)
T_VOICE = 0xA2  # lo que se dice desde aquí, por la conexión `setup`
CONTROL_TYPES = (
    T_KEEPALIVE, 0x05, T_STOP, 0x08, T_PLAY2, T_RESUME, T_RESUME2, 0x0E, T_FASTPLAY, T_TRANSPARENT,
)
# Puertas según get.device.attachInfo; la misma numeración que al abrirlas.
CHANNEL_MAIN_DOOR, CHANNEL_PORTAL = 9, 1
SETUP_PACKET = bytes([T_SETUP]) + bytes(8) + b"\x02" + bytes(22)

# --- Tests P2P
TEST_PUBLIC, TEST_UTD, TEST_LAN = 0, 1, 2
HEARTBEAT_LAN, HEARTBEAT_ALL = 102, 200

KEEPALIVE_EVERY = 10.0
HEARTBEAT_EVERY = 2.0
PUBLIC_TEST_EVERY = 4.0
SWITCH_PAUSE = 2.0  # entre cerrar un visionado y abrir otro; la app espera 1,9 s

# --- Audio: G.711 ley A, 8 kHz, mono, en los dos sentidos
SAMPLE_RATE = 8000  # también bytes por segundo
VOICE_FRAME = 320  # 40 ms, como la app al hablar
VOICE_BUFFER = SAMPLE_RATE  # 1 s: si se acumula más, se descarta lo más antiguo
VOICE_MAX_UNACKED = 64  # con la red atascada, la voz espera


def ms(now: float) -> int:
    return int(now * 1000) & 0xFFFFFFFF


# ------------------------------------------------------------------ cifrado QUII
def _aes(key: bytes, data: bytes, *, encrypt: bool) -> bytes:
    """AES-CBC; el resto no múltiplo de 16 viaja en claro."""
    size = len(data) - len(data) % 16
    if not size:
        return data
    cipher = Cipher(algorithms.AES(key), modes.CBC(IV))
    ctx = cipher.encryptor() if encrypt else cipher.decryptor()
    return ctx.update(data[:size]) + ctx.finalize() + data[size:]


def decrypt(key: bytes, data: bytes) -> bytes:
    return _aes(key, data, encrypt=False)


def seal(
    key: bytes,
    kind: int,
    text: bytes = b"",
    *,
    timestamp: int,
    tail: bytes | None = None,
    clear_header: bool = False,
) -> bytes:
    """Mensaje de control: cabecera + texto + SHA-256(cabecera + texto) + ceros.

    El SHA cubre la hora de la cabecera: un mensaje guardado no se puede
    «refrescar» cambiando solo la hora, hay que volver a sellarlo.
    `tail` son los bytes desde +0x0b; por defecto, la longitud del texto.
    """
    size = len(text) + 32
    size += -size % 16
    header = bytearray(32)
    header[0] = kind
    struct.pack_into("<QH", header, 1, timestamp, size)
    tail = struct.pack("<H", len(text)) if tail is None else tail
    header[0x0B : 0x0B + len(tail)] = tail
    head = bytes(header)
    body = (text + hashlib.sha256(head + text).digest()).ljust(size, b"\0")
    return (head if clear_header else _aes(key, head, encrypt=True)) + _aes(key, body, encrypt=True)


def login_text(dynamic_password: str, client_id: str) -> bytes:
    return f"adminapp&&{dynamic_password}\0G0053A0053\0clientid={client_id}\0".encode()


def build_fastplay(key: bytes, login: bytes, timestamp: int, channel: int) -> bytes:
    tail = struct.pack("<HHBB", len(login), channel, 1, 1)
    return seal(key, T_FASTPLAY, login, timestamp=timestamp, tail=tail, clear_header=True)


def build_play2(key: bytes, login: bytes, timestamp: int) -> bytes:
    tail = struct.pack("<HH", len(login), 0xFFFF)
    return seal(key, T_PLAY2, login, timestamp=timestamp, tail=tail)


def build_resume(key: bytes, timestamp: int) -> bytes:
    """El «0x0C de 128 B» son dos mensajes pegados: 0x0C (8000 Hz) y 0x0D."""
    first = struct.pack("<HHH", 0xFFFF, 1, 8000)
    second = struct.pack("<HH", 0xFFFF, 1)
    return seal(key, T_RESUME, timestamp=timestamp, tail=first) + seal(
        key, T_RESUME2, timestamp=timestamp, tail=second
    )


def build_transparent(key: bytes, command: int, timestamp: int) -> bytes:
    tail = struct.pack("<HH", 1, command)
    return seal(key, T_TRANSPARENT, b"\0", timestamp=timestamp, tail=tail)


def build_voice(key: bytes, samples: bytes, timestamp: int) -> bytes:
    """Audio hacia el panel (`CQUIITalk::OnSendData`, formato compacto).

    Solo se cifran la cabecera y los primeros 32 bytes del cuerpo.
    """
    # 0x0e = ley A, 2 = 8000 Hz
    body = b"\0\0\1\xf0\x0e\x02" + struct.pack("<H", len(samples)) + samples
    header = bytes([T_VOICE]) + struct.pack("<QHI", timestamp, 32, len(body))
    sealed = _aes(key, header.ljust(32, b"\0"), encrypt=True)
    return sealed + _aes(key, body[:32], encrypt=True) + body[32:]


@dataclass(slots=True)
class QuiiMessage:
    kind: int
    header: bytes
    body: bytes  # ya descifrado

    @property
    def command(self) -> int:
        """Subcomando de los 0xFE."""
        return struct.unpack_from("<H", self.header, 0x0D)[0]


class QuiiStream:
    """Cada conexión virtual es un flujo continuo de mensajes QUII pegados."""

    def __init__(self, key: bytes) -> None:
        self._key = key
        self._buffer = bytearray()
        self.desyncs = 0

    def feed(self, data: bytes) -> list[QuiiMessage]:
        self._buffer += data
        out: list[QuiiMessage] = []
        while len(self._buffer) >= 32:
            raw = bytes(self._buffer[:32])
            if raw[0] == T_SETUP and not any(raw[1:9]):  # único mensaje en claro
                out.append(QuiiMessage(T_SETUP, raw, b""))
                del self._buffer[:32]
                continue
            header = decrypt(self._key, raw)
            kind = header[0]
            if kind in MEDIA_TYPES:
                length = struct.unpack_from("<I", header, 0x0B)[0]
            elif kind in CONTROL_TYPES:
                length = struct.unpack_from("<H", header, 0x09)[0]
            else:
                self.desyncs += 1
                self._buffer.clear()
                break
            if len(self._buffer) < 32 + length:
                break
            body = bytes(self._buffer[32 : 32 + length])
            del self._buffer[: 32 + length]
            out.append(QuiiMessage(kind, header, self._open(kind, header, body)))
        return out

    def _open(self, kind: int, header: bytes, body: bytes) -> bytes:
        if kind not in MEDIA_TYPES:
            return decrypt(self._key, body)
        envelope = struct.unpack_from("<H", header, 0x09)[0]
        offset = struct.unpack_from("<H", header, 0x10)[0]
        if envelope:
            body = decrypt(self._key, body[:envelope]) + body[envelope:]
        media = body[offset:]
        return decrypt(self._key, media) if header[0x0F] else media


@dataclass(slots=True)
class Frame:
    kind: int  # 0xE1 clave, 0xE0 intermedio, 0xE3 audio
    codec: int
    width: int
    height: int
    payload: bytes
    stamp: float = 0.0  # reloj del panel, en segundos

    @property
    def is_video(self) -> bool:
        return self.kind in (0xE0, 0xE1) and self.height > 0

    @property
    def is_key(self) -> bool:
        return self.kind == 0xE1

    @property
    def is_audio(self) -> bool:
        """Ley A a 8 kHz, lo único que manda el panel (el ancho es la frecuencia)."""
        return self.kind == 0xE3 and self.codec == 4 and self.width == SAMPLE_RATE


def iter_frames(media: bytes) -> Iterator[Frame]:
    """CFramePack: 00 00 01 E? · longitud u32 · … · codec · ancho · alto · datos."""
    pos = 0
    while pos + 0x14 <= len(media):
        if media[pos : pos + 3] != b"\0\0\1" or not 0xE0 <= media[pos + 3] <= 0xEC:
            pos = media.find(b"\0\0\1", pos + 1)
            if pos < 0:
                return
            continue
        length = struct.unpack_from("<I", media, pos + 4)[0]
        if not 0 < length <= len(media) - pos - 0x14:
            pos += 1
            continue
        width, height = struct.unpack_from("<HH", media, pos + 0x10)
        seconds, millis = struct.unpack_from("<IH", media, pos + 8)
        start = pos + 0x14
        yield Frame(
            media[pos + 3], media[pos + 0x0E], width, height, media[start : start + length],
            seconds + millis / 1000,
        )
        pos = start + length


# --------------------------------------------------------------------------- KCP
@dataclass(slots=True)
class _Outgoing:
    sn: int
    payload: bytes
    sent_at: float = -1.0
    rto: float = 0.2
    tries: int = 0


class KcpLink:
    """KCP fiable en los dos sentidos (ACK con eco de `ts`, `una` contigua)."""

    def __init__(self, conv: int) -> None:
        self.conv = conv
        self._snd_nxt = 0
        self._unacked: list[_Outgoing] = []
        self._rcv_nxt = 0
        self._reorder: dict[int, tuple[int, bytes]] = {}
        self._partial: list[bytes] = []
        self._acks: list[tuple[int, int]] = []
        self._window_probe = False
        self.stats: Counter[str] = Counter()
        self.max_reorder = 0

    @property
    def rcv_nxt(self) -> int:
        return self._rcv_nxt

    @property
    def unacked(self) -> int:
        return len(self._unacked)

    @property
    def missing(self) -> list[int]:
        """Segmentos que faltan por delante de los ya recibidos."""
        end = max(self._reorder, default=self._rcv_nxt)
        return [sn for sn in range(self._rcv_nxt, end) if sn not in self._reorder]

    def send(self, payload: bytes) -> int:
        sn = self._snd_nxt
        self._snd_nxt += 1
        self._unacked.append(_Outgoing(sn, payload))
        return sn

    def receive(self, datagram: bytes) -> list[bytes]:
        """Procesa **todos** los segmentos del datagrama; devuelve mensajes completos."""
        out: list[bytes] = []
        pos = 0x1C
        while pos + KCP_HDR.size <= len(datagram):
            conv, cmd, frg, _wnd, ts, sn, una, size = KCP_HDR.unpack_from(datagram, pos)
            pos += KCP_HDR.size
            if conv != self.conv or pos + size > len(datagram):
                self.stats["malformed"] += 1
                break
            payload = datagram[pos : pos + size]
            pos += size
            self._unacked = [seg for seg in self._unacked if seg.sn >= una]
            if cmd == CMD_PUSH:
                self._push(sn, frg, ts, payload, out)
            elif cmd == CMD_ACK:
                self._unacked = [seg for seg in self._unacked if seg.sn != sn]
            elif cmd == CMD_WASK:
                self._window_probe = True
        return out

    def _push(self, sn: int, frg: int, ts: int, payload: bytes, out: list[bytes]) -> None:
        self.stats["pushes"] += 1
        if sn >= self._rcv_nxt + RCV_WND:
            return
        self._acks.append((sn, ts))
        if sn < self._rcv_nxt or sn in self._reorder:
            self.stats["duplicates"] += 1
            return
        if sn > self._rcv_nxt:
            self.stats["out_of_order"] += 1
        self._reorder[sn] = (frg, payload)
        self.max_reorder = max(self.max_reorder, len(self._reorder))
        while self._rcv_nxt in self._reorder:
            frg, payload = self._reorder.pop(self._rcv_nxt)
            self._rcv_nxt += 1
            self._partial.append(payload)
            if frg == 0:
                out.append(b"".join(self._partial))
                self._partial.clear()

    def flush(self, now: float) -> list[bytes]:
        """Datagramas pendientes: ACKs, envíos nuevos y retransmisiones."""
        wnd = RCV_WND - len(self._reorder)
        segments = [
            KCP_HDR.pack(self.conv, CMD_ACK, 0, wnd, ts, sn, self._rcv_nxt, 0)
            for sn, ts in self._acks
        ]
        self._acks.clear()
        if self._window_probe:
            segments.append(
                KCP_HDR.pack(self.conv, CMD_WINS, 0, wnd, ms(now), 0, self._rcv_nxt, 0)
            )
            self._window_probe = False
        for seg in self._unacked:
            if seg.tries and now - seg.sent_at < seg.rto:
                continue
            if seg.tries:
                self.stats["retransmits"] += 1
                seg.rto = min(seg.rto * 1.5, 2.0)
            seg.tries += 1
            seg.sent_at = now
            head = KCP_HDR.pack(
                self.conv, CMD_PUSH, 0, wnd, ms(now), seg.sn, self._rcv_nxt, len(seg.payload)
            )
            segments.append(head + seg.payload)
        datagrams: list[bytes] = []
        chunk = b""
        for segment in segments:
            if chunk and len(chunk) + len(segment) > MTU:
                datagrams.append(self._wrap(chunk))
                chunk = b""
            chunk += segment
        if chunk:
            datagrams.append(self._wrap(chunk))
        return datagrams

    def _wrap(self, body: bytes) -> bytes:
        header = bytearray(0x1C)
        header[:4] = MAGIC
        struct.pack_into("<I", header, 0x08, self.conv)
        struct.pack_into("<I", header, 0x14, 0x0101)
        struct.pack_into("<H", header, 0x1A, 0x1C + len(body))
        return bytes(header) + body


# ---------------------------------------------------------------------------- RB
def rb_connect(src: int) -> bytes:
    packet = bytearray(0x4C)
    packet[:4] = RB_MAGIC
    struct.pack_into("<I", packet, 0x04, len(packet))
    packet[0x11] = 1
    struct.pack_into("<I", packet, 0x14, RB_CONNECT)
    struct.pack_into("<II", packet, 0x24, 0x24, src)
    return bytes(packet)


def rb_disconnect(src: int, dest: int) -> bytes:
    packet = bytearray(0x30)
    packet[:4] = RB_MAGIC
    struct.pack_into("<I", packet, 0x04, len(packet))
    packet[0x11] = 1
    struct.pack_into("<I", packet, 0x14, RB_DISCONNECT)
    struct.pack_into("<III", packet, 0x24, 8, dest, src)
    return bytes(packet)


def rb_data(src: int, dest: int, seq: int, payload: bytes) -> bytes:
    """`seq` cuenta los mensajes de cada conexión virtual, desde 0."""
    packet = bytearray(0x38)
    packet[:4] = RB_MAGIC
    struct.pack_into("<I", packet, 0x04, 0x38 + len(payload))
    packet[0x11] = 1
    struct.pack_into("<II", packet, 0x14, RB_DATA, seq)
    struct.pack_into("<IIII", packet, 0x24, 0x10 + len(payload), dest, src, len(payload))
    return bytes(packet) + payload


# --------------------------------------------------------------------- tests P2P
@dataclass(slots=True)
class P2pInfo:
    """Datos de la respuesta a `p2pconnect`."""

    flag: str
    resp_id: int  # id de sesión del panel
    requ_id: int  # id de sesión nuestro
    lan: tuple[str, int]
    public: tuple[str, int] | None = None
    utd: tuple[str, int] | None = None

    @property
    def conv(self) -> int:
        """Comprobado en las cuatro trazas de la app."""
        return (self.requ_id & 0xFFFF) << 16 | (self.resp_id & 0xFFFF)


def session_flag(
    device_uid: str, host: str, port: int, counter: int, rng: random.Random | None = None
) -> str:
    """`P2PManager::CreateSessionFlag`: 45 caracteres + IP, puerto y contador.

    Son 63: el panel guarda 64 bytes con el NUL final. Con 64 recorta el último
    y deja de reconocer nuestros latidos. La app pone su IP y puerto públicos.
    """
    rng = rng or random.Random()
    base = f"{int(ipaddress.IPv4Address(host)):08x}{port:05d}{counter:05d}"
    hidden = device_uid[4:]
    prefix = [chr(ord("a") + rng.randrange(25)) for _ in range(63 - len(base))]
    for position, char in zip(sorted(rng.sample(range(len(prefix)), len(hidden))), hidden):
        prefix[position] = char
    return "".join(prefix) + base


def build_mtu_probe(info: P2pInfo, size: int, clock: int, nonce: int) -> bytes:
    """Sondas de 500 a 1400 B que la app manda nada más conectar."""
    packet = bytearray(0xA4 + size - 0x88)
    packet[:4] = MAGIC
    struct.pack_into("<H", packet, 0x1A, 0x20)
    packet[0x1C:0x20] = RB_MAGIC
    struct.pack_into("<I", packet, 0x20, size)
    struct.pack_into("<HH", packet, 0x2A, nonce, 0x0100)
    struct.pack_into("<I", packet, 0x30, 0x00120002)
    struct.pack_into("<I", packet, 0x38, clock & 0xFFFFFFFF)
    struct.pack_into("<I", packet, 0x40, size - 0x28)
    packet[0x44:0x84] = info.flag.encode().ljust(64, b"\0")
    struct.pack_into("<II", packet, 0x84, info.resp_id, info.requ_id)
    struct.pack_into("<I", packet, 0xA0, 0x12C)
    packet[0xA4:] = b"\xbb" * (len(packet) - 0xA4)
    return bytes(packet)


def is_kcp(datagram: bytes) -> bool:
    """Los paquetes P2P llevan ff ff ff ff donde KCP lleva el `conv`."""
    return (
        len(datagram) >= 0x34
        and datagram[:4] == MAGIC
        and datagram[0x1C:0x20] != RB_MAGIC
        and CMD_PUSH <= datagram[0x20] <= CMD_WINS
    )


def is_test(datagram: bytes) -> bool:
    return (
        len(datagram) == 0xA4
        and datagram[:4] == MAGIC
        and datagram[0x30:0x34] == b"\x02\x00\x12\x00"
    )


def build_p2p_test(
    info: P2pInfo, test_id: int, counter: int, endpoint: tuple[str, int] | None, nonce: int = 0
) -> bytes:
    """Test de conectividad (con destino) o latido (sin él; `counter` = reloj en ms)."""
    if len(info.flag) > 63:
        raise ValueError("el session-flag no puede pasar de 63 caracteres")
    packet = bytearray(0xA4)
    packet[:4] = MAGIC
    struct.pack_into("<H", packet, 0x1A, len(packet))
    packet[0x1C:0x20] = RB_MAGIC
    struct.pack_into("<I", packet, 0x20, 0x88)
    struct.pack_into("<H", packet, 0x2A, nonce)
    packet[0x2D] = 1
    struct.pack_into("<I", packet, 0x30, 0x00120002)
    struct.pack_into("<I", packet, 0x38, counter & 0xFFFFFFFF)
    struct.pack_into("<I", packet, 0x40, 0x60)
    packet[0x44:0x84] = info.flag.encode().ljust(64, b"\0")[:64]
    struct.pack_into("<II", packet, 0x84, info.resp_id, info.requ_id)
    if endpoint:
        packet[0x8C:0x9C] = endpoint[0].encode().ljust(16, b"\0")
        struct.pack_into("<H", packet, 0x9C, endpoint[1])
    struct.pack_into("<I", packet, 0xA0, test_id)
    return bytes(packet)


def reply_to_test(datagram: bytes) -> bytes | None:
    """El panel (y el UTD) también prueban: se devuelve su paquete marcado."""
    if not is_test(datagram) or datagram[0x2E]:
        return None
    return datagram[:0x2E] + b"\x01" + datagram[0x2F:]


# ------------------------------------------------------------------------ sesión
@dataclass
class _Channel:
    name: str
    src: int
    stream: QuiiStream
    dest: int | None = None
    seq: int = 0
    keepalive_at: float | None = None
    closed: bool = False
    talk: bool = False  # el panel acepta audio por aquí
    received: Counter[int] = field(default_factory=Counter)
    consumed: int = 0  # bytes nuestros que el panel dice haber leído
    sent: int = 0


class LiveSession:
    """Sesión de vídeo completa sobre un P2P ya negociado."""

    def __init__(
        self,
        info: P2pInfo,
        *,
        key: bytes,
        dynamic_password: str,
        client_id: str,
        channel: int = CHANNEL_MAIN_DOOR,
        src: int = 0x04000104,
        rng: random.Random | None = None,
    ) -> None:
        self.info = info
        self.kcp = KcpLink(info.conv)
        self.main = _Channel("main", src, QuiiStream(key))
        self.setup = _Channel("setup", src + 1, QuiiStream(key))
        self.frames: list[Frame] = []
        self.events: list[dict] = []
        self.closed_by_panel = False
        self._key = key
        self._login = login_text(dynamic_password, client_id)
        self._channel = self._wanted = channel
        self._reopen_at: float | None = None
        self._rng = rng or random.Random()
        self._counter = 0
        self._next_heartbeat: float | None = None
        self._next_public = 0.0
        self._queries: list[tuple[float, int]] = []
        self._voice = bytearray()
        self._voice_at = 0.0
        self.voice_sent = 0
        self._out: list[tuple[tuple[str, int], bytes]] = []

    # -- API
    def start(self, now: float) -> None:
        """Abre las dos conexiones virtuales en el mismo datagrama, como la app."""
        self.kcp.send(rb_connect(self.main.src))
        self.kcp.send(rb_connect(self.setup.src))
        self._next_heartbeat = now + HEARTBEAT_EVERY
        self._next_public = now + PUBLIC_TEST_EVERY
        self._event(now, "connect", conv=hex(self.info.conv))

    def receive(self, datagram: bytes, address: tuple[str, int], now: float, wall: float) -> None:
        reply = reply_to_test(datagram)
        if reply is not None:
            self._out.append((address, reply))
            self.kcp.stats["panel_tests"] += 1
            return
        if not is_kcp(datagram):
            if is_test(datagram):
                # 0x9e = 1: el panel aún no conoce la sesión (no ha visto el p2pconnect)
                self.kcp.stats["unknown_replies" if datagram[0x9E] else "test_replies"] += 1
            return
        for message in self.kcp.receive(datagram):
            self._on_rb(message, now, wall)

    def switch(self, channel: int) -> None:
        """Pasa a otra puerta sin soltar el P2P; `tick` hace el cambio."""
        self._wanted = channel

    @property
    def switching(self) -> bool:
        """Cambiando de puerta: lo que llegue aún es de la anterior."""
        return self._reopen_at is not None or self._channel != self._wanted

    @property
    def can_talk(self) -> bool:
        """El panel ha aceptado nuestra petición de hablar en esta puerta."""
        return self.setup.talk and self.setup.keepalive_at is not None and not self.switching

    def say(self, samples: bytes) -> None:
        """Encola audio (ley A, 8 kHz) para el altavoz; `tick` lo manda a su ritmo."""
        self._voice += samples
        del self._voice[: max(len(self._voice) - VOICE_BUFFER, 0)]

    def tick(self, now: float, wall: float) -> None:
        self._tick_switch(now, wall)
        self._tick_voice(now, wall)
        for channel in (self.main, self.setup):
            if channel.keepalive_at is not None and now >= channel.keepalive_at:
                channel.keepalive_at = now + KEEPALIVE_EVERY
                self._send(channel, seal(self._key, T_KEEPALIVE, timestamp=int(wall)), now, "0x00")
        while self._queries and now >= self._queries[0][0]:
            _at, command = self._queries.pop(0)
            packet = build_transparent(self._key, command, int(wall))
            self._send(self.main, packet, now, f"0xfe/{command}")
        if self._next_heartbeat is not None and now >= self._next_heartbeat:
            self._next_heartbeat += HEARTBEAT_EVERY
            for test_id in (HEARTBEAT_ALL, HEARTBEAT_LAN):
                self._out.append(
                    (self.info.lan, build_p2p_test(self.info, test_id, ms(now), None))
                )
            if self.info.utd:
                beat = build_p2p_test(self.info, HEARTBEAT_ALL, ms(now), None)
                self._out.append((self.info.utd, beat))
        if self.info.public and self._next_heartbeat is not None and now >= self._next_public:
            self._next_public = now + PUBLIC_TEST_EVERY
            self._out.append((self.info.public, self.connectivity_test(TEST_PUBLIC)))

    def close(self, now: float, wall: float) -> None:
        """Cierre ordenado y definitivo."""
        self._wanted, self._reopen_at = self._channel, None
        self._hang_up(now, wall)

    def _hang_up(self, now: float, wall: float) -> None:
        """Stop + disconnect en **las dos** conexiones."""
        for channel in (self.setup, self.main):
            if channel.dest is None or channel.closed:
                continue
            channel.keepalive_at = None
            self._send(channel, seal(self._key, T_STOP, timestamp=int(wall)), now, "0x07")
            self.kcp.send(rb_disconnect(channel.src, channel.dest))
        self._queries.clear()

    @property
    def closed(self) -> bool:
        return all(c.closed or c.dest is None for c in (self.main, self.setup))

    def connectivity_test(self, test_id: int) -> bytes:
        endpoint = {
            TEST_LAN: self.info.lan, TEST_PUBLIC: self.info.public, TEST_UTD: self.info.utd,
        }[test_id]
        packet = build_p2p_test(
            self.info, test_id, self._counter, endpoint, self._rng.randrange(0x10000)
        )
        self._counter += 1
        return packet

    def take_output(self, now: float) -> list[tuple[tuple[str, int], bytes]]:
        self._out += [(self.info.lan, datagram) for datagram in self.kcp.flush(now)]
        out, self._out = self._out, []
        return out

    # -- interno
    def _tick_voice(self, now: float, wall: float) -> None:
        if not self.can_talk:
            self._voice.clear()
            return
        while (
            len(self._voice) >= VOICE_FRAME
            and now >= self._voice_at
            and self.kcp.unacked < VOICE_MAX_UNACKED
        ):
            samples = bytes(self._voice[:VOICE_FRAME])
            del self._voice[:VOICE_FRAME]
            self._transmit(self.setup, build_voice(self._key, samples, int(wall)))
            self.voice_sent += 1
            # Ritmo absoluto; si hubo un silencio, se empieza a contar de nuevo.
            behind = now - self._voice_at > 2 * VOICE_FRAME / SAMPLE_RATE
            self._voice_at = (now if behind else self._voice_at) + VOICE_FRAME / SAMPLE_RATE

    def _tick_switch(self, now: float, wall: float) -> None:
        """Como la app: cuelga, espera y conecta con los dos ids siguientes."""
        if self._reopen_at is None:
            if self._channel == self._wanted or None in (self.main.dest, self.setup.dest):
                return
            self._hang_up(now, wall)
            self._reopen_at = now + SWITCH_PAUSE
        elif now >= self._reopen_at:
            self._reopen_at = None
            self._channel = self._wanted
            self.main = _Channel("main", self.main.src + 2, QuiiStream(self._key))
            self.setup = _Channel("setup", self.setup.src + 2, QuiiStream(self._key))
            self.kcp.send(rb_connect(self.main.src))
            self.kcp.send(rb_connect(self.setup.src))
            self._event(now, "switch", door=self._channel)

    def _event(self, now: float, kind: str, **extra) -> None:
        self.events.append({"t": round(now, 3), "kind": kind, **extra})

    def _send(self, channel: _Channel, payload: bytes, now: float, label: str) -> None:
        self._transmit(channel, payload)
        self._event(now, "tx", channel=channel.name, msg=label)

    def _transmit(self, channel: _Channel, payload: bytes) -> None:
        assert channel.dest is not None
        self.kcp.send(rb_data(channel.src, channel.dest, channel.seq, payload))
        channel.seq += 1
        channel.sent += len(payload)

    def _by_src(self, src: int) -> _Channel | None:
        return next((c for c in (self.main, self.setup) if c.src == src), None)

    def _on_rb(self, message: bytes, now: float, wall: float) -> None:
        if len(message) < 0x30 or message[:4] != RB_MAGIC:
            self.kcp.stats["malformed"] += 1
            return
        total, command = (struct.unpack_from("<I", message, off)[0] for off in (0x04, 0x14))
        if command == RB_CONNECT and len(message) >= 0x4C:
            channel = self._by_src(struct.unpack_from("<I", message, 0x28)[0])
            if channel is None or channel.dest is not None:
                return
            channel.dest = struct.unpack_from("<I", message, 0x48)[0]
            self._event(now, "connected", channel=channel.name, dest=hex(channel.dest))
            self._greet(channel, now, wall)
            return
        # En ambos casos +0x28 es el id del panel y +0x2c el nuestro.
        channel = self._by_src(struct.unpack_from("<I", message, 0x2C)[0])
        if channel is None:
            return
        if command == RB_DISCONNECT:
            channel.closed = True
            # En el nuestro, el panel contesta tras nuestro stop (keepalive_at=None).
            self.closed_by_panel |= channel.keepalive_at is not None
            channel.keepalive_at = None
            self._event(now, "disconnected", channel=channel.name)
        elif command == RB_DATA and len(message) >= 0x38:
            if message[0x12]:  # acuse de lectura, sin datos
                channel.consumed += struct.unpack_from("<I", message, 0x30)[0]
                return
            for quii in channel.stream.feed(message[0x38:total]):
                self._on_quii(channel, quii, now, wall)

    def _greet(self, channel: _Channel, now: float, wall: float) -> None:
        if channel is self.main:
            self._channel = self._wanted
            packet = build_fastplay(self._key, self._login, int(wall), self._channel)
            self._send(channel, packet, now, "0xaa")
            channel.keepalive_at = now + KEEPALIVE_EVERY
        else:
            self._send(channel, SETUP_PACKET, now, "0xa9")

    def _on_quii(self, channel: _Channel, message: QuiiMessage, now: float, wall: float) -> None:
        channel.received[message.kind] += 1
        if message.kind in MEDIA_TYPES:
            if not self.switching:
                self.frames.extend(iter_frames(message.body))
            return
        label = f"{message.kind:#04x}"
        if message.kind == T_TRANSPARENT:
            label += f"/{message.command}"
        self._event(now, "rx", channel=channel.name, msg=label)
        if message.kind == T_SETUP:
            self._send(channel, build_play2(self._key, self._login, int(wall)), now, "0x0b")
            channel.keepalive_at = now + KEEPALIVE_EVERY
        elif message.kind == T_PLAY2:
            # +0x0c: códecs que admite (bit 0, ley A); +0x0e: pide el otro formato de voz.
            channel.talk = bool(message.header[0x0C] & 1 and not message.header[0x0E])
            self._send(channel, build_resume(self._key, int(wall)), now, "0x0c+0x0d")
            # La app hace tres consultas al abrir la vista, separadas unos 80 ms.
            self._queries = [(now + 0.40, 5), (now + 0.48, 6), (now + 0.56, 2)]
        elif message.kind == T_RESUME and message.header[0x0B]:
            channel.talk = False
