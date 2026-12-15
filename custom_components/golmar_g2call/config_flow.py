"""Config, reauth, reconfigure and options flows for Golmar G2Call+."""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .api import DoorLock, GolmarAuthError, GolmarError, GolmarLocalClient, GolmarUnavailable
from .const import (
    CGI_IDENTIFY_RETRY_DELAY,
    CONF_ACCOUNT,
    CONF_ACCOUNT_PASSWORD,
    CONF_CLIENT_ID,
    CONF_DEVICE_MODEL,
    CONF_DEVICE_PASSWORD,
    CONF_DEVICE_UID,
    CONF_DOORS,
    CONF_EVENT_POLL_INTERVAL,
    CONF_HOST,
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_PATH,
    CONF_PORT,
    CONF_REGION_ID,
    CONF_SCHEME,
    CONF_UNLOCK_CODE,
    CONF_VERIFY_TLS,
    DEFAULT_CGI_PORT,
    DEFAULT_CGI_SCHEME,
    DEFAULT_EVENT_POLL_INTERVAL,
    DEFAULT_MODEL,
    DEFAULT_REGION_ID,
    DOMAIN,
    MAX_EVENT_POLL_INTERVAL,
    MIN_EVENT_POLL_INTERVAL,
)
from .doors import (
    DoorsError,
    add_found,
    door_label,
    doors_from_choice,
    doors_to_text,
    factory_doors,
    parse_doors,
)
from .jus import CloudDevice, GolmarJusClient, JusAuthError, JusError
from .oauth import CloudAuthError, CloudUnavailable, GolmarOAuth, hash_password
from .origins import pop_reauth_origin
from .runtime import entry_config

_LOGGER = logging.getLogger(__name__)

PASSWORD = selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
_DOORS_SELECTOR = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
CONF_DETECT_DOORS = "detect_doors"


def _client_id() -> str:
    return "003-4053-" + secrets.token_hex(8)


def _user_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_ACCOUNT, default=defaults.get(CONF_ACCOUNT, "")): str,
            # The account password is stored only as SHA-256: never prefill it
            # (submitting the hash would hash it twice). Empty = keep current.
            vol.Optional(CONF_ACCOUNT_PASSWORD, default=""): selector.TextSelector(PASSWORD),
            vol.Required(CONF_DEVICE_UID, default=defaults.get(CONF_DEVICE_UID, "")): str,
            vol.Optional(
                CONF_DEVICE_PASSWORD, default=defaults.get(CONF_DEVICE_PASSWORD, "")
            ): selector.TextSelector(PASSWORD),
            vol.Optional(
                CONF_UNLOCK_CODE, default=defaults.get(CONF_UNLOCK_CODE, "")
            ): selector.TextSelector(PASSWORD),
            vol.Optional(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_CGI_PORT)): int,
            vol.Required(
                CONF_SCHEME, default=defaults.get(CONF_SCHEME, DEFAULT_CGI_SCHEME)
            ): vol.In(["https", "http"]),
            vol.Required(
                CONF_VERIFY_TLS, default=defaults.get(CONF_VERIFY_TLS, False)
            ): bool,
        }
    )


class GolmarG2CallConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the Golmar G2Call+ config and reauth flows."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._devices: dict[str, CloudDevice] = {}
        self._candidates: dict[str, DoorLock] = {
            f"{d.door}/{d.lock}": d for d in factory_doors()
        }
        self._from_panel = False  # las placas ofrecidas son las que dio el monitor

    # ------------------------------------------------------------------ user
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pide solo la cuenta: el monitor, el código y la contraseña salen de la nube."""
        errors: dict[str, str] = {}
        if user_input is not None:
            account = user_input[CONF_ACCOUNT].strip()
            password = user_input.get(CONF_ACCOUNT_PASSWORD) or ""
            if not password:
                errors["base"] = "invalid_auth"
            else:
                client_id = _client_id()
                oauth = GolmarOAuth(
                    async_get_clientsession(self.hass), client_id=client_id, verify_tls=False
                )
                try:
                    await oauth.login(account, password)
                    devices = await self._async_list_devices(account, password, client_id)
                except (CloudAuthError, JusAuthError):
                    errors["base"] = "invalid_auth"
                except (CloudUnavailable, JusError, aiohttp.ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"
                else:
                    configured = {entry.unique_id for entry in self._async_current_entries()}
                    pending = [device for device in devices if device.uid not in configured]
                    if devices and not pending:
                        return self.async_abort(reason="already_configured")
                    if not pending:
                        errors["base"] = "no_devices"
                    else:
                        self._data = {
                            CONF_ACCOUNT: account,
                            CONF_ACCOUNT_PASSWORD: hash_password(password),
                            CONF_CLIENT_ID: client_id,
                            CONF_REGION_ID: DEFAULT_REGION_ID,
                            CONF_VERIFY_TLS: False,
                            CONF_PORT: DEFAULT_CGI_PORT,
                            CONF_SCHEME: DEFAULT_CGI_SCHEME,
                            # El acceso local es opcional: se activa en Reconfigurar.
                            CONF_HOST: "",
                            CONF_DEVICE_PASSWORD: "",
                            CONF_UNLOCK_CODE: "",
                        }
                        self._devices = {device.uid: device for device in pending}
                        if len(pending) == 1:
                            return await self._async_choose(pending[0])
                        return await self.async_step_device()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ACCOUNT, default=(user_input or {}).get(CONF_ACCOUNT, "")
                    ): str,
                    vol.Required(CONF_ACCOUNT_PASSWORD, default=""): selector.TextSelector(
                        PASSWORD
                    ),
                }
            ),
            errors=errors,
        )

    async def _async_list_devices(
        self, account: str, password: str, client_id: str
    ) -> list[CloudDevice]:
        """Los monitores de la cuenta, con una sesión JUS que no se conserva."""
        session = async_create_clientsession(
            self.hass, verify_ssl=False, cookie_jar=aiohttp.DummyCookieJar()
        )
        try:
            jus = GolmarJusClient(
                session,
                account=account,
                client_id=client_id,
                password_hash=hash_password(password),
            )
            return await jus.async_list_devices()
        finally:
            await session.close()

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Elige el monitor cuando la cuenta tiene más de uno."""
        if user_input is not None:
            return await self._async_choose(self._devices[user_input[CONF_DEVICE_UID]])
        options = [
            selector.SelectOptionDict(
                value=device.uid,
                label=f"{device.name} ({device.model}) · {device.uid}"
                if device.model
                else f"{device.name} · {device.uid}",
            )
            for device in self._devices.values()
        ]
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_UID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def _async_choose(self, device: CloudDevice) -> ConfigFlowResult:
        await self.async_set_unique_id(device.uid)
        self._abort_if_unique_id_configured()
        self._data[CONF_DEVICE_UID] = device.uid
        self._data[CONF_DEVICE_MODEL] = device.model or DEFAULT_MODEL
        return await self.async_step_doors()

    async def async_step_doors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Las placas del monitor que se añaden.

        La cuenta no las dice: solo el monitor, por su CGI local. Con la contraseña del
        equipo se leen de él (y queda activado el acceso local); sin ella se ofrecen las
        de fábrica.
        """
        errors: dict[str, str] = {}
        chosen: list[str] | None = None
        if user_input is not None:
            password = (user_input.get(CONF_DEVICE_PASSWORD) or "").strip()
            chosen = user_input.get(CONF_DOORS) or []
            if password and not self._from_panel:
                try:
                    found, host = await self._async_read_panel_doors(password)
                except GolmarAuthError:
                    errors[CONF_DEVICE_PASSWORD] = "invalid_device_auth"
                except GolmarError:
                    errors[CONF_DEVICE_PASSWORD] = "cannot_read_doors"
                else:
                    self._candidates = {f"{d.door}/{d.lock}": d for d in found}
                    self._from_panel = True
                    self._data |= {CONF_DEVICE_PASSWORD: password, CONF_HOST: host}
                    chosen = None  # se muestran las leídas, con las de la cerradura 1 marcadas
            else:
                data = {
                    **self._data,
                    CONF_DOORS: doors_from_choice(chosen, self._candidates),
                }
                return self.async_create_entry(
                    title=f"Golmar G2Call+ ({data[CONF_DEVICE_UID]})",
                    data=data,
                )

        if chosen is None:
            chosen = [value for value, item in self._candidates.items() if item.lock == 1]
            if not self._from_panel:
                chosen = chosen[:1]  # la primera placa: la que casi todos tienen
        schema: dict[Any, Any] = {
            vol.Optional(CONF_DOORS, default=chosen): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        {"value": value, "label": door_label(item)}
                        for value, item in self._candidates.items()
                    ],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        }
        if not self._from_panel:
            schema[vol.Optional(CONF_DEVICE_PASSWORD, default="")] = selector.TextSelector(
                PASSWORD
            )
        return self.async_show_form(
            step_id="doors",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "source": (
                    "Estas son las placas que ha dado el monitor."
                    if self._from_panel
                    else "Son las placas de fábrica, con nombres genéricos."
                )
            },
        )

    async def _async_read_panel_doors(self, password: str) -> tuple[list[DoorLock], str]:
        """Despierta el monitor por la nube y le pide sus placas por el CGI."""
        from .ust import async_wake  # a la hora de usarlo: arrastra paho

        wake = await async_wake(
            self.hass,
            client_id=self._data[CONF_CLIENT_ID],
            device_uid=self._data[CONF_DEVICE_UID],
        )
        if not wake.addresses:
            raise GolmarUnavailable("el monitor no ha dicho dónde está")
        session = async_get_clientsession(self.hass)
        failure: GolmarError = GolmarUnavailable("el monitor no contesta")
        for attempt in range(2):
            for address in wake.addresses:
                client = GolmarLocalClient(
                    session,
                    host=address,
                    device_password=password,
                    port=DEFAULT_CGI_PORT,
                    scheme=DEFAULT_CGI_SCHEME,
                    verify_tls=False,
                )
                try:
                    return await client.get_attachment_info(), address
                except GolmarAuthError:
                    raise
                except GolmarError as err:
                    failure = err
            if not attempt:
                await asyncio.sleep(CGI_IDENTIFY_RETRY_DELAY)  # el CGI tarda en abrir
        raise failure

    # ------------------------------------------------------------ reconfigure
    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update connection data and credentials without recreating the entry."""
        entry = self._get_reconfigure_entry()
        current = entry_config(entry)
        errors: dict[str, str] = {}

        if user_input is not None:
            data = dict(entry.data)
            host = (user_input.get(CONF_HOST) or "").strip()
            password = user_input.get(CONF_ACCOUNT_PASSWORD) or ""
            if password:
                oauth = GolmarOAuth(
                    async_get_clientsession(self.hass),
                    client_id=current.get(CONF_CLIENT_ID) or _client_id(),
                    verify_tls=user_input[CONF_VERIFY_TLS],
                )
                try:
                    await oauth.login(user_input[CONF_ACCOUNT], password)
                except CloudAuthError:
                    errors["base"] = "invalid_auth"
                except CloudUnavailable:
                    errors["base"] = "cannot_connect"
                else:
                    data[CONF_ACCOUNT] = user_input[CONF_ACCOUNT].strip()
                    data[CONF_ACCOUNT_PASSWORD] = hash_password(password)

            if not errors:
                device_password = user_input.get(CONF_DEVICE_PASSWORD) or ""
                if device_password and not host:
                    data[CONF_DEVICE_PASSWORD] = device_password  # IP: se aprende sola
                elif device_password:
                    local = GolmarLocalClient(
                        async_get_clientsession(self.hass),
                        host=host,
                        device_password=device_password,
                        port=user_input[CONF_PORT],
                        scheme=user_input[CONF_SCHEME],
                        verify_tls=user_input[CONF_VERIFY_TLS],
                    )
                    try:
                        await local.identify()
                    except GolmarUnavailable:
                        pass  # asleep: accept, the fallback path will report it
                    except GolmarAuthError:
                        errors["base"] = "invalid_device_auth"
                    else:
                        data[CONF_DEVICE_PASSWORD] = device_password

            if not errors:
                data.update(
                    {
                        CONF_ACCOUNT: user_input[CONF_ACCOUNT].strip(),
                        CONF_HOST: host,
                        CONF_PORT: user_input[CONF_PORT],
                        CONF_SCHEME: user_input[CONF_SCHEME],
                        CONF_VERIFY_TLS: user_input[CONF_VERIFY_TLS],
                    }
                )
                # El UID identifica el dispositivo y el unique_id de la entrada:
                # no se puede cambiar desde Reconfigure.
                data[CONF_DEVICE_UID] = entry.data[CONF_DEVICE_UID]
                if user_input.get(CONF_UNLOCK_CODE):
                    data[CONF_UNLOCK_CODE] = user_input[CONF_UNLOCK_CODE]
                return self.async_update_reload_and_abort(
                    entry, data=data, reason="reconfigure_successful"
                )

        schema_dict = dict(_user_schema({**current, **entry.options}).schema)
        schema_dict.pop(CONF_DEVICE_UID, None)
        schema = vol.Schema(schema_dict)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
        )

    # ----------------------------------------------------------------- reauth
    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Start reauth for either the monitor password or the cloud chain."""
        entry = self._get_reauth_entry()
        self._reauth_origin = pop_reauth_origin(self.hass, entry.entry_id)
        if self._reauth_origin == "cloud":
            return await self.async_step_reauth_confirm_cloud()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the monitor device password."""
        entry = self._get_reauth_entry()
        current = entry_config(entry)
        errors: dict[str, str] = {}

        if user_input is not None:
            value = user_input.get(CONF_DEVICE_PASSWORD) or ""
            local = GolmarLocalClient(
                async_get_clientsession(self.hass),
                host=current[CONF_HOST],
                device_password=value,
                port=current[CONF_PORT],
                scheme=current[CONF_SCHEME],
                verify_tls=current[CONF_VERIFY_TLS],
            )
            try:
                await local.identify()
            except GolmarAuthError:
                errors["base"] = "invalid_device_auth"
            except GolmarUnavailable:
                errors["base"] = "cannot_connect"
            else:
                data = dict(entry.data)
                data[CONF_DEVICE_PASSWORD] = value
                return self.async_update_reload_and_abort(
                    entry, data=data, reason="reauth_successful"
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {vol.Required(CONF_DEVICE_PASSWORD, default=""): selector.TextSelector(PASSWORD)}
            ),
            errors=errors,
        )

    async def async_step_reauth_confirm_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cloud account password."""
        entry = self._get_reauth_entry()
        current = entry_config(entry)
        errors: dict[str, str] = {}

        if user_input is not None:
            value = user_input.get(CONF_ACCOUNT_PASSWORD) or ""
            oauth = GolmarOAuth(
                async_get_clientsession(self.hass),
                client_id=current[CONF_CLIENT_ID],
                verify_tls=current[CONF_VERIFY_TLS],
            )
            try:
                await oauth.login(current[CONF_ACCOUNT], value)
            except CloudAuthError:
                errors["base"] = "invalid_auth"
            except CloudUnavailable:
                errors["base"] = "cannot_connect"
            else:
                data = dict(entry.data)
                data[CONF_ACCOUNT_PASSWORD] = hash_password(value)
                return self.async_update_reload_and_abort(
                    entry, data=data, reason="reauth_successful"
                )

        return self.async_show_form(
            step_id="reauth_confirm_cloud",
            data_schema=vol.Schema(
                {vol.Required(CONF_ACCOUNT_PASSWORD, default=""): selector.TextSelector(PASSWORD)}
            ),
            errors=errors,
        )

    # ---------------------------------------------------------------- options
    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return GolmarOptionsFlow()


class GolmarOptionsFlow(OptionsFlow):
    """Options for the Golmar G2Call+ entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        current = entry_config(self.config_entry)
        doors = current.get(CONF_DOORS) or {}
        errors: dict[str, str] = {}
        placeholders = {"line": "", "detected": ""}
        form = {
            CONF_DOORS: doors_to_text(doors),
            CONF_NOTIFY_DEVICES: list(current.get(CONF_NOTIFY_DEVICES) or []),
            CONF_NOTIFY_PATH: current.get(CONF_NOTIFY_PATH, ""),
            CONF_UNLOCK_CODE: current.get(CONF_UNLOCK_CODE, ""),
            CONF_EVENT_POLL_INTERVAL: current.get(
                CONF_EVENT_POLL_INTERVAL, DEFAULT_EVENT_POLL_INTERVAL
            ),
        }

        if user_input is not None:
            form = {**form, **user_input}
            path = str(form[CONF_NOTIFY_PATH] or "").strip()
            try:
                new_doors = parse_doors(form[CONF_DOORS], doors)
            except DoorsError as err:
                errors[CONF_DOORS] = err.code
                placeholders["line"] = err.line
            else:
                if path and not path.startswith("/"):
                    errors[CONF_NOTIFY_PATH] = "invalid_path"
            if not errors:
                if user_input.get(CONF_DETECT_DOORS):
                    # Se propone y no se guarda: quien edita borra lo que no quiera.
                    found = await self._async_detect(errors)
                    if found is not None:
                        form[CONF_DOORS], added = add_found(form[CONF_DOORS], found)
                        placeholders["detected"] = (
                            f"Se han añadido {added} puertas del monitor a la lista: "
                            "borra las que no quieras y pulsa Enviar."
                            if added
                            else "El monitor no tiene más puertas que las de la lista."
                        )
                else:
                    return self._save(user_input, new_doors)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_DOORS, default=form[CONF_DOORS]): _DOORS_SELECTOR,
                    vol.Optional(CONF_DETECT_DOORS, default=False): bool,
                    vol.Optional(
                        CONF_NOTIFY_DEVICES, default=form[CONF_NOTIFY_DEVICES]
                    ): selector.DeviceSelector(
                        selector.DeviceSelectorConfig(integration="mobile_app", multiple=True)
                    ),
                    vol.Optional(
                        CONF_NOTIFY_PATH, default=form[CONF_NOTIFY_PATH]
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_EVENT_POLL_INTERVAL, default=form[CONF_EVENT_POLL_INTERVAL]
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_EVENT_POLL_INTERVAL,
                            max=MAX_EVENT_POLL_INTERVAL,
                            step=5,
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement="s",
                        )
                    ),
                    vol.Optional(
                        CONF_UNLOCK_CODE, default=form[CONF_UNLOCK_CODE]
                    ): selector.TextSelector(PASSWORD),
                }
            ),
            errors=errors,
            description_placeholders={
                **placeholders,
                "device_uid": current.get(CONF_DEVICE_UID, "?"),
                "host": current.get(CONF_HOST) or "(se aprende sola)",
                "code_status": (
                    "configurado" if current.get(CONF_UNLOCK_CODE) else "de la cuenta"
                ),
                "device_status": (
                    "configurada" if current.get(CONF_DEVICE_PASSWORD) else "de la cuenta"
                ),
            },
        )

    def _save(
        self, user_input: dict[str, Any], doors: dict[str, dict[str, Any]]
    ) -> ConfigFlowResult:
        options = dict(self.config_entry.options)
        # Limpia opciones del sidecar retirado en entradas antiguas.
        for stale in (
            "sidecar_enabled",
            "sidecar_host",
            "sidecar_rtsp_port",
            "sidecar_mqtt_prefix",
            CONF_VERIFY_TLS,
            CONF_DEVICE_PASSWORD,
        ):
            options.pop(stale, None)
        options[CONF_DOORS] = doors
        options[CONF_NOTIFY_DEVICES] = list(user_input.get(CONF_NOTIFY_DEVICES) or [])
        options[CONF_NOTIFY_PATH] = str(user_input.get(CONF_NOTIFY_PATH) or "").strip()
        if user_input.get(CONF_UNLOCK_CODE):
            options[CONF_UNLOCK_CODE] = user_input[CONF_UNLOCK_CODE]
        options[CONF_EVENT_POLL_INTERVAL] = int(
            user_input.get(CONF_EVENT_POLL_INTERVAL, DEFAULT_EVENT_POLL_INTERVAL)
        )
        return self.async_create_entry(data=options)

    async def _async_detect(self, errors: dict[str, str]) -> list[DoorLock] | None:
        """Lee las puertas del panel; si no puede, lo dice en `errors`."""
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is None or runtime.local is None:
            errors[CONF_DETECT_DOORS] = "detect_needs_local"
            return None
        found = await runtime.coordinator.async_read_doors()
        if found is None:
            errors[CONF_DETECT_DOORS] = "detect_failed"
        return found
