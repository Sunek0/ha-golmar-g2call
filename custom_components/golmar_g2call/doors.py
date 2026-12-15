"""Las puertas de la entrada: una lista de pares canal/cerradura que se edita como texto.

Cada línea es `canal/cerradura nombre`; el nombre es opcional. Una línea que empieza
por `#` se crea desactivada (es lo que antes hacía el Portal por defecto).

El canal es el número de la placa en el monitor (`id` en `get.device.attachInfo`) y la
cerradura, el de su relé; son los mismos que usa la app al abrir. Cada instalación tiene
los suyos, y el monitor solo los dice por su CGI local: la cuenta no los trae.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .api import DoorLock

MAX_NUMBER = 255
MAX_NAME = 60

# Entradas anteriores a la lista libre: sus claves siguen dando el nombre si no hay otro.
LEGACY_NAMES = {"principal": "Puerta principal", "portal": "Portal"}
# Las placas de fábrica del monitor (perfil de get.device.attachInfo): `Door1-4` son los
# canales 1-4 y `General Panel1-4` los 9-12, cada una con las cerraduras 1 y 2.
FACTORY_CHANNELS = (1, 2, 3, 4, 9, 10, 11, 12)

_LINE = re.compile(r"^\s*(#)?\s*(\d+)\s*/\s*(\d+)\s*(.*?)\s*$")


class DoorsError(ValueError):
    """La lista de puertas no es válida; `code` es la clave de error del formulario."""

    def __init__(self, code: str, line: str = "") -> None:
        super().__init__(f"{code}: {line}")
        self.code = code
        self.line = line


def door_name(item: DoorLock) -> str:
    """Nombre con el que se añade una puerta: el de su placa y, si no es la 1, su cerradura."""
    base = (item.name or f"Puerta {item.door}").strip()
    return (base if item.lock == 1 else f"{base} (cerradura {item.lock})")[:MAX_NAME]


def door_label(item: DoorLock) -> str:
    """Cómo se ofrece una puerta para elegirla."""
    base = (item.name or f"Puerta {item.door}").strip()
    return f"{base} · cerradura {item.lock} (canal {item.door})"


def factory_doors() -> list[DoorLock]:
    """Las puertas que tendría un monitor de fábrica: no dicen cuáles se usan de verdad."""
    return [
        DoorLock(
            door=channel,
            lock=lock,
            name=f"Placa {channel}" if channel < 9 else f"Placa general {channel - 8}",
        )
        for channel in FACTORY_CHANNELS
        for lock in (1, 2)
    ]


def doors_from_choice(
    chosen: Iterable[str], candidates: Mapping[str, DoorLock]
) -> dict[str, dict[str, Any]]:
    """Las puertas marcadas en el formulario (`canal/cerradura`), con su nombre."""
    doors: dict[str, dict[str, Any]] = {}
    for value in chosen:
        item = candidates[value]
        doors[f"door_{item.door}_{item.lock}"] = {
            "door": item.door,
            "lock": item.lock,
            "enabled": True,
            "name": door_name(item),
        }
    return doors


def default_name(door: int, lock: int) -> str:
    """Nombre de una puerta a la que nadie ha puesto otro."""
    return f"Puerta {door}/{lock}"


def doors_to_text(doors: Mapping[str, Mapping[str, Any]]) -> str:
    """La lista como se muestra en el formulario."""
    lines = []
    for key, cfg in doors.items():
        name = str(cfg.get("name") or LEGACY_NAMES.get(key) or "").strip()
        line = f"{int(cfg['door'])}/{int(cfg['lock'])}" + (f" {name}" if name else "")
        lines.append(line if cfg.get("enabled", True) else f"# {line}")
    return "\n".join(lines)


def parse_doors(
    text: str, current: Mapping[str, Mapping[str, Any]] | None = None
) -> dict[str, dict[str, Any]]:
    """Lee la lista; una puerta que ya estaba conserva su clave (y con ella su historial)."""
    keys = {
        (int(cfg["door"]), int(cfg["lock"])): key for key, cfg in (current or {}).items()
    }
    doors: dict[str, dict[str, Any]] = {}
    seen: set[tuple[int, int]] = set()
    for raw in text.splitlines():
        if not raw.strip():
            continue
        match = _LINE.match(raw)
        if match is None:
            raise DoorsError("invalid_doors", raw.strip())
        off, door_text, lock_text, name = match.groups()
        door, lock = int(door_text), int(lock_text)
        if not (1 <= door <= MAX_NUMBER and 1 <= lock <= MAX_NUMBER) or len(name) > MAX_NAME:
            raise DoorsError("invalid_doors", raw.strip())
        if (door, lock) in seen:
            raise DoorsError("duplicate_door", raw.strip())
        seen.add((door, lock))
        key = keys.get((door, lock), f"door_{door}_{lock}")
        name = name or LEGACY_NAMES.get(key, "")
        cfg: dict[str, Any] = {"door": door, "lock": lock, "enabled": off is None}
        if name:
            cfg["name"] = name
        doors[key] = cfg
    return doors


def add_found(text: str, found: Iterable[DoorLock]) -> tuple[str, int]:
    """Añade al final las puertas halladas que aún no están; devuelve el texto y cuántas."""
    known = {
        (int(m.group(2)), int(m.group(3)))
        for line in text.splitlines()
        if (m := _LINE.match(line))
    }
    lines = [text.rstrip()] if text.strip() else []
    added = 0
    for item in sorted(found, key=lambda d: (d.door, d.lock)):
        if (item.door, item.lock) in known:
            continue
        known.add((item.door, item.lock))
        lines.append(f"{item.door}/{item.lock} {door_name(item)}")
        added += 1
    return "\n".join(lines), added


def door_title(key: str, door: Mapping[str, Any]) -> str:
    """El nombre con el que se conoce una puerta de la lista (el de su placa)."""
    return door.get("name") or LEGACY_NAMES.get(key) or f"Puerta {door['door']}"


def panel_doors(
    panel: str, doors: Mapping[str, Mapping[str, Any]]
) -> tuple[int, str, list[int]] | None:
    """La placa que ha sonado, por su nombre: canal, nombre y sus cerraduras.

    El servidor de alarmas solo dice el nombre de la placa ("Portal"): el canal que
    manda siempre vale lo mismo. Primero se busca el nombre exacto y, si no, el que
    lo contiene o está contenido, pero solo si una sola placa lo cumple: ante la duda
    no se ofrece abrir ninguna.
    """
    wanted = panel.strip().casefold()
    if not wanted:
        return None
    by_channel: dict[int, list[tuple[int, str]]] = {}
    for key, door in doors.items():
        by_channel.setdefault(int(door["door"]), []).append(
            (int(door["lock"]), door_title(key, door))
        )

    def matching(test: Any) -> list[int]:
        return [
            channel
            for channel, locks in by_channel.items()
            if any(test(title.strip().casefold()) for _, title in locks)
        ]

    found = matching(lambda title: title == wanted)
    if not found:
        found = matching(lambda title: wanted in title or title in wanted)
    if len(found) != 1:
        return None
    locks = sorted(by_channel[found[0]])
    return found[0], locks[0][1], [lock for lock, _ in locks]
