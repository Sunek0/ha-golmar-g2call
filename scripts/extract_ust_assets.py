#!/usr/bin/env python3
"""Extrae los assets que necesita el despertar por UST desde TU copia del APK.

Genera en custom_components/golmar_g2call/:
  ust_tables.bin  -> 3 tablas de 4096 B de libqv-p2p-v2.so (split arm64-v8a)
  ust_ca.pem      -> assets/ca.pem       (CA del broker)
  ust_client.pem  -> assets/client.pem   (certificado de cliente)
  ust_client.key  -> assets/client.txt   (clave privada)

Los ficheros NO se publican en el repositorio: están en .gitignore y cada
usuario los genera desde su propia copia de la app.

Uso:
  python scripts/extract_ust_assets.py \
      --apk G2Call+.apk \
      --split split_config.arm64_v8a.apk

  # o pasando la librería ya extraída:
  python scripts/extract_ust_assets.py --apk G2Call+.apk --so libqv-p2p-v2.so
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

DEST = Path("custom_components/golmar_g2call")
TABLE_SIZE = 0x1000
# SHA-256 de las tres tablas, verificado en las versiones 2.9 y 3.3
TABLE_SHA256 = (
    "44d524b21bab5137d8f6f14d7206bcb0b3a06b8558906292efb6e6678acf6bea",
    "9cbefb328bd7954ae6ff15efe165bb411eef004bd4e31fe880881fc697d5b2a5",
    "66c652d1d1a41c5e72945c1d16eb9950584b7ea1354b7f85be68e263e8e9d391",
)
# Desplazamientos conocidos de la primera tabla dentro de libqv-p2p-v2.so
KNOWN_OFFSETS = (0x40CCC4, 0x6E3157)


def sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def find_tables(so: bytes) -> tuple[int, bytes]:
    for offset in KNOWN_OFFSETS:
        blob = so[offset:offset + TABLE_SIZE * 3]
        if len(blob) == TABLE_SIZE * 3 and all(
            sha(blob[i * TABLE_SIZE:(i + 1) * TABLE_SIZE]) == TABLE_SHA256[i]
            for i in range(3)
        ):
            return offset, blob
    # búsqueda lineal por si cambia en otra versión
    for offset in range(0, len(so) - TABLE_SIZE * 3, 4):
        if sha(so[offset:offset + TABLE_SIZE]) == TABLE_SHA256[0]:
            blob = so[offset:offset + TABLE_SIZE * 3]
            if all(sha(blob[i * TABLE_SIZE:(i + 1) * TABLE_SIZE]) == TABLE_SHA256[i] for i in range(3)):
                return offset, blob
    raise SystemExit("no se encontraron las tablas en la librería")


def clean_pem(raw: bytes) -> bytes:
    text = raw.decode("utf-8", "replace")
    idx = text.find("-----BEGIN CERTIFICATE-----")
    if idx < 0:
        raise SystemExit("el asset no contiene un bloque PEM")
    return text[idx:].encode()


def read_asset(apk: zipfile.ZipFile, name: str) -> bytes:
    try:
        return apk.read(name)
    except KeyError:
        raise SystemExit(f"falta {name} en el APK")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apk", required=True, help="APK base de G2Call+")
    ap.add_argument("--split", help="split config.arm64_v8a (.apk)")
    ap.add_argument("--so", help="libqv-p2p-v2.so ya extraída")
    args = ap.parse_args(argv)

    DEST.mkdir(parents=True, exist_ok=True)

    if args.so:
        so = Path(args.so).read_bytes()
    elif args.split:
        with zipfile.ZipFile(args.split) as split:
            so = split.read("lib/arm64-v8a/libqv-p2p-v2.so")
    else:
        ap.error("indica --split o --so")

    offset, tables = find_tables(so)
    (DEST / "ust_tables.bin").write_bytes(tables)
    print(f"ust_tables.bin: {len(tables)} B (offset 0x{offset:x})")

    with zipfile.ZipFile(args.apk) as apk:
        (DEST / "ust_ca.pem").write_bytes(clean_pem(read_asset(apk, "assets/ca.pem")))
        (DEST / "ust_client.pem").write_bytes(clean_pem(read_asset(apk, "assets/client.pem")))
        (DEST / "ust_client.key").write_bytes(read_asset(apk, "assets/client.txt"))
    print("ust_ca.pem / ust_client.pem / ust_client.key: listos")
    print("Recuerda: estos ficheros son locales y no deben subirse al repositorio.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
