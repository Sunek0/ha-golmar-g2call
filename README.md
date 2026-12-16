# Golmar G2Call+ para Home Assistant

Integración personalizada de Home Assistant para el **porterillo Golmar ART4HW/G2+** (familia Art 4W, app oficial **G2Call+** sobre el stack Qualvision). Permite abrir las cerraduras de tu instalación (portal, puerta principal, garaje…, las que indiques), ver y oír en directo cada puerta, hablar por el altavoz de la puerta y recibir los avisos de timbre y llamada.

> ⚠️ **Proyecto no oficial**: no está afiliado ni respaldado por Golmar ni por Qualvision. Úsalo bajo tu responsabilidad. Las aperturas accionan la cerradura **real**: asegúrate de que es seguro antes de probar.

## Funcionalidades

| Función | Estado |
|---|---|
| Abrir por **cloud** | ✅ |
| Abrir por **CGI local** como respaldo (sin Internet, monitor despierto) | ✅ |
| Estado online, modelo y firmware | ✅ |
| Timbre y llamadas (polling, sin FCM) | ✅ |
| Snapshot del evento | ✅ opcional (si la nube lo incluye) |
| Vídeo en directo de cada puerta | ✅ bajo demanda, 90 s por visionado |
| Escuchar la puerta | ✅ 0.8.0, con WebRTC (go2rtc); calidad y retraso sin medir |
| Hablar por el altavoz de la puerta | ✅ 0.8.0, Home Assistant 2026.12 con audio bidireccional; se oye en las dos direcciones, sin medir calidad ni retraso |
| Aviso de timbre en el móvil (app Companion) | 🟡 0.10.0, con botones para ver y abrir; sin probar en un móvil real |
| Tarjeta de cuenta para el panel (vídeo a demanda, sonido, hablar, abrir) | 🟡 0.11.0, aspecto revisado en Home Assistant; vídeo en vivo y apertura real sin prueba automática |

## Requisitos

- Home Assistant **2026.3.0** o superior.
- Cuenta de la app **G2Call+** (email o teléfono). Es lo único que hay que escribir: el monitor, su contraseña y el código de apertura se leen de la cuenta.
- Para el vídeo en directo: Home Assistant y el monitor en la **misma red local**, y los assets del apartado siguiente. Un Home Assistant en Docker necesita `network_mode: host`.
- Para abrir las puertas hace falta que la cuenta tenga ya un **código de apertura** fijado en la app (**Seguridad → Cambiar contraseña**); la integración lo lee de la cuenta.

## Instalación

### Assets del canal UST (necesarios para el vídeo)

El vídeo en directo y el despertar del CGI necesitan tres tablas cripto y tres
certificados que **no se distribuyen en este repositorio** (son material
propietario del APK). Genéralos desde **tu propia copia** de la app:

```bash
python scripts/extract_ust_assets.py \
    --apk G2Call+.apk \
    --split split_config.arm64_v8a.apk
```

Escribe `ust_tables.bin`, `ust_ca.pem`, `ust_client.pem` y `ust_client.key` en
`custom_components/golmar_g2call/` (ya están en `.gitignore`). Sin ellos no hay
vídeo en directo ni despertar del panel; lo demás funciona igual.

### Instalador de integración

El repositorio incluye `scripts/install_ha.sh`, que copia la integración, hace
un backup con timestamp y permite volver atrás:

```bash
HA_HOST=192.168.111.192 ./scripts/install_ha.sh --restart
```

No descarga ni redistribuye la app oficial G2Call+. Detalles y modo con
`/config` montado en [`scripts/README.md`](scripts/README.md).

### HACS (integración)

1. HACS → **Integraciones** → menú de tres puntos → **Repositorios personalizados**.
2. Añade `https://github.com/Sunek0/ha-golmar-g2call` con categoría **Integration**.
3. Busca **Golmar G2Call+** e instálalo.
4. Reinicia Home Assistant.

### Manual

Copia la carpeta `custom_components/golmar_g2call/` de este repositorio en `<config>/custom_components/` y reinicia Home Assistant.

## Configuración

1. **Ajustes → Dispositivos y servicios → Añadir integración → Golmar G2Call+**.
2. Escribe la **cuenta** (email o teléfono) y su **contraseña** de G2Call+. De la contraseña se guarda **solo su SHA-256**, nunca en claro.
3. Si la cuenta tiene un solo monitor se añade directamente; si tiene varios, eliges uno de la lista (los que ya tienen su entrada no aparecen).
4. En el paso **Dispositivos** marca las placas del monitor que quieres añadir (Portal, Puerta principal…). Cada casilla es una cerradura de una placa y da un botón de apertura; la placa da además su cámara.

   La cuenta no dice qué placas tiene tu instalación (ni su número de canal): solo lo dice el propio monitor. Por eso hay dos caminos:

   - **Con la contraseña del equipo** (las 8 mayúsculas de la etiqueta; campo opcional de ese mismo paso): escríbela y pulsa **Enviar**. La integración despierta el monitor por la nube, le pide sus placas y vuelve a mostrar el paso con **las que ha dado, con sus nombres reales**, con la cerradura 1 de cada una marcada. Esa contraseña queda guardada y activa el acceso local. Si no contesta (solo lo hace a ratos) o la contraseña no es correcta, lo dice y puedes reintentarlo.
   - **Sin ella**: se ofrecen las placas de fábrica (`Placa 1-4` = canales 1-4 y `Placa general 1-4` = canales 9-12, cada una con las cerraduras 1 y 2), con nombres genéricos, y la primera marcada. En el monitor del autor, por ejemplo, el Portal es el canal 1 y la Puerta principal el 9; en el tuyo pueden ser otros.

   Se puede cambiar cuando quieras en **Opciones**, donde la lista se edita como texto (una línea por puerta, `canal/cerradura nombre`, con `#` al principio para crearla desactivada) y se pueden poner los nombres que quieras.

Nada más: el UID del monitor, su contraseña de acceso y el código de apertura salen de la lista de dispositivos de la cuenta, y la IP se aprende al despertar el monitor. La etiqueta del monitor ya no hace falta.

**Acceso local opcional (Reconfigurar).** Con la contraseña del equipo (8 mayúsculas de la etiqueta) la integración consulta además el CGI del propio monitor: da el firmware, el sensor de conexión según el monitor y una apertura local de respaldo si falla la nube. Sin ella, el sensor de conexión indica si el monitor contesta al despertarlo por la nube, el modelo sale de la cuenta y el firmware queda desconocido. También puedes fijar a mano un código de apertura o una IP; lo que escribas manda sobre lo que da la cuenta.

### Reconfigurar y opciones

- **Reconfigurar**: activa o cambia el acceso local (contraseña del equipo, IP, puerto, esquema), el código de apertura y las credenciales, sin borrar la entrada (las entidades se conservan).
- **Configurar (Opciones)**: edita la lista de **puertas**, elige los **móviles** que reciben el aviso del timbre, actualiza el código de apertura y ajusta el **intervalo de eventos** (2-120 s, 5 s por defecto). La contraseña del equipo y la conexión (acceso local) se cambian en **Reconfigurar**.
- **Detectar puertas del monitor** (Opciones, con el acceso local activado): el monitor da la lista de sus canales con cerradura (`get.device.attachInfo`). La integración lo despierta por la nube si hace falta y **añade a la lista** las que falten (con los nombres que les puso la instalación; las segundas cerraduras como «… (cerradura 2)»). No guarda nada hasta que pulsas **Enviar**: borra antes las líneas que no quieras (una segunda cerradura que no esté cableada, por ejemplo). Si el monitor no contesta, avisa y puedes reintentarlo.
- Quitar una puerta de la lista deja su entidad como «ya no está disponible»: bórrala desde Ajustes → Entidades.
- **Reautenticación**: se lanza sola si el monitor rechaza la contraseña del equipo (401) o si la cadena de tokens cloud muere.

## Cómo funciona

```
┌──────────────────────────── Home Assistant ────────────────────────────┐
│  entrada de configuración ──► coordinador (identidad local cada 15 min) │
│      │                                                                  │
│      ├── vía PRIMARIA: cloud Qualvision                                 │
│      │     OAuth (r1-2.qvcloud.net) → token 1 h / refresh 24 h          │
│      │     POST tdkopenapir1.qvcloud.net/openapi-tdk/devctr/            │
│      │          synccontrol/singledev  (deviceId = UID de la etiqueta)  │
│      │                                                                  │
│      ├── vía SECUNDARIA: CGI local del monitor                          │
│      │     POST https://<monitor>/tdkcgi  (TLS autofirmado)             │
│      │     set.device.opendoor  (door, lock, SHA256(código))            │
│      │                                                                  │
│      └── eventos: sesión JUS + servidor de alarmas (polling 5 s)       │
└─────────────────────────────────────────────────────────────────────────┘
```

- Cada pulsación intenta primero el **cloud**. Solo si el cloud **no puede conectarse** se prueba **una vez** la vía local; si el cloud respondió con error o timeout, **no** se reintenta en local (evita abrir dos veces).
- Límite de **una apertura cada 3 segundos** por entrada (evita dobles pulsaciones).
- **Tokens**: el access token dura 1 hora y el refresh 24 horas. La integración renueva **de forma proactiva** con 5 minutos de margen (nunca espera a un 401). Si la cadena muere (24 h sin conexión o revocación), Home Assistant pedirá la contraseña de la cuenta mediante reautenticación.

### Despertar del CGI por UST

El monitor cierra sus puertos locales (80/443/34567) cuando está en reposo y solo
los abre cuando algo lo despierta. La integración lo despierta ella misma por el
canal de control del fabricante:

1. `POST https://golmar.qvcloud.net/mst/query` con
   `<server-type>p2papp,sec-p2papp</server-type>` → URL y parámetros del broker.
2. Descifrado de las credenciales del broker (AES-256-CBC con tablas del `.so`).
3. Conexión MQTT/TLS a `mqttsr1.qvcloud.net` con los certificados del APK.
4. Publicación de un `p2pconnect` en `app/ust/json`.

El panel responde con `dest-port` (`[34567,443]`) y `result.code 0`, y abre el CGI
en unos segundos. Justo después se reintenta la lectura local de identidad.

Requisitos: los assets del apartado anterior y `paho-mqtt` en el entorno de Home
Assistant. Si algo falla, se registra en `debug` y la integración sigue
funcionando por la nube.

### Vídeo en directo

Cada puerta tiene su cámara. La sesión con el monitor se abre al ver la cámara y
se cierra sola: el vídeo va directo del monitor a Home Assistant por la red
local, y la nube solo entrega las claves y avisa al monitor.

- **Dura 90 s**, como en la app oficial. Para seguir viendo, cierra la cámara y vuelve a abrirla.
- **Tarda unos 7 s en salir.** Si el monitor acaba de usarse, hasta unos 40 s: no atiende a nadie hasta que vuelve a dormirse.
- **Hay una cámara por canal** de la lista de puertas (los dos relés de una misma placa comparten cámara), aunque el botón de una puerta esté desactivado.
- **Una puerta a la vez.** Si abres la otra, la primera se corta y la nueva sale en unos 5 s.
- **Al cerrar la ventana**, el monitor sigue en uso unos 35 s.
- **Las miniaturas no despiertan el monitor.** Muestran la última imagen vista de esa puerta; tras reiniciar Home Assistant no hay ninguna hasta que la abras.

> Una tarjeta que reproduzca el vídeo siempre que la vista esté abierta
> encenderá el monitor cada vez que entres. La [tarjeta de cuenta](#tarjeta-de-cuenta)
> de esta integración no lo hace: espera a que pulses «Ver».

### Eventos (timbre y llamadas)

La integración mantiene una **sesión** contra el servicio de cuentas y consulta el **servidor de alarmas** cada 5 s (configurable entre 2 y 120 s). Cada evento nuevo se deduplica por `alarmid` y alimenta las entidades de evento, timbre y último evento; si el evento trae imagen en la nube, también la cámara de último snapshot.

- **Medido en vivo** (Portal y Puerta principal, 2026-11-04): con sondeo de ~1,5 s el evento aparece en 1-2 s; con el valor por defecto de 5 s la latencia queda por debajo de 6 s.
- **La placa se distingue** en el atributo `panel` del evento y del timbre (`Portal` / `Puerta principal`). El campo `channel` es el canal del monitor y vale siempre lo mismo, así que **no** sirve para diferenciarlas.
- El servidor marca cada pulsación como evento `19`, que se traduce a `ring`.
- El primer ciclo tras configurar solo marca el histórico como visto (no dispara automatizaciones).
- **Sin FCM ni MQTT**: no hay otra vía. Comprobado que el canal QUII/TCP del monitor no transporta el timbre (no existe tipo de comando para ello) y que UST/MQTT tampoco lo publica.
- La sesión se renueva en silencio usando el hash de la contraseña ya guardado; la cookie del servidor de alarmas se reutiliza y solo se rehace cuando el servidor responde `1019` (cada ~4 min), evitando duplicar peticiones.

### Aviso de timbre en el móvil

Cuando suena el timbre, la integración manda un aviso a los móviles que elijas, sin automatizaciones: **Configurar → Móviles a avisar cuando suena el timbre**. No es una llamada de teléfono, sino una notificación de alta prioridad de la app Companion de Home Assistant: suena como una alarma, enseña la cámara de la placa que ha sonado y trae botones para **Ver** y **Abrir**.

- **Móviles**: se eligen entre los dispositivos de la app Companion de Home Assistant. Vacío = sin avisos. Si un móvil sale de la app, se salta y los demás siguen recibiéndolo.
- **Panel al tocar el aviso**: la ruta de tu panel con la [tarjeta de cuenta](#tarjeta-de-cuenta), por ejemplo `/lovelace/porterillo`. Vacío = solo abre la app y no hay botón «Ver».
- **La placa se reconoce por su nombre**: el servidor solo dice «Portal» o «Puerta principal», así que la cámara y los botones de abrir son los de la puerta de la lista que se llama así (hasta dos cerraduras). Si ningún nombre coincide, el aviso sale sin cámara ni botones de abrir: no se ofrece abrir una puerta que no se ha identificado.
- **Abrir desde el aviso** pulsa el botón de la puerta y retira el aviso de todos los móviles. Solo abre los botones de puerta de esta integración. En iPhone pide desbloquear el móvil antes.
- **Android**: usa el canal `alarm_stream` (volumen de alarma). En algunos modelos suena poco o nada y hay que ajustar el canal en los ajustes del móvil; para saltarse «No molestar» también. La imagen es la del propio timbre si la nube la trae y, si no, la última de la cámara de la puerta (que puede faltar: el aviso no abre el vídeo).
- **iPhone**: aviso «urgente» (time-sensitive). El aviso lleva la cámara en directo, así que al mantenerlo pulsado abre el vídeo y, con él, la sesión del monitor.
- **Llega con el retraso del timbre** (unos segundos), porque el timbre se detecta consultando la nube. Solo avisa de los timbres (`ring`), no de las llamadas contestadas ni de las aperturas.
- **No probado en un móvil real**: el contenido del aviso, los destinatarios y los botones sí están probados con Home Assistant.

### Tarjeta de cuenta

La integración trae una tarjeta para el panel, `custom:golmar-account-card`, que se carga sola (no hay que añadir ningún recurso). **Una tarjeta = todas las puertas de la cuenta**: arriba el vídeo de la puerta elegida y, debajo, una fila por puerta con su botón «Ver» y los botones que la abren.

```yaml
type: custom:golmar-account-card
# Todo es opcional:
name: Portero                              # el título pequeño de arriba (por defecto, «Golmar G2Call+»)
doors:                                     # qué puertas y en qué orden (por defecto, todas, por canal)
  - camera.golmar_g2call_portal
  - camera.golmar_g2call_garaje
confirm: true                              # abrir pide una segunda pulsación (4 s)
max_seconds: 90                            # el monitor corta el vídeo a los 90 s
```

También sale en el selector de tarjetas («Golmar · Cuenta») con su editor.

- **Las puertas se descubren solas**: son las cámaras de la integración que traen sus botones de apertura (no cuenta la de «última captura»). Una puerta nueva aparece sin tocar la tarjeta.
- **Un solo vídeo a la vez**, porque el monitor no admite más: «Ver» en otra fila suelta el vídeo anterior. Tocar el nombre de una fila cambia la puerta de arriba: si no hay vídeo, enseña su última imagen sin pedir vídeo; si lo hay, lo pasa a esa puerta.
- **Sin vídeo hasta pulsar «Ver»**: antes enseña la última imagen que ya tuviera la cámara, que no abre el monitor. Parar, pasar `max_seconds` (con una barra que se vacía), quitar la tarjeta u ocultar la pestaña suelta el vídeo.
- **Sonido**: el vídeo empieza silenciado; un botón activa el sonido (WebRTC; por HLS no hay).
- **Hablar**: aparece si la cámara admite audio bidireccional (Home Assistant 2026.12 o posterior) y necesita abrir Home Assistant por HTTPS. Sin HTTPS, el botón «Abrir en grande» abre la ventana de detalle de Home Assistant, que según su código puede usar el micrófono de la app Companion (no comprobado).
- El reproductor es el de Home Assistant (`ha-camera-stream`), el mismo de su ventana de detalle. Si no se pudiera cargar, abre esa ventana.
- **Abrir**: un botón por cerradura; si la puerta tiene varias, «Abrir 1», «Abrir 2». Con `confirm`, la primera pulsación pasa a «¿Seguro?» y la segunda abre.
- **Aspecto**: el vídeo va siempre sobre fondo oscuro; las filas siguen el tema de Home Assistant (claro u oscuro). Se adapta al ancho de la columna, no al de la pantalla.
- **Pruebas**: la tarjeta se ha ejecutado en un DOM simulado con un reproductor y un `hass` falsos. El aspecto se ha revisado en Home Assistant; el reproductor en vivo y la apertura de una puerta real no tienen prueba automática.

## Entidades

| Entidad | Descripción |
|---|---|
| `button.golmar_g2call_<puerta>` | Un botón por cada línea de la lista de puertas: abre esa cerradura (canal y cerradura de la línea). Las líneas con `#` se crean deshabilitadas. |
| `event.golmar_g2call_timbre` | Eventos de timbre/llamada (`ring`, `call`, `unlock`) con `panel`, canal y dispositivo. |
| `binary_sensor.golmar_g2call_timbre_activo` | Activo 30 s tras un timbre o llamada; atributos `panel` y `last_ring`. |
| `sensor.golmar_g2call_ultimo_evento` | Timestamp del último evento + tipo, canal, dispositivo y si hay snapshot. |
| `camera.golmar_g2call_<puerta>` | Vídeo en directo del canal de cada puerta (una por canal, con el nombre de su primera cerradura). |
| `camera.golmar_g2call_ultima_captura` | Último snapshot recibido (solo memoria; no disponible sin imagen). |
| `binary_sensor.golmar_g2call_conectividad` | El monitor responde a la identificación local. |
| `sensor.golmar_g2call_modelo` / `sensor.golmar_g2call_firmware` | Diagnóstico del equipo. |

Los nombres exactos dependen del idioma y del área del dispositivo. Los identificadores únicos derivan del UID del equipo y de la puerta, así que sobreviven a cambios de IP y reconfiguraciones.

## Limitaciones conocidas

- **El CGI local es transitorio**: solo se abre unos segundos al entrar en "Información" en la app. Si la vía cloud falla y el monitor duerme, el botón pedirá abrir G2Call+ → Información y reintentar. La vía cloud no tiene esta limitación.
- **La IP del monitor cambia** (MAC aleatoria en cada reinicio o reconexión wifi), así que no se le puede reservar una IP. Desde la 0.8.1, cuando el CGI no contesta, el despertar por la nube dice dónde está el panel; si el CGI contesta allí, se guarda la IP nueva en la configuración, sin recargar la integración (esto último aún no se ha visto con un cambio real de IP). Hasta entonces (hasta 15 min), el modelo, el firmware, el sensor de conexión y la apertura de respaldo dependen de la IP vieja; el vídeo, el sonido y la voz no.
- **Solo se han probado en vivo los canales 1 y 9** (las dos placas del monitor del autor), con la cerradura 1 de cada uno. Cualquier otro par `canal/cerradura` usa el mismo protocolo, pero no se ha comprobado con un monitor que lo tenga.
- **TLS**: el monitor y los servidores cloud de Qualvision usan certificados **autofirmados**. La integración no verifica TLS por defecto; actívalo solo si los sustituyes.
- **Firmware validado**: `V200.R005.A011.00.G0053.B010` (2022-04-12). Otros firmwares podrían cambiar el protocolo.
- **Eventos**: se obtienen por polling (5 s por defecto, mínimo 2 s); el snapshot solo aparece si el evento lo incluye en la nube.
- **Vídeo en directo**: 352×288 a unos 20 fps y solo por la red local (Home Assistant sí puede mostrarlo fuera de casa). El monitor envía parte de la imagen sin cifrar por la red local, igual que con la app.
- **Sonido**: solo por WebRTC (go2rtc, incluido en Home Assistant). Por HLS se ve sin sonido. Se ha oído el sonido del panel real, pero no se ha medido su calidad ni su retraso.
- **Hablar**: necesita Home Assistant 2026.12 o posterior con la función experimental de audio bidireccional, WebRTC y abrir Home Assistant por HTTPS (el navegador no da el micrófono a una página HTTP). Hablar no abre el panel: hay que estar viendo la puerta. El altavoz puede tardar unos segundos en sonar.

### Opciones

En **Ajustes → Dispositivos y servicios → Golmar G2Call+ → Configurar**:

| Opción | Por defecto | Descripción |
|---|---:|---|
| Puertas | Las marcadas al dar de alta | Una por línea: `canal/cerradura nombre`. Una línea con `#` se crea desactivada; borrar la línea quita la puerta. |
| Detectar puertas del monitor | No | Pide al monitor sus puertas y las añade a la lista, sin guardar. Necesita el acceso local. |
| Móviles a avisar | Ninguno | Dispositivos de la app Companion que reciben el aviso del timbre (ver arriba). |
| Panel que se abre al tocar el aviso | Vacío | Ruta de tu panel, por ejemplo `/lovelace/porterillo`; tiene que empezar por `/`. |
| Intervalo de eventos | `5 s` | Polling del histórico de eventos (mínimo 2 s). |
| Código de apertura | Vacío | Vacío = se usa el de la cuenta (el cloud lo recibe ya hasheado). Si lo escribes, manda sobre el de la cuenta. |

## Solución de problemas

| Síntoma | Qué hacer |
|---|---|
| La integración no aparece al añadir | Reinicia Home Assistant tras instalar/copiar el componente y revisa los logs. |
| `No se pudo conectar` al dar de alta | No se alcanza la nube de Qualvision: revisa la conexión a Internet y reintenta. |
| `La cuenta no tiene ningún monitor` | Entra en la app con esa cuenta y comprueba que el monitor está añadido o compartido con ella. |
| `Credenciales de la cuenta incorrectas` | Revisa email/contraseña de G2Call+. No se reintenta automáticamente para evitar bloqueos. |
| `Contraseña del equipo incorrecta` | Solo con acceso local configurado: revisa las 8 mayúsculas de la etiqueta. |
| No sé qué canal es mi puerta | Con el acceso local activado, **Opciones → Detectar puertas del monitor** las lee del propio monitor. Sin él, solo queda probar (`1/1`, `2/1`, `9/1`…): cada botón abre una cerradura de verdad, así que haz las pruebas con cuidado. |
| El botón falla y pide reautenticación | Cambiaste la contraseña del equipo en el hardware o caducó la cadena de tokens: completa el flujo de reautenticación. |
| Cambió la IP del monitor | Se corrige sola en el siguiente ciclo (hasta 15 min). Con el acceso local configurado, además se comprueba que el CGI contesta ahí. |
| El vídeo no se abre | Espera un minuto y reintenta: el monitor no atiende justo después de otro uso, incluida la app. Si persiste, busca `Vídeo en vivo` en el registro y comprueba que los assets del canal UST están instalados. |
| El vídeo se corta | A los 90 s es lo previsto. Antes, mira `live_video` en el diagnóstico: guarda el motivo del último cierre. |
| No llegan eventos | Revisa que la cuenta siga siendo válida y el intervalo de eventos en Opciones; el primer ciclo solo marca el histórico. |

## Diagnóstico y privacidad

**Ajustes → Dispositivos y servicios → Golmar G2Call+ → Descargar diagnóstico**: incluye la configuración efectiva (host, puertas, opciones), el UID del dispositivo, booleanos de credenciales configuradas, la caducidad de los tokens y el estado de la sesión de eventos; las contraseñas, el código de apertura, el hash de la cuenta y los tokens se redactan. La integración habla con tu monitor, con los servidores que ya usa la app oficial y, al abrir el vídeo, con `stun.home-assistant.io` para conocer la IP pública que el monitor espera recibir.

## Desinstalación

1. **Ajustes → Dispositivos y servicios → Golmar G2Call+ → Eliminar**.
2. Borra `custom_components/golmar_g2call/` y reinicia Home Assistant.

## Aviso sobre el material de terceros

Los ficheros que genera `scripts/extract_ust_assets.py` (tablas cripto y
certificados) proceden del APK oficial de G2Call+ y son propiedad de sus
titulares. No se incluyen en el repositorio: cada usuario los extrae de su propia
copia para uso personal. Este proyecto no redistribuye el APK ni sus binarios.

## Licencia

MIT — ver [LICENSE](LICENSE).
