"""Data update coordinator for the Golmar G2Call+ integration.

Responsibilities:

- Poll the monitor identity over the local CGI (15 min). A sleeping CGI is a
  normal condition ("offline"), not a setup failure; a 401 is an auth failure
  and triggers reauth.
- Without the local CGI (no device password configured) the monitor counts as
  online when it answers the cloud wake-up; its model comes from the cloud.
- Follow the monitor when it changes IP (it takes a new MAC on every reboot):
  the wake-up answer says where the panel is, and the new IP is stored once the
  CGI answers there.
- Own the cloud token chain: refresh the access token proactively (5 min
  margin) in every cycle and before every cloud action. A rejected refresh
  chain triggers reauth; a network failure keeps a still-valid token.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import (
    DeviceInfo,
    DoorLock,
    GolmarAuthError,
    GolmarError,
    GolmarLocalClient,
    GolmarUnavailable,
)
from .const import (
    CGI_IDENTIFY_RETRY_DELAY,
    CONF_DEVICE_MODEL,
    CONF_HOST,
    DEFAULT_MODEL,
    DOMAIN,
    TOKEN_REFRESH_MARGIN,
    UPDATE_INTERVAL,
)
from .oauth import CloudAuthError, CloudUnavailable, GolmarOAuth, TokenSet
from .origins import set_reauth_origin
from .ust import WakeResult

_LOGGER = logging.getLogger(__name__)


class GolmarDataCoordinator(DataUpdateCoordinator[DeviceInfo | None]):
    """Coordinate monitor identity polling and cloud token lifecycle."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        config_entry: ConfigEntry,
        local: GolmarLocalClient | None,
        oauth: GolmarOAuth | None,
        tokens: TokenSet | None,
        device_uid: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=UPDATE_INTERVAL,
            always_update=False,
        )
        self._local = local
        self._oauth = oauth
        self._tokens = tokens
        self._token_lock = asyncio.Lock()
        self.device_uid = device_uid
        # Despertar el CGI y ver vídeo se excluyen: ambos abren sesión en el panel.
        self.wake_lock = asyncio.Lock()
        self.live_active: Callable[[], bool] = lambda: False
        self._adopted_host: str | None = None

    @property
    def tokens(self) -> TokenSet | None:
        """Return the current cloud token set (diagnostics/tests)."""
        return self._tokens

    async def async_get_token(self) -> str:
        """Return a valid access token, refreshing proactively if needed.

        Called by the cloud client before every request.
        """
        async with self._token_lock:
            if self._tokens is None:
                set_reauth_origin(self.hass, self.config_entry.entry_id, "cloud")
                raise ConfigEntryAuthFailed("No cloud session available")
            if self._tokens.needs_refresh(TOKEN_REFRESH_MARGIN):
                self._tokens = await self._async_refresh_tokens()
            return self._tokens.access_token

    async def _async_refresh_tokens(self) -> TokenSet:
        """Refresh the token chain (caller holds the token lock)."""
        if self._oauth is None or self._tokens is None:
            raise ConfigEntryAuthFailed("Cloud session unavailable")
        try:
            return await self._oauth.refresh(self._tokens.refresh_token)
        except CloudAuthError as err:
            set_reauth_origin(self.hass, self.config_entry.entry_id, "cloud")
            raise ConfigEntryAuthFailed("Cloud token chain rejected") from err
        except CloudUnavailable:
            # Keep a still-valid token; otherwise let the cloud path fail.
            if self._tokens.needs_refresh(timedelta(0)):
                raise
            _LOGGER.debug("Cloud unreachable during proactive refresh; keeping valid token")
            return self._tokens

    async def _async_update_data(self) -> DeviceInfo | None:
        """Poll the monitor identity; keep the cloud token chain warm."""
        if self._tokens is not None:
            try:
                await self.async_get_token()
            except ConfigEntryAuthFailed:
                raise
            except CloudUnavailable:
                _LOGGER.debug("Cloud unreachable; local polling continues")

        if self._local is None:
            return await self._async_update_cloud_only()

        failure: GolmarError
        if not self._local.host:
            failure = GolmarUnavailable("IP del monitor aún desconocida")
        else:
            try:
                return await self._local.identify()
            except GolmarAuthError as err:
                failure = err
            except GolmarError as err:
                if not isinstance(err, GolmarUnavailable) and err.code is not None:
                    raise
                failure = err  # cerrado o ni siquiera es el panel: otro aparato en esa IP

        # No ha contestado el panel: está dormido, o ha cambiado de IP y alguien
        # (o nadie) responde en la antigua. Se le despierta por el canal UST, que
        # además dice dónde está.
        if (info := await self._async_identify_after_wake()) is not None:
            return info
        if isinstance(failure, GolmarAuthError):
            set_reauth_origin(self.hass, self.config_entry.entry_id, "monitor")
            raise ConfigEntryAuthFailed("Monitor rejected the device password") from failure
        _LOGGER.debug("Monitor CGI is not reachable (asleep)")
        return None

    async def _async_update_cloud_only(self) -> DeviceInfo | None:
        """Sin CGI: el monitor está en línea si contesta al despertarlo por la nube."""
        if self.live_active():
            return self.data  # se está viendo: contesta, y despertarlo ahora estorba
        wake = await self._async_wake_monitor()
        if wake.addresses and wake.addresses[0] != self.config_entry.data.get(CONF_HOST):
            self._adopt_host(wake.addresses[0])
        if not wake:
            return None
        model = self.config_entry.data.get(CONF_DEVICE_MODEL) or DEFAULT_MODEL
        return DeviceInfo(model=model, firmware="")

    async def _async_identify_after_wake(self) -> DeviceInfo | None:
        """Despierta el panel y consulta su CGI donde dice estar y donde se esperaba."""
        wake = await self._async_wake_monitor()
        for address in wake.addresses:
            if address == self._local.host:
                continue
            try:
                info = await self._local.at(address).identify()
            except GolmarError as err:
                # Contraseña rechazada incluida: ese aparato no es el panel.
                _LOGGER.debug("Golmar: el CGI de %s no responde como el panel: %s", address, err)
                continue
            self._adopt_host(address)
            return info
        if wake:
            try:
                return await self._local.identify()
            except GolmarError:
                pass
        return None

    async def async_read_doors(self) -> list[DoorLock] | None:
        """Pide al panel sus puertas por el CGI, despertándolo si duerme.

        None si no hay acceso local o no contesta (el CGI solo abre a ratos).
        """
        if self._local is None:
            return None
        addresses = [self._local.host] if self._local.host else []
        for attempt in range(2):
            for address in addresses:
                client = self._local if address == self._local.host else self._local.at(address)
                try:
                    doors = await client.get_attachment_info()
                except GolmarUnavailable:
                    continue  # cerrado: se despierta y se prueba otra vez
                except GolmarError as err:
                    _LOGGER.debug("Golmar: %s no ha dado las puertas: %s", address, err)
                    continue
                if client is not self._local:
                    self._adopt_host(address)
                return doors
            if attempt:
                break
            wake = await self._async_wake_monitor()
            if not wake:
                break
            addresses = [*wake.addresses, *addresses]
            await asyncio.sleep(CGI_IDENTIFY_RETRY_DELAY)
        return None

    def _adopt_host(self, host: str) -> None:
        """Pasa a usar `host` y lo guarda en la entrada, sin recargar la integración."""
        data = self.config_entry.data
        previous = self._local.host if self._local is not None else data.get(CONF_HOST, "")
        if self._local is not None:
            self._local.use_host(host)
        if data.get(CONF_HOST) != host:
            self._adopted_host = host
            if not self.hass.config_entries.async_update_entry(
                self.config_entry, data={**data, CONF_HOST: host}
            ):
                self._adopted_host = None
        _LOGGER.info(
            "Golmar: IP del monitor %s → %s; guardada", previous or "(sin definir)", host
        )

    def takes_adopted_host(self) -> bool:
        """True si el último cambio de la entrada es solo la IP que guardó `_adopt_host`.

        Lo consulta el *listener* de la entrada: ese cambio no debe recargarla.
        """
        adopted, self._adopted_host = self._adopted_host, None
        return adopted is not None and self.config_entry.data.get(CONF_HOST) == adopted

    async def _async_wake_monitor(self) -> WakeResult:
        """Despierta el CGI del panel vía UST (una vez por ciclo)."""
        data = self.config_entry.data
        client_id = data.get("client_id") or ""
        device_uid = data.get("device_uid") or ""
        if not client_id or not device_uid or self.live_active():
            return WakeResult()
        from .ust import async_wake

        async with self.wake_lock:
            wake = await async_wake(self.hass, client_id=client_id, device_uid=device_uid)
        _LOGGER.debug("Golmar UST: wake=%s, IP del panel=%s", bool(wake), wake.addresses)
        return wake
