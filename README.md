English | [Русский](README.ru.md)

# ReadErasmus

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64%20%7C%20ARM64%20%7C%20x86-lightgrey.svg)](#installation-windows)
[![Languages: 15](https://img.shields.io/badge/UI%20languages-15%20(incl.%20RTL)-success.svg)](#localization)

**ReadErasmus** is an open-source Windows desktop document reader, local book library manager, and offline OCR studio built with Python and Qt (`PySide6` on x64/ARM64, `PyQt5` on 32-bit x86).

---

## Features (v1.3.0)

- **Multi-Architecture Windows Support:** Native builds for **Windows 64-bit (`x64`)**, **Windows ARM64 (`arm64`)**, and **Windows 32-bit (`x86`)**, with automatic architecture detection and manual version selection in the installer.

- **Multi-format Library & Reader:** Supports `FB2`, `EPUB`, `PDF`, `DJVU`, `MOBI`, `DOCX`, `RTF`, `TXT`, `CBZ`, and `CBR` with automatic cover extraction, metadata editing, reading progress tracking, collections, tags, and watched folders.
- **Quotes & Bookmarks:** Capture color-coded highlights, inline notes, and bookmarks across your library.
- **Offline OCR Studio & Page Editor:** Built-in image preprocessing and Tesseract OCR recognition (`eng` + `rus` bundled from `tesseract-ocr/tessdata_best`), page deskew/cleanup, text-layer embedding, and smart table-of-contents detection.
- **DjVu Creation & Document Conversion:** Merge, reorder, convert, and export scanned pages or images directly to `.djvu` or `.pdf` using the bundled DjVuLibre toolchain.
- **Native & Portable Windows Modes:** Runs either as an installed Windows application (`ReadErasmus_Setup.exe`) with optional file associations and uninstaller, or in portable mode (`ReadErasmus_Portable.zip`) storing `data/` alongside `ReadErasmus.exe`.
- **15 Interface Languages + RTL Support:** Full localization across `en`, `ru`, `zh`, `es`, `fr`, `de`, `pt`, `it`, `ja`, `ko`, `ar` (RTL layout), `hi`, `tr`, `uk`, and `pl` across the main app, GUI installer, and uninstaller.
- **In-App About & License Viewer:** Dedicated About dialog displaying the full GNU GPL v3.0 license and third-party notices.

---

## Installation (Windows)

Download the latest release from the [GitHub Releases](https://github.com/Anima-ex-Machina0/ReadErasmus/releases) page:

- **`ReadErasmus_Setup.exe`** — Lightweight universal smart installer (~12 MB, runs on 32-bit x86, 64-bit x64, and ARM64 Windows): detects your OS architecture automatically, lets you choose **x64 / ARM64 / x86**, and installs from a local archive or downloads the matching build from GitHub Releases with SHA-256 verification.
- **`ReadErasmus_Setup_x64.exe` / `ReadErasmus_Setup_arm64.exe` / `ReadErasmus_Setup_x86.exe`** — Standalone offline installers with bundled payload for each architecture (no internet required).
- **`ReadErasmus_Portable_x64.zip` / `ReadErasmus_Portable_arm64.zip` / `ReadErasmus_Portable_x86.zip`** — Standalone portable archives. Extract anywhere and launch `ReadErasmus.exe` (keep the `portable.mode` marker file next to the executable).

### Verifying Release Checksums

Verify downloaded artifacts against `SHA256SUMS.txt` using PowerShell:

```powershell
Get-FileHash .\ReadErasmus_Setup.exe -Algorithm SHA256
Get-FileHash .\ReadErasmus_Portable_x64.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

---

## Running from Source

### Prerequisites

- Windows 10/11 (`x64`, `ARM64`, or `32-bit x86`)
- Python 3.11 or 3.12 (native `x64`, `arm64`, or `x86` interpreter matching your target)

### Setup

```powershell
git clone https://github.com/Anima-ex-Machina0/ReadErasmus.git
cd ReadErasmus

python -m venv .venv
.venv\Scripts\activate

# For 64-bit x64 or ARM64 Windows:
pip install -r requirements.txt
# Or for 32-bit x86 Windows:
# pip install -r requirements-x86.txt

python packaging\fetch_tessdata.py
```

Run the application:

```powershell
python main.py
```

Or double-click [`launch.bat`](launch.bat) after the `.venv` and OCR models are initialized.

---

## Building Windows Executables

Install development/build dependencies (`pyinstaller`, `PyYAML`) for your target architecture (`requirements-dev.txt` for x64/ARM64, or `requirements-dev-x86.txt` for 32-bit x86), collect MSYS2 DjVuLibre DLLs for `x86`/`arm64` via `packaging/collect_msys2_djvu.py`, and ensure OCR models are present and verified:

```powershell
pip install -r requirements-dev.txt
python packaging\fetch_tessdata.py
python packaging\fetch_tessdata.py --check
python packaging\build_release.py --build-universal-setup
```

Or run [`build_exe.bat`](build_exe.bat). Outputs are placed in `release/`:

- `release/ReadErasmus_Setup.exe` (universal smart installer, when `--build-universal-setup` is used)
- `release/ReadErasmus_Setup_<arch>.exe` (offline installer)
- `release/ReadErasmus_Portable_<arch>.zip`
- `release/ReadErasmus_Portable_<arch>/`
- `release/SHA256SUMS.txt`

---

## Localization

Translation catalogs live in [`app/locales/`](app/locales) and are managed with [`packaging/i18n_tool.py`](packaging/i18n_tool.py):

```powershell
python packaging\i18n_tool.py --extract --audit --verify
```

All 15 language catalogs (`en`, `ru`, `zh`, `es`, `fr`, `de`, `pt`, `it`, `ja`, `ko`, `ar`, `hi`, `tr`, `uk`, `pl`) are verified in CI for key parity, placeholder integrity, and absence of untranslated strings. See [`CONTRIBUTING.md`](CONTRIBUTING.md) for guidelines on adding or refining translations.

---

## License & Legal Notices

Copyright (C) 2026 **Anima ex Machina**.

ReadErasmus is free software: you can redistribute it and/or modify it under the terms of the **GNU General Public License** as published by the Free Software Foundation, either **version 3 of the License**, or (at your option) any later version (`GPL-3.0-or-later`). See [`LICENSE`](LICENSE) for the complete license text.

### Third-Party Components & PyMuPDF AGPL-3.0 Notice

- Full license attributions for Python libraries, prebuilt DjVuLibre Windows binaries (`app/bin/djvu/`), and Tesseract OCR models (`app/bin/tessdata/`) are documented in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- ReadErasmus uses **PyMuPDF** (`fitz`), distributed by Artifex Software under the **GNU Affero General Public License v3.0 (`AGPL-3.0-only`)**. Under **Section 13** of GPL-3.0 and AGPL-3.0, combining ReadErasmus (`GPL-3.0-or-later`) with PyMuPDF is explicitly permitted; if a combined work is modified and deployed for remote network interaction, the network-interaction source disclosure requirements of AGPL-3.0 Section 13 apply.
