"""Camera entities for Golmar G2Call+: live view per door and last event snapshot."""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_DOORS, DOMAIN, LEGACY_DOOR_KEYS
from .entity import GolmarEntity
from .net import ssl_param
from .runtime import GolmarRuntimeData

if TYPE_CHECKING:
    from homeassistant.components.stream import Stream

try:
    from homeassistant.components.camera import CameraEntityCapabilities
except ImportError:  # Home Assistant anterior a 2026.12: se oye, pero no se puede hablar
    CameraEntityCapabilities = None

_LOGGER = logging.getLogger(__name__)

SNAPSHOT_TIMEOUT = 10
SNAPSHOT_MAX_BYTES = 2 * 1024 * 1024
STILL_TIMEOUT = 10

# Home Assistant pide la misma `stream_source` para HLS y para WebRTC.
_FOR_HLS: ContextVar[bool] = ContextVar("golmar_for_hls", default=False)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one live camera per door and the last-snapshot camera."""
    runtime: GolmarRuntimeData = entry.runtime_data
    doors = runtime.config.get(CONF_DOORS) or {}
    # Una puerta puede tener varias cerraduras, pero solo una cámara.
    cameras = {int(door["door"]): (key, door) for key, door in reversed(doors.items())}
    locks: dict[int, list[int]] = {}
    for door in doors.values():
        locks.setdefault(int(door["door"]), []).append(int(door["lock"]))
    async_add_entities(
        [
            GolmarLiveCamera(runtime, key, door, sorted(locks[channel]))
            for channel, (key, door) in cameras.items()
        ]
        + [GolmarLastSnapshotCamera(runtime)]
    )


class GolmarLiveCamera(GolmarEntity, Camera):
    """Live view of one door.

    The panel session only exists while someone is watching, and for 90 s at
    most. The panel shows one door at a time: opening another one ends this
    view. Stills never open it: they show the last picture received.

    WebRTC carries sound both ways; HLS is the fallback and only has video.
    """

    _attr_supported_features = CameraEntityFeature.STREAM
    if CameraEntityCapabilities is not None:
        _attr_camera_entity_capabilities = CameraEntityCapabilities(two_way_audio=True)

    def __init__(
        self,
        runtime: GolmarRuntimeData,
        door_key: str,
        door: dict[str, Any],
        locks: list[int] | None = None,
    ) -> None:
        super().__init__(runtime.coordinator)
        Camera.__init__(self)
        self._video = runtime.video
        self._channel = int(door["door"])
        self._locks = locks or [int(door["lock"])]
        if name := door.get("name"):
            self._attr_name = name
        elif door_key in LEGACY_DOOR_KEYS:
            self._attr_translation_key = f"live_{door_key}"
        else:
            self._attr_name = f"Puerta {self._channel}"
        self._attr_unique_id = f"{runtime.coordinator.device_uid}_live_{self._channel}"
        self._still: tuple[bytes, bytes] | None = None  # (imagen clave, JPEG)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._video.async_add_listener(self._handle_video_update))
        # Los botones se registran a la vez que la cámara y no hay orden entre las
        # plataformas: cuando aparece uno, el atributo con la lista se rehace.
        self.async_on_remove(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._handle_registry_update
            )
        )

    @callback
    def _handle_registry_update(self, event: Event) -> None:
        if str(event.data.get("entity_id", "")).startswith("button."):
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Los botones que abren esta puerta, para que la tarjeta los encuentre sola."""
        registry = er.async_get(self.hass)
        uid = self.coordinator.device_uid
        buttons = []
        for lock in self._locks:
            entity_id = registry.async_get_entity_id(
                "button", DOMAIN, f"{uid}_door_{self._channel}_lock_{lock}"
            )
            entry = registry.async_get(entity_id) if entity_id else None
            if entry is not None and not entry.disabled:
                buttons.append(entity_id)
        return {"channel": self._channel, "open_buttons": buttons}

    @callback
    def _handle_video_update(self) -> None:
        if not self._video.server.showing(self._channel) and self.stream is not None:
            # La URL del visionado ya no vale: el próximo necesita otro Stream.
            stream, self.stream = self.stream, None
            self.hass.async_create_task(stream.stop(), "golmar_live_stream_stop")
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Always offered: the panel may be asleep until someone opens it."""
        return True

    @property
    def is_streaming(self) -> bool:
        """Return True while the panel is sending video."""
        return self._video.server.streaming(self._channel)

    async def stream_source(self) -> str | None:
        """Return the URL of this viewing; connecting to it opens the session."""
        return await self._video.server.stream_url(self._channel, rtsp=not _FOR_HLS.get())

    async def async_create_stream(self) -> Stream | None:
        """Create the HLS stream, which needs its own kind of URL."""
        token = _FOR_HLS.set(True)
        try:
            return await super().async_create_stream()
        finally:
            _FOR_HLS.reset(token)

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return the last live picture of this door, if there has been any."""
        key = self._video.server.keyframes.get(self._channel)
        if key is None:
            return None
        if self._still is None or self._still[0] is not key:
            jpeg = await _async_decode(key)
            if jpeg is None:
                return self._still[1] if self._still else None
            self._still = (key, jpeg)
        return self._still[1]


async def _async_decode(keyframe: bytes) -> bytes | None:
    """Convert an H.264 key frame to JPEG with the ffmpeg shipped with HA."""
    try:
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-v", "error", "-f", "h264", "-i", "pipe:0",
            "-frames:v", "1", "-f", "mjpeg", "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as err:
        _LOGGER.debug("ffmpeg is not available: %s", err)
        return None
    try:
        async with asyncio.timeout(STILL_TIMEOUT):
            jpeg, _ = await process.communicate(keyframe)
    except TimeoutError:
        process.kill()
        await process.wait()
        return None
    return jpeg or None


class GolmarLastSnapshotCamera(GolmarEntity, Camera):
    """Last snapshot reported by an event (best effort, memory only)."""

    _attr_translation_key = "last_snapshot"

    def __init__(self, runtime: GolmarRuntimeData) -> None:
        super().__init__(runtime.coordinator)
        # CoordinatorEntity no llama a super().__init__(): inicializar Camera a mano.
        Camera.__init__(self)
        self._events = runtime.events
        self._runtime = runtime
        self._attr_unique_id = f"{runtime.coordinator.device_uid}_snapshot"
        self._image: bytes | None = None
        self._fetched_url: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._events.async_add_listener(self._handle_events_update)
        )

    @callback
    def _handle_events_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Available once a snapshot has been downloaded."""
        return self._image is not None

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return the cached image, fetching the newest snapshot on demand."""
        event = self._events.data.last_event if self._events.data else None
        url = event.snapshot_url if event else None
        if url and url != self._fetched_url:
            await self._async_fetch(url)
        return self._image

    async def _async_fetch(self, url: str) -> None:
        session = async_get_clientsession(self.hass)
        verify_tls = self._runtime.config.get("verify_tls", False)
        try:
            async with session.get(
                url,
                ssl=ssl_param(verify_tls),
                timeout=aiohttp.ClientTimeout(total=SNAPSHOT_TIMEOUT),
            ) as resp:
                if resp.status != 200:
                    _LOGGER.debug("Snapshot download failed (HTTP %s)", resp.status)
                    return
                content_type = resp.headers.get("Content-Type", "")
                if content_type and not content_type.startswith("image/"):
                    _LOGGER.debug("Snapshot is not an image (%s)", content_type)
                    return
                data = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("Snapshot download error: %s", err)
            return
        if len(data) > SNAPSHOT_MAX_BYTES:
            _LOGGER.debug("Snapshot too large (%s bytes)", len(data))
            return
        self._image = data
        self._fetched_url = url
        self.async_write_ha_state()
