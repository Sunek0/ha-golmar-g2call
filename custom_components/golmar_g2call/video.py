"""Live video of the monitor: keys, sessions and the local stream server."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import aiohttp
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_CLIENT_ID, CONF_HOST
from .coordinator import GolmarDataCoordinator
from .jus import GolmarJusClient, JusError
from .live import FrameHandler, LiveError, MediaCredentials, PanelSession
from .live_server import LiveServer
from .ust import fetch_param

_LOGGER = logging.getLogger(__name__)

# La nube las caduca a los 5 días (sin indicar zona horaria: de ahí el margen).
CREDENTIALS_MAX_AGE = 12 * 3600
CREDENTIALS_MARGIN = timedelta(hours=24)


class GolmarVideo:
    """Opens panel sessions on demand; nothing runs while nobody is watching."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        config: dict,
        jus: GolmarJusClient,
        coordinator: GolmarDataCoordinator,
    ) -> None:
        self._hass = hass
        self._config = config
        self._jus = jus
        self._coordinator = coordinator
        self._credentials: MediaCredentials | None = None
        self._fetched_at = 0.0
        self._listeners: list[Callable[[], None]] = []
        self.server = LiveServer(self._async_open, self._changed)
        # El despertar periódico del CGI abriría otra sesión en el panel.
        coordinator.live_active = lambda: self.server.active

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` when the session starts, gets video or ends."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def async_stop(self) -> None:
        await self.server.stop()

    async def _async_open(self, on_frame: FrameHandler, channel: int) -> PanelSession:
        credentials = await self._async_credentials()
        async with self._coordinator.wake_lock:
            pass  # si se está despertando el CGI, espera a que acabe
        return PanelSession(
            client_id=self._config[CONF_CLIENT_ID],
            device_uid=self._coordinator.device_uid,
            panel_host=self._config.get(CONF_HOST) or "",
            credentials=credentials,
            fetch_param=self._async_fetch_param,
            on_frame=on_frame,
            channel=channel,
        )

    async def _async_credentials(self) -> MediaCredentials:
        if self.server.last.get("frames") == 0:
            self._credentials = None  # el último intento no dio vídeo: pide otras
        if self._credentials is not None and not self._stale(self._credentials):
            return self._credentials
        try:
            self._credentials = await self._jus.async_get_media_credentials(
                self._coordinator.device_uid
            )
        except JusError as err:
            raise LiveError(f"la nube no da las claves de vídeo: {err}") from err
        self._fetched_at = time.monotonic()
        return self._credentials

    def _stale(self, credentials: MediaCredentials) -> bool:
        if time.monotonic() - self._fetched_at > CREDENTIALS_MAX_AGE:
            return True
        now = datetime.now(UTC).replace(tzinfo=None)
        return credentials.expires is not None and credentials.expires - now < CREDENTIALS_MARGIN

    async def _async_fetch_param(self) -> str:
        try:
            return await fetch_param(
                async_get_clientsession(self._hass), self._config[CONF_CLIENT_ID]
            )
        except (aiohttp.ClientError, TimeoutError, RuntimeError) as err:
            raise LiveError(f"el servidor de direcciones no responde: {err}") from err
