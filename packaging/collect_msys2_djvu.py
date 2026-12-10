# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Collect native DjVuLibre executables and all non-system MSYS2 DLL dependencies."""

from __future__ import annotations

import argparse
from collections import deque
from pathlib import Path
import shutil
import sys

import pefile

CORE_BINARIES = (
    "libdjvulibre-21.dll",
    "c44.exe",
    "djvm.exe",
    "djvused.exe",
)


def _pe_imports(pe_path: Path) -> list[str]:
    pe = pefile.PE(str(pe_path), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
        )
        deps: list[str] = []
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) or []:
            dll_bytes = getattr(entry, "dll", b"")
            if dll_bytes:
                deps.append(dll_bytes.decode("ascii", errors="ignore"))
        return deps
    finally:
        pe.close()


def collect_djvu_toolchain(msys_bin: Path, out_dir: Path) -> list[str]:
    """Copy CORE_BINARIES and recursively resolve all non-system DLLs present in msys_bin."""
    if not msys_bin.is_dir():
        raise FileNotFoundError(f"MSYS2 bin directory not found: {msys_bin}")

    msys_index: dict[str, Path] = {
        p.name.lower(): p for p in msys_bin.iterdir() if p.is_file()
    }

    missing_core = [name for name in CORE_BINARIES if name.lower() not in msys_index]
    if missing_core:
        raise FileNotFoundError(
            f"Missing DjVuLibre binaries in {msys_bin}: {', '.join(missing_core)}"
        )

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    visited: set[str] = set()
    queue: deque[Path] = deque(msys_index[name.lower()] for name in CORE_BINARIES)
    copied: list[str] = []

    while queue:
        src = queue.popleft()
        key = src.name.lower()
        if key in visited:
            continue
        visited.add(key)

        dst = out_dir / src.name
        shutil.copy2(src, dst)
        copied.append(src.name)

        for dep_name in _pe_imports(src):
            dep_key = dep_name.lower()
            if dep_key in msys_index and dep_key not in visited:
                queue.append(msys_index[dep_key])

    for name in CORE_BINARIES:
        if not (out_dir / name).is_file():
            raise RuntimeError(f"Expected copied file missing: {out_dir / name}")

    return sorted(copied)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect MSYS2 DjVuLibre binaries & DLL deps.")
    parser.add_argument("--msys-bin", required=True, help="Path to MSYS2 bin directory (e.g. C:\\msys64\\mingw32\\bin)")
    parser.add_argument("--out", required=True, help="Target output directory (e.g. app/bin/djvu/x86)")
    args = parser.parse_args(argv)

    copied = collect_djvu_toolchain(Path(args.msys_bin), Path(args.out))
    print(f"Collected {len(copied)} DjVu files into {args.out}:")
    for fname in copied:
        print(f"  - {fname}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
