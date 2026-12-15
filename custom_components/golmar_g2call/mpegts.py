"""Empaquetado mínimo de H.264 en MPEG-TS, para servir el vídeo en vivo.

Solo lo necesario para Home Assistant (PyAV) y go2rtc: un programa con una
pista de vídeo. PAT y PMT se repiten en cada imagen clave, de modo que cualquier
cliente puede engancharse ahí.
"""

from __future__ import annotations

import struct

PACKET = 188
PMT_PID, VIDEO_PID = 0x1000, 0x0100
STREAM_H264 = 0x1B
AUD = b"\0\0\0\1\x09\xf0"  # separador de imagen: obligatorio en MPEG-TS
CLOCK = 90_000
PCR_LEAD = CLOCK // 10  # margen entre el reloj del flujo y la imagen


def _crc_table() -> tuple[int, ...]:
    table = []
    for byte in range(256):
        value = byte << 24
        for _ in range(8):
            value = (value << 1) ^ (0x04C11DB7 if value & 0x80000000 else 0)
        table.append(value & 0xFFFFFFFF)
    return tuple(table)


_CRC = _crc_table()


def crc32_mpeg(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc = (crc << 8 & 0xFFFFFFFF) ^ _CRC[crc >> 24 ^ byte]
    return crc


def _section(table_id: int, extension: int, body: bytes) -> bytes:
    """Tabla PSI completa, con puntero inicial y CRC."""
    head = struct.pack(">BHHBBB", table_id, 0xB000 | len(body) + 9, extension, 0xC1, 0, 0)
    return b"\0" + head + body + struct.pack(">I", crc32_mpeg(head + body))


PAT = _section(0x00, 1, struct.pack(">HH", 1, 0xE000 | PMT_PID))
PMT = _section(
    0x02, 1, struct.pack(">HHBHH", 0xE000 | VIDEO_PID, 0xF000, STREAM_H264, 0xE000 | VIDEO_PID,
                         0xF000),
)


class TsMuxer:
    """Convierte imágenes H.264 (Annex B) en paquetes de 188 bytes."""

    def __init__(self) -> None:
        self._counters = {0: 0, PMT_PID: 0, VIDEO_PID: 0}

    def mux(self, picture: bytes, pts: int, *, key: bool) -> bytes:
        """`pts` en unidades de 1/90000 s."""
        out = bytearray()
        if key:
            out += self._table(0, PAT) + self._table(PMT_PID, PMT)
        stamp = (pts + PCR_LEAD) & 0x1FFFFFFFF
        pes = (
            b"\0\0\1\xe0\0\0\x84\x80\x05"  # vídeo, longitud abierta, solo PTS
            + bytes([0x21 | stamp >> 29 & 0x0E, stamp >> 22 & 0xFF, stamp >> 14 & 0xFE | 1,
                     stamp >> 7 & 0xFF, stamp << 1 & 0xFE | 1])
            + AUD + picture
        )
        base = pts & 0x1FFFFFFFF
        pcr = struct.pack(">IH", base >> 1, (base & 1) << 15 | 0x7E00)
        adaptation = bytes([0x50 if key else 0x10]) + pcr  # acceso aleatorio + PCR
        pos = 0
        while pos < len(pes):
            room = PACKET - 4 - (len(adaptation) + 1 if adaptation else 0)
            chunk = pes[pos : pos + room]
            pos += len(chunk)
            if (missing := room - len(chunk)) and not adaptation:
                # El relleno va en el campo de adaptación, que ocupa al menos 1 byte.
                field = b"" if missing == 1 else b"\0" + b"\xff" * (missing - 2)
                body = bytes([len(field)]) + field + chunk
            elif adaptation:
                field = adaptation + b"\xff" * missing
                body = bytes([len(field)]) + field + chunk
            else:
                body = chunk
            out += self._header(VIDEO_PID, start=pos == len(chunk), adapted=len(chunk) < 184)
            out += body
            adaptation = b""
        return bytes(out)

    def _header(self, pid: int, *, start: bool, adapted: bool) -> bytes:
        counter = self._counters[pid]
        self._counters[pid] = (counter + 1) & 0x0F
        return struct.pack(
            ">BHB", 0x47, (0x4000 if start else 0) | pid, (0x30 if adapted else 0x10) | counter
        )

    def _table(self, pid: int, section: bytes) -> bytes:
        return self._header(pid, start=True, adapted=False) + section.ljust(PACKET - 4, b"\xff")


class FrameClock:
    """PTS a partir del reloj del panel, que salta al sincronizarse."""

    MAX_STEP = 1.0

    def __init__(self) -> None:
        self._last: tuple[float, float] | None = None
        self._time = 0.0

    def pts(self, stamp: float, now: float) -> int:
        if self._last is not None:
            step = stamp - self._last[0]
            if not 0 < step < self.MAX_STEP:
                step = max(now - self._last[1], 0.001)
            self._time += step
        self._last = (stamp, now)
        return round(self._time * CLOCK)

    def at(self, stamp: float) -> int:
        """PTS de un sonido, situado respecto a la última imagen."""
        step = stamp - self._last[0] if self._last else 0.0
        return max(round((self._time + (step if abs(step) < self.MAX_STEP else 0.0)) * CLOCK), 0)
