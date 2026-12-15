"""El aviso de timbre en los móviles y la apertura desde el propio aviso.

Cuando el servidor de alarmas da un timbre nuevo, se manda una notificación de la
app Companion a los móviles elegidos en las opciones: suena como una alarma, lleva
la cámara de la placa que ha sonado y trae botones para ver y abrir. Los botones
vuelven como el evento `mobile_app_notification_action`; solo abren los botones de
puerta de esta misma entrada.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .alarm_api import AlarmEvent
from .const import CONF_DOORS, CONF_NOTIFY_DEVICES, CONF_NOTIFY_PATH, DOMAIN, EVENT_TYPE_MAP
from .doors import panel_doors

_LOGGER = logging.getLogger(__name__)

NOTIFICATION_TAG = "golmar_ring"
ACTION_PREFIX = "GOLMAR_OPEN:"
ACTION_EVENT = "mobile_app_notification_action"
# Android muestra como mucho tres botones: «Ver» y dos aperturas.
MAX_OPEN_BUTTONS = 2
ANDROID_TIMEOUT = 60

TEXTS = {
    "es": {
        "title": "Llaman al porterillo",
        "at": "Han llamado en {panel}",
        "anywhere": "Han llamado a la puerta",
        "view": "Ver",
        "open": "Abrir {name}",
        "open_lock": "Abrir {name} · cerradura {lock}",
    },
    "en": {
        "title": "Someone is at the door",
        "at": "Someone rang at {panel}",
        "anywhere": "Someone rang at the door",
        "view": "View",
        "open": "Open {name}",
        "open_lock": "Open {name} · lock {lock}",
    },
}


def _mobile_app_helpers() -> tuple[Callable[..., Any], Callable[..., Any]]:
    """Las dos ayudas de la app Companion que usa su propia acción de dispositivo."""
    from homeassistant.components.mobile_app.util import (  # noqa: PLC0415
        get_notify_service,
        webhook_id_from_device_id,
    )

    return webhook_id_from_device_id, get_notify_service


def phone_targets(hass: HomeAssistant, device_ids: list[str]) -> list[tuple[str, str]]:
    """Servicio de aviso y `webhook_id` de cada móvil elegido que se pueda avisar.

    Es lo mismo que hace la acción de dispositivo de la app Companion: el servicio
    se busca por el dispositivo, así que sobrevive a que el móvil cambie de nombre.
    """
    try:
        webhook_id_from_device_id, get_notify_service = _mobile_app_helpers()
    except ImportError:
        _LOGGER.warning("La app Companion no está disponible: no se puede avisar al móvil")
        return []
    targets: list[tuple[str, str]] = []
    for device_id in device_ids:
        try:
            webhook_id = webhook_id_from_device_id(hass, device_id)
            service = get_notify_service(hass, webhook_id) if webhook_id else None
        except (KeyError, AttributeError):
            service = None
        if service is None or webhook_id is None:
            _LOGGER.warning("Un móvil elegido para los avisos ya no está en la app Companion")
            continue
        targets.append((service, webhook_id))
    return targets


class GolmarNotifier:
    """Escucha los timbres y los botones de los avisos de una entrada."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry

    @callback
    def async_start(self) -> Callable[[], None]:
        """Empieza a escuchar; devuelve la función que deja de hacerlo."""
        runtime = self._entry.runtime_data
        stop_events = runtime.events.async_add_listener(self._handle_events)
        stop_actions = self._hass.bus.async_listen(ACTION_EVENT, self._handle_action)

        @callback
        def stop() -> None:
            stop_events()
            stop_actions()

        return stop

    # --------------------------------------------------------------- timbre
    @callback
    def _handle_events(self) -> None:
        events = self._entry.runtime_data.events
        # Si el sondeo falla, el coordinador avisa a sus oyentes con los datos de
        # antes, y sus «nuevos» serían los de hace un momento.
        if not events.data or not events.last_update_success:
            return
        for event in events.data.new_events:
            if EVENT_TYPE_MAP.get(event.event_type) == "ring":
                self._entry.async_create_task(
                    self._hass, self._async_notify(event), "golmar_ring_notification"
                )

    async def _async_notify(self, event: AlarmEvent) -> None:
        targets = phone_targets(self._hass, self._devices())
        if not targets:
            return
        texts = self._texts()
        panel = event.source_name.strip()
        message = texts["at"].format(panel=panel) if panel else texts["anywhere"]
        data = self._payload(event, texts)
        for service, webhook_id in targets:
            await self._async_send(
                service, webhook_id, {"title": texts["title"], "message": message, "data": data}
            )

    def _payload(self, event: AlarmEvent, texts: dict[str, str]) -> dict[str, Any]:
        config = self._entry.runtime_data.config
        path = (config.get(CONF_NOTIFY_PATH) or "").strip()
        data: dict[str, Any] = {
            "tag": NOTIFICATION_TAG,
            "group": NOTIFICATION_TAG,
            "ttl": 0,
            "priority": "high",
            "importance": "high",
            "channel": "alarm_stream",
            "timeout": ANDROID_TIMEOUT,
            "push": {"interruption-level": "time-sensitive"},
        }
        actions: list[dict[str, Any]] = []
        if path:
            data["clickAction"] = path
            data["url"] = path
            actions.append({"action": "URI", "title": texts["view"], "uri": path})

        uid = self._entry.runtime_data.coordinator.device_uid
        registry = er.async_get(self._hass)
        found = panel_doors(event.source_name, config.get(CONF_DOORS) or {})
        if found is not None:
            channel, name, locks = found
            camera = registry.async_get_entity_id("camera", DOMAIN, f"{uid}_live_{channel}")
            # La imagen del propio timbre si la nube la trae; si no, la última
            # imagen de la cámara de la placa. `entity_id` es el vídeo de iPhone.
            snapshot = (
                registry.async_get_entity_id("camera", DOMAIN, f"{uid}_snapshot")
                if event.snapshot_url
                else None
            )
            if image := snapshot or camera:
                data["image"] = f"/api/camera_proxy/{image}"
            if camera:
                data["entity_id"] = camera
            opens = 0
            for lock in locks:
                button = registry.async_get_entity_id(
                    "button", DOMAIN, f"{uid}_door_{channel}_lock_{lock}"
                )
                registered = registry.async_get(button) if button else None
                if registered is None or registered.disabled:
                    continue
                key = "open" if lock == locks[0] else "open_lock"
                actions.append(
                    {
                        "action": f"{ACTION_PREFIX}{button}",
                        "title": texts[key].format(name=name, lock=lock),
                        # iPhone: pide desbloquear el móvil antes de abrir.
                        "authenticationRequired": True,
                    }
                )
                opens += 1
                if opens == MAX_OPEN_BUTTONS:
                    break
        if actions:
            data["actions"] = actions
        return data

    # ------------------------------------------------------------- apertura
    @callback
    def _handle_action(self, event: Event) -> None:
        action = str(event.data.get("action") or "")
        if not action.startswith(ACTION_PREFIX):
            return
        entity_id = action[len(ACTION_PREFIX) :]
        if entity_id not in self._door_buttons():
            return  # de otra entrada, o no es un botón de puerta nuestro
        self._entry.async_create_task(
            self._hass, self._async_open(entity_id), "golmar_notification_open"
        )

    async def _async_open(self, entity_id: str) -> None:
        try:
            await self._hass.services.async_call(
                "button", "press", {"entity_id": entity_id}, blocking=True
            )
        except HomeAssistantError as err:
            _LOGGER.warning("No se pudo abrir desde el aviso (%s): %s", entity_id, err)
            return
        # La puerta ya está abierta: el aviso sobra, en todos los móviles.
        for service, webhook_id in phone_targets(self._hass, self._devices()):
            await self._async_send(
                service,
                webhook_id,
                {"message": "clear_notification", "data": {"tag": NOTIFICATION_TAG}},
            )

    # ---------------------------------------------------------------- ayudas
    async def _async_send(self, service: str, webhook_id: str, payload: dict[str, Any]) -> None:
        try:
            await self._hass.services.async_call(
                "notify", service, {"target": [webhook_id], **payload}, blocking=True
            )
        except HomeAssistantError as err:
            # Un móvil sin conexión no deja sin aviso a los demás.
            _LOGGER.warning("No se pudo avisar a %s: %s", service, err)

    def _devices(self) -> list[str]:
        return list(self._entry.runtime_data.config.get(CONF_NOTIFY_DEVICES) or [])

    def _door_buttons(self) -> set[str]:
        registry = er.async_get(self._hass)
        return {
            item.entity_id
            for item in er.async_entries_for_config_entry(registry, self._entry.entry_id)
            if item.domain == "button"
        }

    def _texts(self) -> dict[str, str]:
        return TEXTS["es" if self._hass.config.language.startswith("es") else "en"]
