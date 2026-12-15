"""Sirve la tarjeta de puerta (`custom:golmar-door-card`) al panel de Home Assistant."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILE = Path(__file__).parent / "www" / "golmar-door-card.js"
CARD_URL = f"/{DOMAIN}/golmar-door-card.js"


async def async_register_card(hass: HomeAssistant) -> None:
    """Publica el fichero de la tarjeta y lo carga en todos los paneles.

    Sin recurso que añadir a mano: el panel lo pide con la versión de la
    integración, así que una actualización no se queda con la tarjeta vieja en caché.
    """
    # Home Assistant sin interfaz (o en tests): no hay a quién servírselo.
    if getattr(hass, "http", None) is None or "frontend" not in hass.config.components:
        _LOGGER.debug("Sin interfaz web: no se registra la tarjeta de puerta")
        return
    from homeassistant.components.frontend import add_extra_js_url  # noqa: PLC0415
    from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415

    integration = await async_get_integration(hass, DOMAIN)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)]
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")
