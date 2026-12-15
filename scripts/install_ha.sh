#!/usr/bin/env bash
# Instala o actualiza la integración Golmar G2Call+ en Home Assistant.
#
# Remoto (HAOS por SSH):
#   HA_HOST=192.168.111.192 ./scripts/install_ha.sh --restart
#
# Config montada en local:
#   HA_CONFIG_DIR=/mnt/ha-config ./scripts/install_ha.sh
#
# Hace una copia de seguridad con timestamp antes de copiar y permite volver
# atrás con --rollback. No descarga ni redistribuye la app oficial G2Call+.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HA_HOST="${HA_HOST:-}"
HA_USER="${HA_USER:-root}"
HA_SSH_KEY="${HA_SSH_KEY:-}"
if [[ -z "$HA_SSH_KEY" ]]; then
    for candidate in "$HOME/.ssh/id_ed25519" "$HOME/.ssh/golmar_ha_deploy"; do
        if [[ -f "$candidate" ]]; then
            HA_SSH_KEY="$candidate"
            break
        fi
    done
fi
HA_CONFIG_DIR="${HA_CONFIG_DIR:-}"
BACKUP_ROOT="${BACKUP_ROOT:-}"
RESTART=0
ROLLBACK=0

usage() {
    cat <<'EOF'
Uso: install_ha.sh [opciones]

Instala la integración Golmar G2Call+ con copia de seguridad con timestamp.
Modo remoto: define HA_HOST. Modo local: define HA_CONFIG_DIR.

Opciones:
  --restart        Reinicia Home Assistant Core después de copiar.
  --rollback       Restaura la última copia (y reinicia en modo remoto).
  -h, --help       Muestra esta ayuda.

Entorno:
  HA_HOST          Host de HAOS accesible por SSH.
  HA_USER          Usuario SSH (por defecto root).
  HA_SSH_KEY       Clave SSH (por defecto ~/.ssh/id_ed25519 o golmar_ha_deploy).
  HA_CONFIG_DIR    /config montado en local.
  BACKUP_ROOT      Directorio de copias (por defecto <config>/.golmar_backups).
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --restart) RESTART=1 ;;
        --rollback) ROLLBACK=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Opción desconocida: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [[ -z "$HA_HOST" && -z "$HA_CONFIG_DIR" ]]; then
    echo "Define HA_HOST (remoto) o HA_CONFIG_DIR (local)." >&2
    exit 2
fi

if [[ -n "$HA_HOST" ]]; then
    REMOTE=1
    CONFIG_ROOT="/config"
    BACKUP_ROOT="${BACKUP_ROOT:-/config/.golmar_backups}"
    SSH=(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
    if [[ -f "$HA_SSH_KEY" ]]; then
        SSH+=(-i "$HA_SSH_KEY")
    fi
    remote() {
        "${SSH[@]}" "$HA_USER@$HA_HOST" "$@"
    }
else
    REMOTE=0
    CONFIG_ROOT="$HA_CONFIG_DIR"
    BACKUP_ROOT="${BACKUP_ROOT:-$CONFIG_ROOT/.golmar_backups}"
    if [[ ! -d "$CONFIG_ROOT" ]]; then
        echo "HA_CONFIG_DIR no existe: $CONFIG_ROOT" >&2
        exit 2
    fi
fi

timestamp="$(date +%Y%m%d-%H%M%S)"

# Ejecuta un script (stdin) en el destino: por SSH o en el propio host.
run_target() {
    if [[ "$REMOTE" -eq 1 ]]; then
        remote bash -s -- "$@"
    else
        bash -s -- "$@"
    fi
}

backup_target() {
    run_target "$CONFIG_ROOT" "$BACKUP_ROOT" "$timestamp" <<'EOS'
set -euo pipefail
cfg="$1"
backups="$2"
ts="$3"
mkdir -p "$backups/$ts"
if [[ -d "$cfg/custom_components/golmar_g2call" ]]; then
    cp -a "$cfg/custom_components/golmar_g2call" "$backups/$ts/"
fi
rm -f "$backups/latest"
ln -s "$ts" "$backups/latest"
echo "Copia: $backups/$ts"
EOS
}

copy_target() {
    local tar_cmd=(tar -C "$ROOT" --exclude='__pycache__' --exclude='*.pyc' -cf - custom_components/golmar_g2call)
    if [[ "$REMOTE" -eq 1 ]]; then
        "${tar_cmd[@]}" \
            | remote "set -e; rm -rf '$CONFIG_ROOT/custom_components/golmar_g2call'; tar -C '$CONFIG_ROOT' -xf -"
    else
        "${tar_cmd[@]}" | tar -C "$CONFIG_ROOT" -xf -
    fi
}

rollback_target() {
    run_target "$CONFIG_ROOT" "$BACKUP_ROOT" "$timestamp" <<'EOS'
set -euo pipefail
cfg="$1"
backups="$2"
ts="$3"
latest="$(readlink -f "$backups/latest" 2>/dev/null || true)"
if [[ -z "$latest" || ! -d "$latest" ]]; then
    echo "No hay copia en $backups" >&2
    exit 1
fi
mkdir -p "$backups/$ts"
if [[ -d "$cfg/custom_components/golmar_g2call" ]]; then
    mv "$cfg/custom_components/golmar_g2call" "$backups/$ts/golmar_g2call.failed"
fi
if [[ -d "$latest/golmar_g2call" ]]; then
    cp -a "$latest/golmar_g2call" "$cfg/custom_components/"
fi
echo "Restaurada la copia $latest"
EOS
}

if [[ "$ROLLBACK" -eq 1 ]]; then
    rollback_target
    if [[ "$REMOTE" -eq 1 && "$RESTART" -eq 1 ]]; then
        remote "ha core restart"
    fi
    exit 0
fi

backup_target
copy_target
if [[ "$REMOTE" -eq 1 && "$RESTART" -eq 1 ]]; then
    remote "ha core restart"
else
    echo "Reinicia Home Assistant Core o recarga la integración Golmar para cargar el código."
fi
