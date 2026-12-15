"""Despertar el CGI del panel vía el canal UST (MQTT/TLS de Qualvision).

Secuencia verificada en vivo (2026-11-04):
  1. POST /mst/query con <server-type>p2papp,sec-p2papp</server-type>
  2. descifrar username/password del <param> (AES-256-CBC, tablas del .so)
  3. conectar a mqtts con mTLS y publicar "p2pconnect" en app/ust/json
  4. el panel responde con dest-port [34567,443] y abre el CGI en ~3 s

Se usa desde el coordinador antes de identify() local. Nunca propaga errores:
si algo falla, se registra y se sigue con la vía normal.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import logging
import queue
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

MST_URL = "https://golmar.qvcloud.net/mst/query"
UST_TOPIC = "app/ust/json"
VERSION = "v3.3.6"
BROKER = ("mqttsr1.qvcloud.net", 1884)
ANSWER_TIMEOUT = 5.0  # el panel contesta en unos 0,2 s
AWAKE_TIMEOUT = 35.0  # tras una sesión tarda unos 24 s en volver a dormirse
SETTLE = 1.5  # margen desde que se duerme hasta volver a pedirle algo


# --------------------------------------------------------------- cripto
def _tables() -> tuple[bytes, bytes, bytes]:
    raw = (Path(__file__).parent / "ust_tables.bin").read_bytes()
    return raw[:0x1000], raw[0x1000:0x2000], raw[0x2000:0x3000]


def _derive_key(srcid: str) -> bytes:
    d1, d2, d3 = _tables()
    seed = bytearray(32)
    seed[0] = d2[d1[1]]
    for i in range(1, 32):
        prev = seed[i - 1]
        seed[i] = d2[((prev % 0x10) * prev) & 0xFFF]
    raw = srcid.encode()
    raw = (raw[:31] if len(raw) >= 32 else raw) + b"0" * (32 - min(len(raw), 31))
    for i in range(32):
        seed[i] = (seed[i] + raw[i]) & 0xFF
    sbox = bytearray(256)
    sbox[0] = d3[seed[0]]
    for i in range(1, 256):
        prev = sbox[i - 1]
        sbox[i] = d3[((prev % 0x10) * prev) & 0xFFF]
    # AES-256 key schedule con la S-box custom
    def sub(w):
        return bytes(sbox[b] for b in w)

    rcon = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40]
    words = [bytearray(seed[i * 4:i * 4 + 4]) for i in range(8)]
    for i in range(8, 60):
        t = bytearray(words[i - 1])
        if i % 8 == 0:
            t = bytearray(sub(bytes(t)[1:] + bytes(t)[:1]))
            t[0] ^= rcon[i // 8 - 1]
        elif i % 8 == 4:
            t = bytearray(sub(bytes(t)))
        words.append(bytearray(a ^ b for a, b in zip(words[i - 8], t)))
    return b"".join(bytes(w) for w in words)[8:40]


def _decrypt(key: bytes, blob: str) -> str:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    data = base64.b64decode(blob)
    dec = Cipher(algorithms.AES(key), modes.CBC(b"0" * 16)).decryptor()
    return (dec.update(data) + dec.finalize()).split(b"\x00", 1)[0].decode("utf-8", "replace")


def _parse_param(param: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in param.split("&"):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k] = v
    return out


# ----------------------------------------------------------------- MST
async def fetch_param(session, client_id: str) -> str:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<envelope><header><flag>tdkcloud</flag><command>query-hlrv2</command><seq>1</seq></header>"
        "<content><server-type>p2papp,sec-p2papp</server-type><oem>G0053,A0053</oem><devid></devid>"
        f"<public-ip></public-ip><client-id>{client_id}</client-id>"
        "<regionid>1</regionid><version>4456</version></content></envelope>"
    )
    headers = {"Content-Type": "application/xml;charset=utf-8", "User-Agent": "okhttp/4.9.1"}
    async with session.post(MST_URL, data=body, headers=headers, ssl=False, timeout=10) as resp:
        text = await resp.text()
    import re

    m = re.search(r"<server-type>p2papp</server-type>.*?<param>(.*?)</param>", text, re.S)
    if not m:
        raise RuntimeError("MST sin p2papp/param")
    return m.group(1).replace("&amp;", "&")


# --------------------------------------------------------------- MQTT
def _publish(
    host: str, port: int, cid: str, user: str, pwd: str, devid: str, base: Path = None
) -> str:
    import paho.mqtt.client as mqtt

    base = base or Path(__file__).parent

    got: list[str] = []
    cl = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"app_{cid}_{int(time.time()) % 100000}",
        clean_session=True, protocol=mqtt.MQTTv311,
    )
    cl.tls_set(ca_certs=str(base / "ust_ca.pem"), certfile=str(base / "ust_client.pem"),
               keyfile=str(base / "ust_client.key"), cert_reqs=ssl.CERT_NONE)
    cl.tls_insecure_set(True)
    cl.username_pw_set(user, pwd)
    cl.on_message = lambda c, u, m: got.append(m.payload.decode("utf-8", "replace"))
    cl.connect(host, port, keepalive=30)
    cl.loop_start()
    time.sleep(2.5)
    cl.subscribe(f"{cid}/ust/json")
    body = json.dumps(
        {"header": {"flag": "tdkcloud", "version": VERSION, "command": "p2pconnect",
                    "client": {"id": cid}},
         "content": {"devid": devid, "devSubState": "awakened"}},
        separators=(",", ":"),
    )
    cl.publish(UST_TOPIC, body, qos=0, retain=False)
    time.sleep(6)
    cl.loop_stop()
    cl.disconnect()
    return got[0] if got else ""


def _derive_credentials(client_id: str, param: str) -> tuple[str, str]:
    """Descifra usuario y contraseña del `param` (I/O de disco y CPU).

    Se ejecuta en el executor: lee las tablas del APK y el `param`, así que no
    puede correr en el hilo del bucle de eventos.
    """
    fields = _parse_param(param)
    key = _derive_key(client_id)
    return _decrypt(key, fields["username"]), _decrypt(key, fields["password"])


@dataclass(frozen=True)
class WakeResult:
    """Lo que dejó el despertar: si el panel contestó y dónde dice estar."""

    woke: bool = False
    addresses: tuple[str, ...] = ()  # IPs de la LAN que el panel da como suyas

    def __bool__(self) -> bool:
        return self.woke


def panel_addresses(reply: str, device_uid: str) -> tuple[str, ...]:
    """IPs de la LAN que el panel da en su respuesta (`loc-ip`).

    Solo cuenta la respuesta de ese panel y solo direcciones IPv4 privadas: es
    lo que luego recibirá la contraseña del equipo en una consulta local.
    """
    try:
        content = json.loads(reply)["content"]
        if str(content["devid"]).lower() != device_uid.lower():
            return ()
        raw = content["loc-ip"]
    except (ValueError, KeyError, TypeError):
        return ()
    found: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        try:
            ip = ipaddress.ip_address(item)
        except ValueError:
            continue
        if (
            ip.version == 4
            and ip.is_private
            and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)
            and str(ip) not in found
        ):
            found.append(str(ip))
    return tuple(found)


async def async_wake(hass, *, client_id: str, device_uid: str) -> WakeResult:
    """Despierta el CGI del panel y recoge la IP que el panel dice tener."""
    try:
        from aiohttp import ClientSession

        async with ClientSession() as session:
            param = await fetch_param(session, client_id)
        user, pwd = await hass.async_add_executor_job(
            _derive_credentials, client_id, param
        )
        reply = await hass.async_add_executor_job(
            _publish, *BROKER, client_id, user, pwd, device_uid
        )
        _LOGGER.info("Golmar UST: respuesta del panel: %s", reply[:200])
        return WakeResult(
            woke='"code":"0"' in reply, addresses=panel_addresses(reply, device_uid)
        )
    except Exception as err:  # nunca romper el coordinador
        _LOGGER.debug("Golmar UST: wake falló: %s", err)
        return WakeResult()


# ------------------------------------------------- canal de la sesión de vídeo
def ust_message(command: str, client_id: str, content: dict | None, *, full: bool) -> str:
    """`full` añade los datos de la app a la cabecera (register, netinfo...)."""
    client = {"id": client_id}
    if full:
        client |= {"type": "3", "oem": "G0053,A0053", "app": "4053"}
    message: dict[str, Any] = {
        "header": {"flag": "tdkcloud", "version": VERSION, "command": command, "client": client}
    }
    if content is not None:
        message["content"] = content
    return json.dumps(message, separators=(",", ":"))


class UstLink:
    """Conexión MQTT abierta durante toda la sesión de vídeo, como en la app.

    El constructor, `connect` y `close` bloquean: se llaman desde el executor.

    La nube informa del panel con `state-s`: `aonline` es «localizable por el
    canal de despertar», es decir, **dormido**; `aoffline`, despierto.
    """

    def __init__(self, client_id: str, param: str) -> None:
        import paho.mqtt.client as mqtt

        self.client_id = client_id
        self.messages: list[dict[str, Any]] = []  # para diagnóstico; sin credenciales
        self._inbox: queue.Queue[dict[str, Any]] = queue.Queue()
        self._closing = False
        self.asleep: bool | None = None
        self._asleep_since = 0.0
        self.device_type = "normal"
        self._own_topic = f"{UST_TOPIC}/{client_id}"
        user, password = _derive_credentials(client_id, param)
        assets = Path(__file__).parent
        # paho 1.x no tiene CallbackAPIVersion; los callbacks valen para ambas.
        api = getattr(mqtt, "CallbackAPIVersion", None)
        self._mqtt = mqtt.Client(
            **({"callback_api_version": api.VERSION2} if api else {}),
            client_id=f"app_{client_id}_{int(time.time()) % 100000}",
            clean_session=True,
            protocol=mqtt.MQTTv311,
        )
        self._mqtt.tls_set(
            ca_certs=str(assets / "ust_ca.pem"),
            certfile=str(assets / "ust_client.pem"),
            keyfile=str(assets / "ust_client.key"),
            cert_reqs=ssl.CERT_NONE,
        )
        self._mqtt.tls_insecure_set(True)
        self._mqtt.username_pw_set(user, password)
        self._mqtt.will_set(
            self._own_topic, ust_message("unregister", client_id, None, full=True), qos=1
        )
        ready: queue.Queue[bool] = queue.Queue()
        self._mqtt.on_message = self._on_message
        self._mqtt.on_subscribe = lambda *_args: ready.put(True)
        self._mqtt.connect(*BROKER, keepalive=30)
        self._mqtt.loop_start()
        try:
            self._mqtt.subscribe(f"{client_id}/ust/json")
            ready.get(timeout=10)
        except queue.Empty:
            self.close()
            raise TimeoutError("el servidor UST no confirma la suscripción") from None

    def _log(self, direction: str, payload: object) -> None:
        self.messages.append({"t": time.monotonic(), "dir": direction, "payload": payload})

    def _on_message(self, _client: object, _userdata: object, message: Any) -> None:
        try:
            payload = json.loads(message.payload)
        except ValueError:
            return
        self._log("rx", payload)
        self._inbox.put(payload)

    def publish(
        self, command: str, content: dict | None = None, *, full: bool = False, own: bool = False
    ) -> None:
        self._log("tx", {"command": command, "content": content})
        topic = self._own_topic if own else UST_TOPIC
        self._mqtt.publish(topic, ust_message(command, self.client_id, content, full=full))

    def connect(
        self, device_uid: str, make_request: Callable[[], dict[str, Any]], timeout: float
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Pide la sesión P2P; devuelve la petición atendida y su respuesta.

        Dormido contesta siempre. Despierto, en los segundos siguientes a otra
        sesión, puede no hacerlo: se espera a que se duerma y se pide otra vez.
        Cada intento lleva identificadores nuevos, como en la app.
        """
        deadline = time.monotonic() + timeout
        requests: dict[str, dict[str, Any]] = {}
        while self._next(0, device_uid) is not None:
            pass  # estado recibido desde la suscripción
        while not self._closing and time.monotonic() < deadline:
            request = make_request() | {
                "devType": self.device_type,
                "devSubState": "sleep" if self.asleep else "awakened",
            }
            requests[request["session-flag"]] = request
            self.publish("p2pconnect", request)
            was_asleep = self.asleep
            until = min(deadline, time.monotonic() + ANSWER_TIMEOUT)
            while not self._closing and (left := until - time.monotonic()) > 0:
                message = self._next(left, device_uid)
                if message and message.get("header", {}).get("command") == "p2pconnect":
                    answer = message.get("content") or {}
                    flag = answer.get("session-flag") or request["session-flag"]
                    if flag in requests:
                        return requests[flag], answer
                if self.asleep and not was_asleep:
                    break  # se ha dormido: la petición se ha perdido
            if not self.asleep:
                until = min(deadline, time.monotonic() + AWAKE_TIMEOUT)
                while not self._closing and not self.asleep:
                    if (left := until - time.monotonic()) <= 0:
                        break
                    self._next(left, device_uid)
            while not self._closing and self.asleep:
                if (left := self._asleep_since + SETTLE - time.monotonic()) <= 0:
                    break
                self._next(left, device_uid)
        return None

    def _next(self, timeout: float, device_uid: str) -> dict[str, Any] | None:
        """Siguiente mensaje de la nube; de paso, apunta el estado del panel."""
        try:
            message = self._inbox.get(timeout=timeout) if timeout else self._inbox.get_nowait()
        except queue.Empty:
            return None
        command = message.get("header", {}).get("command")
        content = message.get("content") or {}
        state = content.get("state-s")
        asleep = None
        if command == "device-state" and content.get("devid") == device_uid:
            asleep = {"aonline": True, "aoffline": False}.get(state)
        elif command == "sub-device-state" and isinstance(state, dict):
            if device_uid in (state.get("aonline") or ()):
                asleep = True
            elif device_uid in (state.get("aoffline") or ()):
                asleep = False
            types = dict(zip(content.get("devices") or (), content.get("types") or ()))
            self.device_type = types.get(device_uid) or self.device_type
        if asleep is not None:
            if asleep and self.asleep is False:
                self._asleep_since = time.monotonic()
            self.asleep = asleep
        return message

    def abort(self) -> None:
        """Interrumpe un `connect` en curso (se puede llamar desde el bucle)."""
        self._closing = True
        self._inbox.put({})

    def close(self) -> None:
        self.abort()
        self._mqtt.disconnect()
        self._mqtt.loop_stop()
