"""Sirve el vídeo en vivo en 127.0.0.1 y abre la sesión solo mientras se mira.

Home Assistant y go2rtc consumen la cámara desde una URL y reconectan solos
cuando se corta. Como el visionado dura 90 s como mucho, una pestaña olvidada
reabriría el panel sin parar: por eso cada URL vale para **una** sesión. Al
terminar caduca (410) y solo `stream_url()`, que se llama cuando alguien abre la
cámara, da otra.

El panel solo enseña una puerta a la vez: abrir otra cambia la sesión en marcha
y termina lo que se estuviera viendo.

Por el mismo puerto habla dos idiomas: RTSP (imagen, sonido y micrófono) para
go2rtc y HTTP con MPEG-TS (solo imagen) para el HLS de Home Assistant, que con
RTSP se rinde a los 5 s y no admite el audio del panel.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from . import quii
from .live import FrameHandler, LiveError, PanelSession
from .mpegts import FrameClock, TsMuxer
from .rtsp import Feed, Media, RtspConnection

_LOGGER = logging.getLogger(__name__)

LINGER = 5.0  # sin espectadores: margen para cambiar de reproductor
STOP_TIMEOUT = 5.0
REQUEST_TIMEOUT = 5.0
MAX_BACKLOG = 600  # en cola (~15 s de imagen y sonido) antes de soltar a un cliente atascado

type SessionFactory = Callable[[FrameHandler, int], Awaitable[PanelSession]]


class LiveServer:
    """Una sesión del panel compartida entre los reproductores que se conecten."""

    def __init__(
        self, open_session: SessionFactory, on_change: Callable[[], None] = lambda: None
    ) -> None:
        self._open_session = open_session
        self._on_change = on_change
        self._server: asyncio.Server | None = None
        self._tickets: dict[int, str] = {}  # URL vigente de cada puerta
        self._spent: deque[str] = deque(maxlen=16)
        self._channel = 0  # puerta de la sesión en marcha
        self._closing = False
        self._viewers: set[Feed] = set()
        self._talkers: set[Feed] = set()  # conexiones que solo hablan
        self._clients: set[asyncio.Task[Any]] = set()
        self._task: asyncio.Task[None] | None = None
        self._session: PanelSession | None = None
        self._linger: asyncio.TimerHandle | None = None
        self._muxer = TsMuxer()
        self._clock = FrameClock()
        self._group: list[Media] = []  # imágenes desde la última clave
        self.keyframes: dict[int, bytes] = {}  # última de cada puerta; se conservan
        self._streaming = False
        self.last: dict[str, Any] = {}

    @property
    def active(self) -> bool:
        """Hay una sesión abierta o abriéndose con el panel."""
        return self._task is not None and not self._task.done()

    def showing(self, channel: int) -> bool:
        """La sesión abierta, o abriéndose, es de esta puerta."""
        return self.active and self._channel == channel

    def streaming(self, channel: int) -> bool:
        """Está llegando vídeo de esta puerta."""
        return self._streaming and self._channel == channel

    async def stream_url(self, channel: int, *, rtsp: bool = False) -> str:
        """URL para un visionado; la misma mientras no se haya gastado."""
        if self._server is None:
            self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        ticket = self._tickets.setdefault(channel, secrets.token_urlsafe(16))
        port = self._server.sockets[0].getsockname()[1]
        if rtsp:
            return f"rtsp://127.0.0.1:{port}/{ticket}"
        return f"http://127.0.0.1:{port}/{ticket}.ts"

    async def stop(self) -> None:
        """Cierra la sesión, los reproductores y el servidor."""
        if self._server is not None:
            self._server.close()
            self._server = None
        if (task := self._task) is not None:
            self._stop_session()
            await asyncio.wait({task}, timeout=STOP_TIMEOUT)
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
        for client in list(self._clients):
            client.cancel()
        await asyncio.gather(*self._clients, return_exceptions=True)
        self._cancel_linger()
        for channel in list(self._tickets):
            self._spend(channel)

    def _spend(self, channel: int) -> None:
        if ticket := self._tickets.pop(channel, None):
            self._spent.append(ticket)

    def door(self, ticket: str) -> int | None:
        """Puerta de una URL vigente."""
        for channel, valid in self._tickets.items():
            if secrets.compare_digest(valid.encode(), ticket.encode()):
                return channel
        return None

    def refusal(self, ticket: str) -> str:
        """Por qué no vale una URL."""
        return "410 Gone" if ticket in self._spent else "404 Not Found"

    # -- reproductores
    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._clients.add(task)
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                request = await reader.readuntil(b"\r\n\r\n")
            line = request.split(b"\r\n", 1)[0]
            if line.endswith(b" RTSP/1.0"):
                await RtspConnection(self, reader, writer).serve(request)
                return
            target = line.split(b" ", 2)[1].decode("ascii", "replace")
            ticket = target.removeprefix("/").removesuffix(".ts")
            if (channel := self.door(ticket)) is not None:
                await self._watch(writer, channel)
            else:
                await self._refuse(writer, self.refusal(ticket))
        except (  # OSError incluye TimeoutError
            OSError, EOFError, IndexError, ValueError, asyncio.LimitOverrunError
        ) as err:
            _LOGGER.debug("Reproductor desconectado: %s", err)
        finally:
            self._clients.discard(task)
            writer.close()

    @staticmethod
    async def _refuse(writer: asyncio.StreamWriter, status: str) -> None:
        head = f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        writer.write(head.encode())
        await writer.drain()

    async def _watch(self, writer: asyncio.StreamWriter, channel: int) -> None:
        if (feed := await self.join(channel)) is None:
            return
        try:
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n"
                b"Cache-Control: no-store\r\nConnection: close\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n"  # para que el final no parezca un corte
            )
            while (media := await feed.get()) is not None:
                if media.ts:
                    writer.write(b"%x\r\n%b\r\n" % (len(media.ts), media.ts))
                    await writer.drain()
            writer.write(b"0\r\n\r\n")
            await writer.drain()
        finally:
            self.leave(feed)

    async def join(self, channel: int) -> Feed | None:
        """Se suma a quienes ven esta puerta; si hace falta, abre la sesión."""
        while self._closing and self._task is not None:
            await asyncio.wait({self._task})  # la sesión anterior se está despidiendo
        if self._server is None:
            return None
        self._cancel_linger()
        if not self.active:
            self._channel = channel
            self._reset_picture()
            self._task = asyncio.create_task(self._run(), name="golmar_live")
            self._on_change()
        elif channel != self._channel:
            self._switch(channel)
        feed: Feed = asyncio.Queue()
        for media in self._group:
            feed.put_nowait(media)
        self._viewers.add(feed)
        return feed

    def join_talk(self, channel: int) -> Feed | None:
        """Para hablar hay que estar viendo la puerta; no abre ni alarga la sesión."""
        if not self.showing(channel) or self._closing:
            return None
        feed: Feed = asyncio.Queue()
        self._talkers.add(feed)
        return feed

    def leave(self, feed: Feed) -> None:
        """Se va; si era el último que miraba, la sesión se cierra a los `LINGER` s."""
        self._talkers.discard(feed)
        self._viewers.discard(feed)
        if not self._viewers and self.active and self._linger is None:
            loop = asyncio.get_running_loop()
            self._linger = loop.call_later(LINGER, self._stop_session)

    def say(self, channel: int, samples: bytes) -> None:
        """Audio para el altavoz de la puerta, si es la que se está viendo."""
        if self._session is not None and self.streaming(channel):
            self._session.say(samples)

    def _cancel_linger(self) -> None:
        if self._linger is not None:
            self._linger.cancel()
            self._linger = None

    # -- sesión
    def _switch(self, channel: int) -> None:
        """Cambia de puerta; quien veía la anterior termina y su URL caduca."""
        self._spend(self._channel)
        self._dismiss_viewers()
        self._channel = channel
        self._reset_picture()
        if self._session is not None:
            self._session.switch(channel)
        self._on_change()

    def _reset_picture(self) -> None:
        self._muxer, self._clock, self._group = TsMuxer(), FrameClock(), []
        self._streaming = False

    def _dismiss_viewers(self) -> None:
        for feed in self._viewers | self._talkers:
            feed.put_nowait(None)
        self._viewers.clear()
        self._talkers.clear()

    def _stop_session(self) -> None:
        self._linger = None
        if self.active:
            self._closing = True
            self._spend(self._channel)  # quien llegue ahora necesita otra sesión
        if self._session is not None:
            self._session.stop()
        elif self.active:
            self._task.cancel()

    async def _run(self) -> None:
        started = time.monotonic()
        frames = sounds = 0
        reason = "cancelado"

        def on_frame(frame: quii.Frame, now: float) -> None:
            nonlocal frames, sounds
            if frame.is_video:
                frames += 1
                self._show(frame, now)
            elif frame.is_audio:
                sounds += 1
                if self._group:  # el sonido empieza con la imagen
                    pts = self._clock.at(frame.stamp)
                    self._broadcast(Media(frame.payload, pts, is_audio=True))

        try:
            channel = self._channel
            self._session = await self._open_session(on_frame, channel)
            if channel != self._channel:  # han cambiado de puerta mientras se abría
                self._session.switch(self._channel)
            reason = await self._session.run()
        except LiveError as err:
            reason = str(err)
            _LOGGER.warning("Vídeo en vivo: %s", reason)
        except Exception as err:  # la cámara no puede tumbar la integración
            reason = type(err).__name__
            _LOGGER.exception("Vídeo en vivo: error inesperado")
        finally:
            summary = self._session.summary if self._session is not None else {}
            self.last = {
                "reason": reason, "seconds": round(time.monotonic() - started, 1),
                "frames": frames, "audio_packets": sounds, "door": self._channel, **summary,
            }
            _LOGGER.debug("Vídeo en vivo terminado: %s", self.last)
            if not self._closing:
                self._spend(self._channel)
            self._session = None
            self._closing = False
            self._task = None
            self._reset_picture()
            self._dismiss_viewers()
            self._on_change()

    def _show(self, frame: quii.Frame, now: float) -> None:
        if frame.is_key:
            self.keyframes[self._channel] = frame.payload
            self._group = []
        elif not self._group:
            return  # sin imagen clave no hay nada que enseñar
        pts = self._clock.pts(frame.stamp, now)
        media = Media(
            frame.payload, pts, ts=self._muxer.mux(frame.payload, pts, key=frame.is_key)
        )
        self._group.append(media)
        self._broadcast(media)
        if not self._streaming:
            self._streaming = True
            self._on_change()

    def _broadcast(self, media: Media) -> None:
        for feed in list(self._viewers):
            if feed.qsize() >= MAX_BACKLOG:
                self._viewers.discard(feed)
                feed.put_nowait(None)
            else:
                feed.put_nowait(media)
