# Instalador

`install_ha.sh` copia la integración `golmar_g2call` en Home Assistant, hace una
copia de seguridad con timestamp y permite volver atrás. No descarga ni
redistribuye la app oficial G2Call+.

## HAOS por SSH (recomendado en este proyecto)

```bash
HA_HOST=192.168.111.192 ./scripts/install_ha.sh --restart
```

- Usa `root` y la primera clave disponible entre `~/.ssh/id_ed25519` y
  `~/.ssh/golmar_ha_deploy`; puedes forzar otra con `HA_SSH_KEY`.
- Copia `custom_components/golmar_g2call` a `/config/custom_components/`.
- Reinicia Core con `--restart` (o recarga la integración a mano).
- El backup queda en `/config/.golmar_backups/<timestamp>/` y un enlace
  `latest`.

## Config montada localmente

```bash
HA_CONFIG_DIR=/mnt/ha-config ./scripts/install_ha.sh
```

## Rollback

```bash
HA_HOST=192.168.111.192 ./scripts/install_ha.sh --rollback --restart
```

Mueve la versión actual a `.failed` dentro del backup nuevo y restaura la copia
`latest`. No borra datos de Home Assistant.

## Opciones

Las opciones de la integración (puertas, móviles que reciben el aviso del timbre,
panel que se abre al tocar el aviso, intervalo de eventos y código de apertura)
están en el README principal, apartado **Opciones**.

El vídeo en directo no tiene opciones: la integración crea una cámara por puerta.
Necesita los assets que genera `extract_ust_assets.py`; el instalador los copia
si ya están en `custom_components/golmar_g2call/`.
