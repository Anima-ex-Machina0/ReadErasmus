# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Collect native DjVuLibre executables and all non-system MSYS2 DLL dependencies."""

from __future__ import annotations

import argparse
from collections import deque
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request

import pefile

CORE_BINARIES = (
    "libdjvulibre-21.dll",
    "c44.exe",
    "djvm.exe",
    "djvused.exe",
)

MINGW32_BASE_URL = "https://repo.msys2.org/mingw/mingw32/"
MINGW32_PACKAGES = (
    "mingw-w64-i686-djvulibre-3.5.30-1-any.pkg.tar.zst",
    "mingw-w64-i686-libgcc-16.2.0-7-any.pkg.tar.zst",
    "mingw-w64-i686-libstdc++-16.2.0-7-any.pkg.tar.zst",
    "mingw-w64-i686-gcc-libs-16.2.0-7-any.pkg.tar.zst",
    "mingw-w64-i686-libwinpthread-git-12.0.0.r747.g1a99f8514-1-any.pkg.tar.zst",
    "mingw-w64-i686-libiconv-1.19.1-1-any.pkg.tar.zst",
    "mingw-w64-i686-libjpeg-turbo-3.2.1-1-any.pkg.tar.zst",
    "mingw-w64-i686-gettext-runtime-1.0-1-any.pkg.tar.zst",
)


def _pe_info(pe_path: Path) -> tuple[int, list[str]]:
    pe = pefile.PE(str(pe_path), fast_load=True)
    try:
        machine = int(pe.FILE_HEADER.Machine)
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
        )
        deps: list[str] = []
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) or []:
            dll_bytes = getattr(entry, "dll", b"")
            if dll_bytes:
                deps.append(dll_bytes.decode("ascii", errors="ignore"))
        return machine, deps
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

    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    visited: set[str] = set()
    queue: deque[Path] = deque(msys_index[name.lower()] for name in CORE_BINARIES)
    copied: list[str] = []
    missing_lib_deps: list[str] = []
    core_machine = 0

    while queue:
        src = queue.popleft()
        key = src.name.lower()
        if key in visited:
            continue
        visited.add(key)

        dst = out_dir / src.name
        shutil.copy2(src, dst)
        copied.append(src.name)

        machine, deps = _pe_info(src)
        if key == "libdjvulibre-21.dll":
            core_machine = machine

        for dep_name in deps:
            dep_key = dep_name.lower()
            if dep_key in msys_index:
                if dep_key not in visited:
                    queue.append(msys_index[dep_key])
            elif dep_key.startswith("lib") and not (sys32 / dep_name).exists():
                missing_lib_deps.append(f"{src.name} -> {dep_name}")

    for name in CORE_BINARIES:
        if not (out_dir / name).is_file():
            raise RuntimeError(f"Expected copied file missing: {out_dir / name}")

    if missing_lib_deps:
        raise RuntimeError(
            "Missing non-system MSYS2 DLL dependencies:\n  " + "\n  ".join(missing_lib_deps)
        )

    print(f"PE machine of libdjvulibre-21.dll: 0x{core_machine:x}")
    return sorted(copied)


def fetch_and_collect_x86(out_dir: Path) -> list[str]:
    """Download pinned official MSYS2 mingw32 packages directly and extract 32-bit DjVu binaries."""
    tar_exe = shutil.which("tar") or r"C:\Windows\System32\tar.exe"
    tmp_dir = Path(tempfile.mkdtemp(prefix="msys2_x86_djvu_"))
    extract_dir = tmp_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)

    try:
        for pkg_name in MINGW32_PACKAGES:
            url = MINGW32_BASE_URL + pkg_name
            dst_pkg = tmp_dir / pkg_name
            print(f"Fetching {pkg_name} ...")
            req = urllib.request.Request(url, headers={"User-Agent": "ReadErasmus-Build/1.3"})
            with urllib.request.urlopen(req, timeout=120) as resp, dst_pkg.open("wb") as out:
                shutil.copyfileobj(resp, out)
            subprocess.run([tar_exe, "-xf", str(dst_pkg), "-C", str(extract_dir)], check=True)

        msys_bin = extract_dir / "mingw32" / "bin"
        return collect_djvu_toolchain(msys_bin, out_dir)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect MSYS2 DjVuLibre binaries & DLL deps.")
    grp = parser.add_mutually_exclusive_group(required=True)
    grp.add_argument("--msys-bin", help="Path to MSYS2 bin directory (e.g. C:\\msys64\\clangarm64\\bin)")
    grp.add_argument("--fetch-x86", action="store_true", help="Fetch pinned 32-bit mingw32 packages from repo.msys2.org")
    parser.add_argument("--out", required=True, help="Target output directory (e.g. app/bin/djvu/x86)")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    if args.fetch_x86:
        copied = fetch_and_collect_x86(out_path)
    else:
        copied = collect_djvu_toolchain(Path(args.msys_bin), out_path)

    print(f"Collected {len(copied)} DjVu files into {args.out}:")
    for fname in copied:
        print(f"  - {fname}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
