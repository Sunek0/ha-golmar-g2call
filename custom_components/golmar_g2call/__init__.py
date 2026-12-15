"""The Golmar G2Call+ integration."""

from __future__ import annotations

import logging

from aiohttp import DummyCookieJar
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.typing import ConfigType

from .alarm_api import GolmarAlarmClient
from .api import GolmarLocalClient
from .card import async_register_card
from .cloud_api import GolmarCloudClient
from .const import (
    CONF_ACCOUNT,
    CONF_ACCOUNT_PASSWORD,
    CONF_CLIENT_ID,
    CONF_DEVICE_PASSWORD,
    CONF_DEVICE_UID,
    CONF_EVENT_POLL_INTERVAL,
    CONF_HOST,
    CONF_PORT,
    CONF_REGION_ID,
    CONF_SCHEME,
    CONF_VERIFY_TLS,
    DEFAULT_EVENT_POLL_INTERVAL,
    DEFAULT_REGION_ID,
    DOMAIN,
)
from .control import UnlockGate
from .coordinator import GolmarDataCoordinator
from .events_coordinator import GolmarEventsCoordinator
from .jus import GolmarJusClient
from .notifier import GolmarNotifier
from .oauth import CloudAuthError, CloudUnavailable, GolmarOAuth
from .origins import set_reauth_origin
from .runtime import GolmarRuntimeData, entry_config
from .video import GolmarVideo

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.EVENT,
    Platform.CAMERA,
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Carga la tarjeta de puerta una sola vez, haya las entradas que haya."""
    await async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Golmar G2Call+ from a config entry."""
    config = entry_config(entry)
    session = async_get_clientsession(hass)

    # El acceso local (CGI) es opcional: sin la contraseña de la etiqueta todo va
    # por la nube. La IP puede faltar: se aprende al despertar el panel.
    local = (
        GolmarLocalClient(
            session,
            host=config.get(CONF_HOST, ""),
            device_password=config[CONF_DEVICE_PASSWORD],
            port=config[CONF_PORT],
            scheme=config[CONF_SCHEME],
            verify_tls=config[CONF_VERIFY_TLS],
        )
        if config.get(CONF_DEVICE_PASSWORD)
        else None
    )
    oauth = GolmarOAuth(
        session,
        client_id=config[CONF_CLIENT_ID],
        verify_tls=config[CONF_VERIFY_TLS],
        region_id=config.get(CONF_REGION_ID, DEFAULT_REGION_ID),
    )

    tokens = None
    try:
        # One login attempt per setup: never retry credentials automatically.
        tokens = await oauth.login_with_hash(
            config[CONF_ACCOUNT], config[CONF_ACCOUNT_PASSWORD]
        )
    except CloudAuthError as err:
        set_reauth_origin(hass, entry.entry_id, "cloud")
        raise ConfigEntryAuthFailed("Cloud credentials rejected") from err
    except CloudUnavailable as err:
        # La nube es la vía primaria: reintenta el setup con backoff en vez de
        # dejar la entrada sin nube para siempre.
        raise ConfigEntryNotReady("Golmar cloud unreachable during setup") from err

    coordinator = GolmarDataCoordinator(
        hass,
        config_entry=entry,
        local=local,
        oauth=oauth,
        tokens=tokens,
        device_uid=config[CONF_DEVICE_UID],
    )
    cloud = (
        GolmarCloudClient(
            session,
            token_provider=coordinator.async_get_token,
            verify_tls=config[CONF_VERIFY_TLS],
        )
        if tokens is not None
        else None
    )

    # Eventos: JUS duplex + servidor de alarmas + ciclo propio (30 s por defecto).
    # Sesión propia con DummyCookieJar: JUS y alarmas gestionan el jsessionid a
    # mano; el jar compartido de HA lo sobrescribiría con una cookie caducada.
    events_session = async_create_clientsession(
        hass,
        verify_ssl=config[CONF_VERIFY_TLS],
        cookie_jar=DummyCookieJar(),
    )
    jus = GolmarJusClient(
        events_session,
        account=config[CONF_ACCOUNT],
        client_id=config[CONF_CLIENT_ID],
        password_hash=config[CONF_ACCOUNT_PASSWORD],
        verify_tls=config[CONF_VERIFY_TLS],
    )
    alarm = GolmarAlarmClient(
        events_session,
        jus=jus,
        client_id=config[CONF_CLIENT_ID],
        verify_tls=config[CONF_VERIFY_TLS],
    )
    events = GolmarEventsCoordinator(
        hass,
        config_entry=entry,
        alarm=alarm,
        poll_interval=config.get(CONF_EVENT_POLL_INTERVAL, DEFAULT_EVENT_POLL_INTERVAL),
    )

    video = GolmarVideo(hass, config=config, jus=jus, coordinator=coordinator)

    async def _async_stop_video(_event: Event) -> None:
        await video.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_video)
    )

    entry.runtime_data = GolmarRuntimeData(
        local=local,
        cloud=cloud,
        coordinator=coordinator,
        config=config,
        gate=UnlockGate(),
        jus=jus,
        alarm=alarm,
        events=events,
        video=video,
    )

    # A sleeping CGI is not a setup failure by design (data=None, entities offline).
    await coordinator.async_config_entry_first_refresh()
    # El ciclo de eventos se refresca sin bloquear el setup (seed sin disparos);
    # un fallo de eventos no afecta a la identidad ni a la apertura.
    await events.async_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Los avisos al móvil escuchan al terminar de montar las entidades: buscan
    # en el registro las cámaras y los botones de cada puerta.
    entry.async_on_unload(GolmarNotifier(hass, entry).async_start())

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.video.async_stop()
        entry.runtime_data = None
    return unload_ok


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options change (door map, unlock code)."""
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None and runtime.coordinator.takes_adopted_host():
        return  # solo cambió la IP que el propio coordinador acaba de guardar
    await hass.config_entries.async_reload(entry.entry_id)
