"""Runtime data helpers for the Golmar G2Call+ integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry

from .alarm_api import GolmarAlarmClient
from .api import GolmarLocalClient
from .cloud_api import GolmarCloudClient
from .const import (
    CONF_DOORS,
    CONF_EVENT_POLL_INTERVAL,
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_PATH,
    CONF_UNLOCK_CODE,
)
from .control import UnlockGate
from .coordinator import GolmarDataCoordinator
from .events_coordinator import GolmarEventsCoordinator
from .jus import GolmarJusClient
from .video import GolmarVideo


@dataclass
class GolmarRuntimeData:
    """Objects shared by all entities of a config entry."""

    local: GolmarLocalClient | None
    cloud: GolmarCloudClient | None
    coordinator: GolmarDataCoordinator
    config: dict[str, Any]
    gate: UnlockGate
    jus: GolmarJusClient
    alarm: GolmarAlarmClient
    events: GolmarEventsCoordinator
    video: GolmarVideo


OPTION_KEYS = (
    CONF_DOORS,
    CONF_EVENT_POLL_INTERVAL,
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_PATH,
    CONF_UNLOCK_CODE,
)


def entry_config(entry: ConfigEntry) -> dict[str, Any]:
    """Return the effective configuration.

    Connection data (host, credentials, TLS) lives in ``entry.data`` and is
    changed through Reconfigure. ``entry.options`` only carries the tunables
    edited in Options; anything else stored there by older versions is ignored.
    """
    merged = dict(entry.data)
    for key in OPTION_KEYS:
        if key in entry.options:
            merged[key] = entry.options[key]
    return merged
