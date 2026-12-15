"""JUS duplex client (tdkcloud) — session for the alarm/events server.

Home Assistant agnostic: receives an ``aiohttp.ClientSession``.

Protocol validated against the real service (docs/WORKLOG.md, Fase 8):

1. ``GET  https://r1-1.qvcloud.net/auth/user;jus_duplex=down``  -> ``jsessionid`` cookie
2. ``POST https://r1-1.qvcloud.net/auth/user;jus_duplex=up``    -> 200 (login envelope)
3. The login response arrives on the **down channel** (poll GETs, correlate by seq).

The session expires in ~25-30 minutes, so the client re-logs silently with the
stored SHA-256 password hash (never the plaintext).

``get-device-list`` uses the same channels, but its answer is a long-poll: the
down GET must already be waiting when the command is posted.
"""

from __future__ import annotations

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import aiohttp

from .const import (
    CLOUD_APP_ID,
    CLOUD_CLIENT_TYPE,
    CLOUD_JUS_HOST,
    CLOUD_OEM_ID,
    JUS_PATH_DOWN,
    JUS_PATH_UP,
    JUS_SESSION_TTL,
    JUS_TIMEOUT,
)
from .live import MediaCredentials
from .net import ssl_param

_LOGGER = logging.getLogger(__name__)

DEVICE_LIST_CLASS = "com.quvii.qvweb.userauth.bean.request.DevListReqContent"
DEVICE_LIST_CONTENT = (
    "<filter></filter><order>0</order><count>0</count><page>0</page><owner></owner>"
)
LONG_POLL_HEAD_START = 0.4  # ventaja del GET sobre el POST

# Resultados que implican credenciales/sesión rechazadas (reauth, sin reintentos).
AUTH_RESULT_CODES = {
    "100004",
    "100100002",
    "100100003",
    "100101001",
    "100101002",
    "100101004",
}


def _cloud_device(uid: str, fields: dict[str, str]) -> CloudDevice:
    return CloudDevice(
        uid=uid,
        name=fields.get("name") or fields.get("memo-name") or uid,
        model=fields.get("model", ""),
        password=fields.get("dynamic-password", ""),
        auth_code=fields.get("out-auth-code", "").lower(),
    )


class JusError(Exception):
    """Base error for JUS operations."""


class JusAuthError(JusError):
    """Credentials rejected (reauth needed)."""


class JusUnavailable(JusError):
    """The JUS service could not be reached."""


@dataclass(frozen=True)
class CloudDevice:
    """Un monitor de la cuenta, tal como lo da la nube.

    La app abre las puertas con estos dos datos: `password` es el
    `dynamic-password` (la contraseña con la que habla con el equipo) y
    `auth_code` es el `out-auth-code`, que es el SHA-256 del código de apertura
    que se fijó en la app (comprobado con una cuenta real).
    """

    uid: str
    name: str
    model: str
    password: str = field(default="", repr=False)
    auth_code: str = field(default="", repr=False)


class GolmarJusClient:
    """Minimal duplex JUS client used to open alarm-server sessions."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        account: str,
        client_id: str,
        password_hash: str,
        host: str = CLOUD_JUS_HOST,
        timeout: float = JUS_TIMEOUT,
        verify_tls: bool = False,
    ) -> None:
        self._session = session
        self._account = account
        self._client_id = client_id
        self._password_hash = password_hash
        self._host = host
        self._timeout = timeout
        self._verify_tls = verify_tls
        self._lock = asyncio.Lock()
        self._cookie: str | None = None
        self._session_id: str | None = None
        self._account_id: str | None = None
        self._logged_in_at: float = 0.0
        self._seq = 0

    # ------------------------------------------------------------------ props
    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def account_id(self) -> str | None:
        return self._account_id

    @property
    def is_session_fresh(self) -> bool:
        return bool(self._session_id) and (
            time.monotonic() - self._logged_in_at < JUS_SESSION_TTL
        )

    # ------------------------------------------------------------------- api
    async def async_ensure_session(self, *, force: bool = False) -> str:
        """Return a valid JUS session id, re-logging in when needed."""
        async with self._lock:
            if not force and self.is_session_fresh:
                return self._session_id  # type: ignore[return-value]
            await self._async_login()
            return self._session_id  # type: ignore[return-value]

    async def async_list_devices(self) -> list[CloudDevice]:
        """Monitores de la cuenta (sirve para dar de alta sin pedir el UID)."""
        devices = []
        for fields in await self._async_device_fields():
            uid = fields.get("id") or fields.get("device-id") or ""
            if uid:
                devices.append(_cloud_device(uid, fields))
        return devices

    async def async_get_device(self, device_uid: str) -> CloudDevice:
        """Un monitor de la cuenta con sus claves de ahora (la nube las rota)."""
        for fields in await self._async_device_fields():
            if device_uid in (fields.get("id"), fields.get("device-id")):
                return _cloud_device(device_uid, fields)
        raise JusError("JUS: el monitor no está en la cuenta")

    async def async_get_media_credentials(self, device_uid: str) -> MediaCredentials:
        """Return the live-video keys of a monitor (the cloud rotates them)."""
        for fields in await self._async_device_fields():
            if device_uid not in (fields.get("id"), fields.get("device-id")):
                continue
            key = fields.get("data-encode-key", "").encode()[:32]
            password = fields.get("dynamic-password", "")
            if len(key) != 32 or not password:
                raise JusError("JUS: el monitor no tiene claves de vídeo")
            try:
                expires = datetime.fromisoformat(fields.get("password-expired", ""))
            except ValueError:
                expires = None
            return MediaCredentials(key, password, expires)
        raise JusError("JUS: el monitor no está en la cuenta")

    # -------------------------------------------------------------- internals
    async def _async_device_fields(self) -> list[dict[str, str]]:
        """Campos de cada monitor de la lista, renovando la sesión si hace falta."""
        async with self._lock:
            root = None
            if self.is_session_fresh:
                root = await self._async_device_list()
            if root is None:  # sin sesión, o caducada en el servidor
                await self._async_login()
                root = await self._async_device_list()
        if root is None:
            raise JusUnavailable("JUS: get-device-list sin respuesta")
        return [
            {child.tag.replace("_", "-"): (child.text or "").strip() for child in device}
            for device in root.iterfind("content//device")
        ]

    async def _async_device_list(self) -> ET.Element | None:
        """Send get-device-list; ``None`` if the session is no longer valid."""
        self._seq += 1
        seq = str(self._seq)
        body = self._envelope_for(
            "get-device-list", seq, DEVICE_LIST_CONTENT, content_class=DEVICE_LIST_CLASS
        )
        down = asyncio.create_task(self._request("GET", JUS_PATH_DOWN))
        try:
            await asyncio.sleep(LONG_POLL_HEAD_START)
            status, _ = await self._request("POST", JUS_PATH_UP, data=body)
            if status != 200:
                return None
            for _attempt in range(4):
                _status, raw = await down
                try:
                    root = ET.fromstring(raw.decode("utf-8", "replace").strip())
                except ET.ParseError:
                    root = None
                if root is not None and (root.findtext("header/seq") or seq).strip() == seq:
                    result = (root.findtext("header/result") or "").strip()
                    return root if result == "0" else None
                down = asyncio.create_task(self._request("GET", JUS_PATH_DOWN))
            return None
        finally:
            if not down.done():
                down.cancel()
            await asyncio.gather(down, return_exceptions=True)

    def _envelope_for(
        self, command: str, seq: str, content: str, *, content_class: str
    ) -> bytes:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<envelope><header><client>"
            f"<app>{CLOUD_APP_ID}</app><id>{self._client_id}</id>"
            f"<oem>{CLOUD_OEM_ID}</oem><type>{CLOUD_CLIENT_TYPE}</type>"
            "</client>"
            f"<command>{command}</command><flag>tdkcloud</flag><seq>{seq}</seq>"
            f"<session>{self._session_id}</session><user-data></user-data><version></version>"
            f'</header><content class="{content_class}">{content}</content></envelope>'
        ).encode()

    def _envelope(self) -> bytes:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<envelope><header><client>"
            f"<app>{CLOUD_APP_ID}</app><id>{self._client_id}</id>"
            f"<oem>{CLOUD_OEM_ID}</oem><type>{CLOUD_CLIENT_TYPE}</type>"
            "</client>"
            "<command>login</command><flag>tdkcloud</flag><seq>0</seq>"
            "<session></session><user-data></user-data><version></version>"
            "</header><content>"
            f"<account>{self._account}</account>"
            f"<password>{self._password_hash}</password>"
            "<auth-type>0</auth-type><auth-code></auth-code>"
            "<ip-region-id>0</ip-region-id>"
            "</content></envelope>"
        )
        return xml.encode("utf-8")

    async def _request(self, method: str, path: str, *, data: bytes | None = None):
        url = f"https://{self._host}{path}"
        headers = {
            "User-Agent": "okhttp/4.9.1",
            "Accept-Language": "es-ES",
            "charset": "utf-8",
            "Connection": "close",
        }
        if self._cookie:
            headers["Cookie"] = self._cookie
        if data is not None:
            headers["Content-Type"] = "application/xml"
        try:
            async with self._session.request(
                method,
                url,
                data=data,
                headers=headers,
                ssl=ssl_param(self._verify_tls),
                timeout=aiohttp.ClientTimeout(total=self._timeout),
            ) as resp:
                cookie = resp.cookies.get("jsessionid")
                if cookie is not None:
                    self._cookie = f"jsessionid={cookie.value}"
                return resp.status, await resp.read()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise JusUnavailable(f"JUS request failed: {err}") from err

    @staticmethod
    def _parse(raw: bytes) -> dict[str, Any] | None:
        text = raw.decode("utf-8", "replace").strip()
        if not text.startswith("<"):
            return None
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return None
        header = root.find("header")
        if header is None:
            return None
        session = header.find("session")
        content = root.find("content")
        return {
            "result": header.findtext("result"),
            "session_id": session.findtext("id") if session is not None else None,
            "content": {child.tag: (child.text or "") for child in content}
            if content is not None
            else {},
        }

    async def _async_login(self) -> None:
        _LOGGER.debug("JUS: iniciando login duplex")
        # El servidor responde 404 si se reutiliza el jsessionid de una sesión
        # caducada: abrir siempre un canal down nuevo antes del login.
        self._cookie = None
        self._session_id = None
        # 1) Abrir el canal down (obtiene la cookie de transporte).
        await self._request("GET", JUS_PATH_DOWN)
        # 2) Enviar el login por el canal up.
        status, _ = await self._request("POST", JUS_PATH_UP, data=self._envelope())
        if status != 200:
            # El rechazo de credenciales llega en el <result> del cuerpo; un
            # HTTP distinto de 200 es un fallo de transporte/servidor.
            raise JusUnavailable(f"JUS login HTTP {status}")
        # 3) Leer la respuesta por el canal down (correlación por seq).
        response: dict[str, Any] | None = None
        for _attempt in range(8):
            _status, raw = await self._request("GET", JUS_PATH_DOWN)
            parsed = self._parse(raw)
            if parsed is not None:
                response = parsed
                break
            await asyncio.sleep(1.0)
        if response is None:
            raise JusUnavailable("JUS: sin respuesta por el canal down")

        result = str(response.get("result"))
        if result != "0":
            if result in AUTH_RESULT_CODES:
                raise JusAuthError(f"JUS rejected the credentials (result={result})")
            raise JusError(f"JUS login failed (result={result})")

        self._session_id = response.get("session_id") or ""
        self._account_id = str(response["content"].get("account-id") or "")
        self._logged_in_at = time.monotonic()
        _LOGGER.debug("JUS: sesión renovada (account-id presente=%s)", bool(self._account_id))
