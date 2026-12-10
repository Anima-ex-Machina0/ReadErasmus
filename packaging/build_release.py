# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Build ReadErasmus.exe (onedir), Portable folder/zip, and ReadErasmus_Setup.exe."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _run(cmd: list[str]) -> None:
    print("RUN:", " ".join(cmd), flush=True)
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}")


def _zip_directory(src_dir: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(src_dir)
                zf.write(p, arcname=str(rel))


def build_all() -> None:
    py = sys.executable

    # 0. Verify open-source license notices & OCR tessdata models before building
    license_file = ROOT / "LICENSE"
    notices_file = ROOT / "THIRD_PARTY_NOTICES.md"
    for req_file in (license_file, notices_file):
        if not req_file.is_file():
            raise FileNotFoundError(f"Missing required release notice file: {req_file}")

    tess_check = subprocess.run(
        [py, str(ROOT / "packaging" / "fetch_tessdata.py"), "--check"],
        cwd=str(ROOT),
    )
    if tess_check.returncode != 0:
        raise RuntimeError(
            "OCR tessdata models are missing or failed SHA-256 verification. "
            "Run `python packaging/fetch_tessdata.py` first."
        )

    # 1. Generate high-res multi-size app icon
    _run([py, str(ROOT / "packaging" / "generate_icon.py")])
    ico = ROOT / "app" / "assets" / "readerasmus.ico"
    if not ico.is_file():
        raise FileNotFoundError(f"Missing icon file: {ico}")

    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"
    release_dir = ROOT / "release"
    spec_dir = build_dir / "specs"
    spec_dir.mkdir(parents=True, exist_ok=True)
    release_dir.mkdir(parents=True, exist_ok=True)

    # Clean stale legacy ReadEraStudio outputs if present
    for legacy in (
        release_dir / "ReadEraStudio_Portable",
        release_dir / "ReadEraStudio_Portable.zip",
        release_dir / "ReadEraStudio_Setup.exe",
        dist_dir / "ReadEraStudio",
        dist_dir / "ReadEraStudio_Setup.exe",
    ):
        if legacy.is_dir():
            shutil.rmtree(legacy, ignore_errors=True)
        elif legacy.is_file():
            legacy.unlink(missing_ok=True)

    # 2. Build ReadErasmus.exe (--onedir)
    app_dist = dist_dir / "ReadErasmus"
    if app_dist.exists():
        shutil.rmtree(app_dist, ignore_errors=True)

    pyi_app_cmd = [
        py,
        "-m",
        "PyInstaller",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--name",
        "ReadErasmus",
        "--icon",
        str(ico),
        "--specpath",
        str(spec_dir),
        "--add-data",
        f"{ROOT / 'app' / 'bin' / 'djvu'};app/bin/djvu",
        "--add-data",
        f"{ROOT / 'app' / 'bin' / 'tessdata'};app/bin/tessdata",
        "--add-data",
        f"{ROOT / 'app' / 'assets'};app/assets",
        "--add-data",
        f"{ROOT / 'app' / 'locales'};app/locales",
        "--add-data",
        f"{license_file};.",
        "--add-data",
        f"{notices_file};.",
        "--hidden-import",
        "app.i18n",
        "--hidden-import",
        "PySide6.QtSvg",
        "--hidden-import",
        "PySide6.QtNetwork",
        "--hidden-import",
        "lxml.etree",
        "--hidden-import",
        "lxml._elementpath",
        "--hidden-import",
        "docx",
        "--hidden-import",
        "striprtf",
        "--hidden-import",
        "rarfile",
        "--hidden-import",
        "app.windows_integration",
        "--hidden-import",
        "app.editor.smart_ocr",
        "--hidden-import",
        "app.editor.smart_toc",
        "--exclude-module",
        "PySide6.QtWebEngineCore",
        "--exclude-module",
        "PySide6.QtWebEngineWidgets",
        "--exclude-module",
        "PySide6.Qt3DCore",
        "--exclude-module",
        "PySide6.QtMultimedia",
        "--exclude-module",
        "PySide6.QtQml",
        "--exclude-module",
        "PySide6.QtQuick",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "pytest",
        str(ROOT / "main.py"),
    ]
    _run(pyi_app_cmd)

    app_exe = app_dist / "ReadErasmus.exe"
    if not app_exe.is_file():
        raise FileNotFoundError(f"Expected built app exe: {app_exe}")

    shutil.copy2(license_file, app_dist / "LICENSE")
    shutil.copy2(notices_file, app_dist / "THIRD_PARTY_NOTICES.md")

    # 3. Assemble Portable folder + Portable zip + Installer payload.zip
    portable_dir = release_dir / "ReadErasmus_Portable"
    if portable_dir.exists():
        shutil.rmtree(portable_dir, ignore_errors=True)
    shutil.copytree(app_dist, portable_dir)
    (portable_dir / "portable.mode").write_text(
        "ReadErasmus Portable Mode: keep data/ alongside ReadErasmus.exe\n",
        encoding="utf-8",
    )

    portable_zip = release_dir / "ReadErasmus_Portable.zip"
    if portable_zip.exists():
        portable_zip.unlink()
    _zip_directory(portable_dir, portable_zip)

    payload_zip = build_dir / "payload.zip"
    if payload_zip.exists():
        payload_zip.unlink()
    _zip_directory(app_dist, payload_zip)

    # 4. Build single-file ReadErasmus_Setup.exe
    setup_cmd = [
        py,
        "-m",
        "PyInstaller",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--name",
        "ReadErasmus_Setup",
        "--icon",
        str(ico),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(ROOT),
        "--add-data",
        f"{payload_zip};.",
        "--add-data",
        f"{ico};app/assets",
        "--add-data",
        f"{ROOT / 'app' / 'locales'};app/locales",
        "--hidden-import",
        "app.i18n",
        "--hidden-import",
        "app.windows_integration",
        "--exclude-module",
        "PySide6",
        "--exclude-module",
        "pymupdf",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "lxml",
        str(ROOT / "packaging" / "installer_gui.py"),
    ]
    _run(setup_cmd)

    built_setup = dist_dir / "ReadErasmus_Setup.exe"
    final_setup = release_dir / "ReadErasmus_Setup.exe"
    if not built_setup.is_file():
        raise FileNotFoundError(f"Expected built setup exe: {built_setup}")
    shutil.copy2(built_setup, final_setup)

    checksums_path = release_dir / "SHA256SUMS.txt"
    checksum_lines = [
        f"{_sha256_file(final_setup)}  {final_setup.name}",
        f"{_sha256_file(portable_zip)}  {portable_zip.name}",
    ]
    checksums_path.write_bytes(("\n".join(checksum_lines) + "\n").encode("utf-8"))

    print("\n=== RELEASE BUILD COMPLETE ===")
    print(f"1. Native/Portable Installer: {final_setup} ({final_setup.stat().st_size / (1024 * 1024):.1f} MB)")
    print(f"2. Portable Folder:           {portable_dir / 'ReadErasmus.exe'}")
    print(f"3. Portable ZIP:              {portable_zip} ({portable_zip.stat().st_size / (1024 * 1024):.1f} MB)")
    print(f"4. SHA-256 Checksums:         {checksums_path}")


if __name__ == "__main__":
    build_all()
