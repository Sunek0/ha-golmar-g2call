"""Constants for the Golmar G2Call+ integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "golmar_g2call"
MANUFACTURER: Final = "Golmar/Qualvision"
DEFAULT_NAME: Final = "Golmar G2Call+"
DEFAULT_MODEL: Final = "ART4HW/G2+"

PLATFORMS: Final = ["button", "binary_sensor", "sensor"]

# --- Config entry keys -------------------------------------------------------
CONF_ACCOUNT: Final = "account"
CONF_ACCOUNT_PASSWORD: Final = "account_password"
CONF_DEVICE_UID: Final = "device_uid"
CONF_DEVICE_PASSWORD: Final = "device_password"
CONF_DEVICE_MODEL: Final = "device_model"
CONF_UNLOCK_CODE: Final = "unlock_code"
CONF_HOST: Final = "host"
CONF_PORT: Final = "port"
CONF_SCHEME: Final = "scheme"
CONF_VERIFY_TLS: Final = "verify_tls"
CONF_CLIENT_ID: Final = "client_id"
CONF_REGION_ID: Final = "region_id"
CONF_DOORS: Final = "doors"
# Móviles (dispositivos de la app Companion) que reciben el aviso de timbre y
# ruta del panel que se abre al tocarlo.
CONF_NOTIFY_DEVICES: Final = "notify_devices"
CONF_NOTIFY_PATH: Final = "notify_path"

# --- Cloud (apertura primaria por OpenAPI) -----------------------------------
CLOUD_OAUTH_HOST: Final = "r1-2.qvcloud.net"
CLOUD_OAUTH_PATH: Final = "/qvoauthv2/token"
CLOUD_API_HOST: Final = "tdkopenapir1.qvcloud.net"
CLOUD_SERVER_INFO_PATH: Final = "/openapi-tdk/client/user/findUserServerInfo"
CLOUD_SYNC_PATH: Final = "/openapi-tdk/devctr/synccontrol/singledev"

# --- JUS (sesión para el servidor de alarmas) --------------------------------
CLOUD_JUS_HOST: Final = "r1-1.qvcloud.net"
JUS_PATH_UP: Final = "/auth/user;jus_duplex=up"
JUS_PATH_DOWN: Final = "/auth/user;jus_duplex=down"
JUS_TIMEOUT: Final = 20.0
# La sesión JUS observada caduca en ~25-30 min; renovar con margen.
JUS_SESSION_TTL: Final = 20 * 60

# --- Servidor de alarmas (eventos) -------------------------------------------
ALARM_HOSTS: Final = ["r1-9.qvcloud.net:4443", "r1-2.qvcloud.net:4443"]
ALARM_PATH: Final = "/UserAlarm"
ALARM_TIMEOUT: Final = 20.0
ALARM_AUTHSERVER: Final = "r1-1.qvcloud.net"
ALARM_LOGIN_NOTIFY_LANG: Final = "Spanish"
ALARM_LOGIN_TIMEZONE: Final = "GMT+02:00"
# Filtro exacto que envía la UI de la app V2.9 (capturado con Frida).
ALARM_EVENT_TYPES: Final = [19, 45, 6, 16, 34, 35, 36, 37, 63, 2, 21, 23]
ALARM_RESULT_SESSION: Final = "1019"  # CONNECT_SERVE_FAIL -> sesión JUS caducada
ALARM_RESULT_SESSION_ERROR: Final = "1012"  # SESSION_ERROR -> sesión de alarmas inválida
ALARM_RESULT_CONTENT_TYPE: Final = "1009"
ALARM_RESULT_DATA: Final = "1013"
# Mapeo de tipos del servidor a tipos de evento de HA.
# 19 = "llamada" en el servidor: es lo que genera **cada pulsación del timbre**
# de una placa (verificado en vivo 2026-11-04 con Portal y Puerta principal),
# por eso se traduce a `ring`. 20 = llamada ya recibida/contestada.
EVENT_TYPE_MAP: Final = {
    7: "ring",
    19: "ring",
    20: "call",
    38: "call",
    39: "call",
    45: "call",
    46: "call",
    63: "unlock",
}

CONF_EVENT_POLL_INTERVAL: Final = "event_poll_interval"
# Medido: con 1,5 s de sondeo la latencia real fue 1-2 s. 5 s por defecto deja
# latencia < 6 s sin castigar al servicio; se puede bajar a 2 s en opciones.
DEFAULT_EVENT_POLL_INTERVAL: Final = 5
MIN_EVENT_POLL_INTERVAL: Final = 2
MAX_EVENT_POLL_INTERVAL: Final = 120

CLOUD_OEM_ID: Final = "G0053,A0053"
CLOUD_APP_ID: Final = "4053"
CLOUD_CLIENT_TYPE: Final = "0"
# region_id=0 hangs the backend (validated 2026-10-22); this account lives in
# region 1 (host r1-2 = region 1, server 2).
DEFAULT_REGION_ID: Final = 1
CLOUD_TIMEOUT: Final = 20.0
# Refresh the access token proactively: never wait for a 401.
TOKEN_REFRESH_MARGIN: Final = timedelta(minutes=5)

# --- Local CGI (fallback) ----------------------------------------------------
DEFAULT_CGI_PORT: Final = 443
DEFAULT_CGI_SCHEME: Final = "https"
CGI_PATH: Final = "/tdkcgi"
CGI_TIMEOUT: Final = 8.0
CGI_IDENTIFY_RETRY_DELAY: Final = 1.0
CGI_USERNAME: Final = "admin"

CMD_PRODUCT_INFO: Final = "get.product.info"
CMD_SYSTEM_INFO: Final = "get.system.info"
CMD_ATTACH_INFO: Final = "get.device.attachInfo"
CMD_OPENDOOR: Final = "set.device.opendoor"

# Las puertas son una lista libre de pares canal/cerradura (doors.py). Estas claves
# son las de las entradas que se dieron de alta con las dos puertas fijas.
LEGACY_DOOR_KEYS: Final = ("principal", "portal")

# --- Runtime -----------------------------------------------------------------
UPDATE_INTERVAL: Final = timedelta(minutes=15)
UNLOCK_RATE_LIMIT: Final = 3.0  # seconds between unlocks, shared cloud/local

# --- CGI protocol result codes (body/error) ---------------------------------
CGI_ERRORS: Final = {
    0: "ok",
    -1: "invalid_envelope",
    -3: "invalid_unlock_code",
    -4: "device_busy",
    -5: "device_locked",
    -6: "channel_disabled",
    -7: "lock_disabled",
    -10: "unknown_command",
    401: "invalid_device_credentials",
}

# --- Cloud OAuth result codes (validated 2026-10-22) ------------------------
OAUTH_RESULT_PASSWORD_ERROR: Final = -20
OAUTH_RESULT_INVALID_CLIENT: Final = -11  # shown as "fail code:100101122"
