"""Door-opening buttons for the Golmar G2Call+ integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import GolmarAuthError, GolmarError, GolmarUnavailable
from .cloud_api import CloudConnectError
from .const import (
    CONF_DEVICE_PASSWORD,
    CONF_DEVICE_UID,
    CONF_DOORS,
    CONF_UNLOCK_CODE,
    LEGACY_DOOR_KEYS,
)
from .control import UnlockRateLimited
from .coordinator import GolmarDataCoordinator
from .doors import default_name
from .entity import GolmarEntity
from .jus import JusAuthError, JusError
from .oauth import CloudAuthError, CloudError, CloudUnavailable
from .origins import set_reauth_origin
from .runtime import GolmarRuntimeData

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one button per configured door/lock."""
    runtime: GolmarRuntimeData = entry.runtime_data
    doors: dict[str, dict[str, Any]] = runtime.config.get(CONF_DOORS, {})
    async_add_entities(
        GolmarDoorButton(entry, runtime.coordinator, key, door)
        for key, door in doors.items()
    )


class GolmarDoorButton(GolmarEntity, ButtonEntity):
    """Open one door lock (cloud first, local CGI as fallback)."""

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: GolmarDataCoordinator,
        door_key: str,
        door_config: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._door = int(door_config["door"])
        self._lock = int(door_config["lock"])
        if name := door_config.get("name"):
            self._attr_name = name
        elif door_key in LEGACY_DOOR_KEYS:
            self._attr_translation_key = f"unlock_{door_key}"
        else:
            self._attr_name = default_name(self._door, self._lock)
        self._attr_unique_id = (
            f"{coordinator.device_uid}_door_{self._door}_lock_{self._lock}"
        )
        # `enabled` falso: se crea, pero desactivada hasta que se active a mano.
        self._attr_entity_registry_enabled_default = bool(door_config.get("enabled", True))

    async def async_press(self) -> None:
        """Open the lock: cloud first, local fallback, never both."""
        runtime: GolmarRuntimeData = self._entry.runtime_data
        try:
            async with runtime.gate:
                await self._async_open(runtime)
        except UnlockRateLimited as err:
            raise HomeAssistantError(
                "Apertura ignorada: espera unos segundos entre aperturas"
            ) from err

    async def _async_open(self, runtime: GolmarRuntimeData) -> None:
        config = runtime.config
        code = config.get(CONF_UNLOCK_CODE, "")
        device_password = config.get(CONF_DEVICE_PASSWORD, "")
        code_hash = ""
        cloud_error: Exception | None = None

        if runtime.cloud is not None:
            try:
                if not (code and device_password):
                    # Lo que no se configuró lo da la nube, como a la app: la
                    # contraseña del equipo y el código de apertura (en hash).
                    device = await runtime.jus.async_get_device(config[CONF_DEVICE_UID])
                    device_password = device_password or device.password
                    code_hash = "" if code else device.auth_code
                if not device_password or not (code or code_hash):
                    raise HomeAssistantError(
                        "No se puede abrir: la nube no ha dado la contraseña del equipo "
                        "o el código de apertura. Indícalos en Reconfigurar / Opciones"
                    )
                await runtime.cloud.unlock(
                    device_id=config[CONF_DEVICE_UID],
                    device_password=device_password,
                    door=self._door,
                    lock=self._lock,
                    code=code,
                    code_hash=code_hash,
                    user="homeassistant",
                )
                return
            except JusAuthError as err:
                set_reauth_origin(self.hass, self._entry.entry_id, "cloud")
                self._entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "La sesión cloud fue rechazada; completa la reautenticación"
                ) from err
            except JusError as err:
                # Aún no se ha mandado nada: no hay riesgo de abrir dos veces, pero el
                # acceso local solo existe con contraseña y código, y entonces no hizo
                # falta consultar la cuenta.
                raise HomeAssistantError(
                    "No se pudieron leer de la cuenta la contraseña y el código "
                    f"de apertura ({err})"
                ) from err
            except (CloudAuthError, ConfigEntryAuthFailed) as err:
                set_reauth_origin(self.hass, self._entry.entry_id, "cloud")
                self._entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "La sesión cloud fue rechazada; completa la reautenticación"
                ) from err
            except CloudConnectError as err:
                _LOGGER.debug("Cloud unreachable (%s); trying the local path", err)
                cloud_error = err
            except (CloudUnavailable, CloudError) as err:
                # Error ambiguo (timeout/respuesta): no se reintenta en local
                # para no abrir dos veces.
                raise HomeAssistantError(
                    f"El cloud falló al abrir ({err}); no se reintenta en local"
                ) from err

        if runtime.local is None:
            detail = f" ({cloud_error})" if cloud_error else ""
            raise HomeAssistantError(
                f"No se pudo abrir por la nube{detail} y no hay acceso local configurado"
            )
        if not (code or code_hash):
            raise HomeAssistantError("No se puede abrir en local: falta el código de apertura")
        try:
            await runtime.local.unlock(
                door=self._door, lock=self._lock, code=code, code_hash=code_hash
            )
        except GolmarAuthError as err:
            set_reauth_origin(self.hass, self._entry.entry_id, "monitor")
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                "El monitor rechazó la contraseña del equipo; completa la reautenticación"
            ) from err
        except GolmarUnavailable as err:
            detail = f" (cloud: {cloud_error})" if cloud_error else ""
            raise HomeAssistantError(
                "No se pudo abrir: el monitor está dormido. Abre G2Call+ → Información "
                f"del dispositivo y vuelve a intentarlo{detail}"
            ) from err
        except GolmarError as err:
            raise HomeAssistantError(
                f"El monitor rechazó la apertura ({err})"
            ) from err
