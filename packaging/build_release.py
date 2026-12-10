# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Build ReadErasmus executables for x64, arm64, and x86 (32-bit), plus universal web/local installer."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.arch import SUPPORTED_ARCHES, get_process_arch  # noqa: E402
from app.qt_compat import QT_BACKEND  # noqa: E402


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


def _resolve_djvu_source(arch: str) -> Path:
    arch_dir = ROOT / "app" / "bin" / "djvu" / arch
    base_dir = ROOT / "app" / "bin" / "djvu"
    cand = arch_dir if (arch_dir / "libdjvulibre-21.dll").is_file() else base_dir
    required = ("libdjvulibre-21.dll", "c44.exe", "djvm.exe", "djvused.exe")
    missing = [f for f in required if not (cand / f).is_file()]
    if missing:
        raise FileNotFoundError(
            f"Missing DjVu binaries in {cand} for arch={arch}: {', '.join(missing)}. "
            "Run packaging/collect_msys2_djvu.py for non-x64 targets."
        )
    return cand


def _build_setup_exe(
    py: str,
    ico: Path,
    dist_dir: Path,
    spec_dir: Path,
    build_dir: Path,
    *,
    exe_name: str,
    meta: dict,
    payload_zip: Path | None,
) -> Path:
    meta_file = build_dir / "installer_meta.json"
    meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    cmd = [
        py,
        "-m",
        "PyInstaller",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--name",
        exe_name,
        "--icon",
        str(ico),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(ROOT),
        "--add-data",
        f"{meta_file};.",
        "--add-data",
        f"{ico};app/assets",
        "--add-data",
        f"{ROOT / 'app' / 'locales'};app/locales",
        "--hidden-import",
        "app.arch",
        "--hidden-import",
        "app.i18n",
        "--hidden-import",
        "app.windows_integration",
        "--exclude-module",
        "PySide6",
        "--exclude-module",
        "PyQt5",
        "--exclude-module",
        "pymupdf",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "lxml",
    ]
    if payload_zip is not None:
        cmd.extend(["--add-data", f"{payload_zip};."])
    cmd.append(str(ROOT / "packaging" / "installer_gui.py"))

    _run(cmd)
    built = dist_dir / f"{exe_name}.exe"
    if not built.is_file():
        raise FileNotFoundError(f"Expected built setup exe: {built}")
    return built


def _write_sha256sums(release_dir: Path, arch: str, extra_files: list[Path]) -> list[Path]:
    ordered_names = [
        "ReadErasmus_Setup.exe",
        *(f"ReadErasmus_Setup_{a}.exe" for a in SUPPORTED_ARCHES),
        *(f"ReadErasmus_Portable_{a}.zip" for a in SUPPORTED_ARCHES),
    ]
    arch_lines = [f"{_sha256_file(p)}  {p.name}" for p in extra_files if p.is_file()]
    arch_sums = release_dir / f"SHA256SUMS_{arch}.txt"
    arch_sums.write_bytes(("\n".join(arch_lines) + "\n").encode("utf-8"))

    all_paths = [release_dir / name for name in ordered_names if (release_dir / name).is_file()]
    all_lines = [f"{_sha256_file(p)}  {p.name}" for p in all_paths]
    combined_sums = release_dir / "SHA256SUMS.txt"
    combined_sums.write_bytes(("\n".join(all_lines) + "\n").encode("utf-8"))
    return [arch_sums, combined_sums]


def build_all(*, target_arch: str | None = None, build_universal_setup: bool = False, skip_app: bool = False) -> None:
    py = sys.executable
    arch = (target_arch or get_process_arch()).strip().lower()
    if arch not in SUPPORTED_ARCHES:
        raise ValueError(f"Unsupported architecture: {arch}")

    proc_arch = get_process_arch()
    if not skip_app and arch != proc_arch:
        raise RuntimeError(
            f"Requested --arch={arch}, but current Python runtime is {proc_arch}. "
            "PyInstaller must run inside a matching Python interpreter."
        )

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

    djvu_src_dir = _resolve_djvu_source(arch)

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

    app_dist = dist_dir / "ReadErasmus"
    built_files: list[Path] = []

    if not skip_app:
        print(f"=== Building ReadErasmus for arch={arch} (Qt backend={QT_BACKEND}, DjVu={djvu_src_dir}) ===")
        if app_dist.exists():
            shutil.rmtree(app_dist, ignore_errors=True)

        qt_hidden = (
            ["PySide6.QtSvg", "PySide6.QtNetwork"]
            if QT_BACKEND == "PySide6"
            else ["PyQt5.QtSvg", "PyQt5.QtNetwork", "PyQt5.sip"]
        )
        qt_excludes = (
            [
                "PyQt5",
                "PySide6.QtWebEngineCore",
                "PySide6.QtWebEngineWidgets",
                "PySide6.Qt3DCore",
                "PySide6.QtMultimedia",
                "PySide6.QtQml",
                "PySide6.QtQuick",
            ]
            if QT_BACKEND == "PySide6"
            else ["PySide6"]
        )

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
            f"{djvu_src_dir};app/bin/djvu",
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
            "app.arch",
            "--hidden-import",
            "app.i18n",
            "--hidden-import",
            "app.qt_compat",
            *(item for mod in qt_hidden for item in ("--hidden-import", mod)),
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
            *(item for mod in qt_excludes for item in ("--exclude-module", mod)),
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

        # 2. Assemble Portable folder + Portable zip + Offline Installer payload.zip
        portable_dir = release_dir / f"ReadErasmus_Portable_{arch}"
        if portable_dir.exists():
            shutil.rmtree(portable_dir, ignore_errors=True)
        shutil.copytree(app_dist, portable_dir)
        (portable_dir / "portable.mode").write_text(
            "ReadErasmus Portable Mode: keep data/ alongside ReadErasmus.exe\n",
            encoding="utf-8",
        )

        portable_zip = release_dir / f"ReadErasmus_Portable_{arch}.zip"
        if portable_zip.exists():
            portable_zip.unlink()
        _zip_directory(portable_dir, portable_zip)
        built_files.append(portable_zip)

        payload_zip = build_dir / "payload.zip"
        if payload_zip.exists():
            payload_zip.unlink()
        _zip_directory(app_dist, payload_zip)

        # 3. Build architecture-specific offline ReadErasmus_Setup_<arch>.exe
        built_arch_setup = _build_setup_exe(
            py,
            ico,
            dist_dir,
            spec_dir,
            build_dir,
            exe_name=f"ReadErasmus_Setup_{arch}",
            meta={"arch": arch, "bundled": True},
            payload_zip=payload_zip,
        )
        final_arch_setup = release_dir / f"ReadErasmus_Setup_{arch}.exe"
        shutil.copy2(built_arch_setup, final_arch_setup)
        built_files.append(final_arch_setup)

    if build_universal_setup:
        built_uni_setup = _build_setup_exe(
            py,
            ico,
            dist_dir,
            spec_dir,
            build_dir,
            exe_name="ReadErasmus_Setup",
            meta={"arch": "universal", "bundled": False},
            payload_zip=None,
        )
        final_uni_setup = release_dir / "ReadErasmus_Setup.exe"
        shutil.copy2(built_uni_setup, final_uni_setup)
        built_files.append(final_uni_setup)

    sums_paths = _write_sha256sums(release_dir, arch, built_files)

    print("\n=== RELEASE BUILD COMPLETE ===")
    for p in built_files:
        print(f"  - {p} ({p.stat().st_size / (1024 * 1024):.1f} MB)")
    for sp in sums_paths:
        print(f"  - Checksums: {sp}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build ReadErasmus release artifacts.")
    parser.add_argument("--arch", default="", choices=("", *SUPPORTED_ARCHES), help="Target architecture (defaults to Python process arch)")
    parser.add_argument(
        "--build-universal-setup",
        action="store_true",
        help="Also build lightweight universal ReadErasmus_Setup.exe (web/local architecture selector)",
    )
    parser.add_argument("--skip-app", action="store_true", help="Skip building main application and offline installer")
    args = parser.parse_args(argv)

    build_all(
        target_arch=args.arch or None,
        build_universal_setup=args.build_universal_setup,
        skip_app=args.skip_app,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
