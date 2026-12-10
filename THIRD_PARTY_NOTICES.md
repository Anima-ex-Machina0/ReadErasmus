# Third-Party Notices & Attributions

ReadErasmus is free software licensed under the **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**, Copyright (C) 2026 Anima ex Machina. See [`LICENSE`](LICENSE) for the full license text.

This document lists third-party components, libraries, binaries, and OCR language models used or distributed with ReadErasmus, along with their respective licenses and upstream sources.

---

## 1. Python Runtime Dependencies (`requirements.txt`)

| Component | Purpose | License | Upstream |
| --- | --- | --- | --- |
| **PySide6-Essentials** (Qt for Python, `x64` & `arm64`) | Desktop GUI framework (64-bit x64 / ARM64) | LGPL-3.0-only / GPL-2.0-or-later / GPL-3.0-or-later | https://doc.qt.io/qtforpython-6/ |
| **PyQt5** (Riverbank Computing, `x86` 32-bit) | Desktop GUI framework (32-bit Windows builds) | **GNU GPL-3.0-only** | https://riverbankcomputing.com/software/pyqt/ |
| **PyMuPDF** (`fitz`, Artifex Software) | PDF, EPUB, FB2, XPS, CBZ, MOBI rendering & text extraction | **GNU AGPL-3.0-only** (commercial dual-license available) | https://github.com/pymupdf/PyMuPDF |
| **Pillow** | Image processing & DjVu cover/OCR frame handling | MIT-CMU (HPND) | https://python-pillow.org/ |
| **NumPy** | Numerical image processing for OCR & page filtering | BSD-3-Clause | https://numpy.org/ |
| **python-docx** | `.docx` document text & metadata parsing | MIT | https://github.com/python-openxml/python-docx |
| **striprtf** | `.rtf` rich text parsing | BSD-3-Clause | https://github.com/joshy/striprtf |
| **lxml** | XML/HTML parsing for FB2/EPUB metadata | BSD-3-Clause | https://lxml.de/ |
| **rarfile** | `.cbr` / RAR comic archive support | ISC | https://github.com/markokr/rarfile |

### Important GPL-3.0 Section 13 Compatibility Notice (`PyMuPDF`)

ReadErasmus depends on **PyMuPDF** (`fitz`), which is distributed by Artifex Software under the **GNU Affero General Public License v3.0 (`AGPL-3.0-only`)**. Pursuant to **Section 13** of both the GNU GPL v3.0 and the GNU AGPL v3.0, ReadErasmus (licensed under `GPL-3.0-or-later`) may be combined and distributed together with AGPL-3.0 components in a single covered work. Note that if you modify or deploy a combined work containing PyMuPDF to interact with users remotely over a computer network, the network-interaction source-disclosure requirements of **GNU AGPL v3.0 Section 13** apply to the corresponding source of the combined work.

---

## 2. Build & Development Dependencies (`requirements-dev.txt`)

| Component | Purpose | License | Upstream |
| --- | --- | --- | --- |
| **PyInstaller** | Freezing Windows executables (`ReadErasmus.exe`, `ReadErasmus_Setup.exe`) | GPL-2.0-or-later with Bootloader Exception | https://pyinstaller.org/ |
| **PyYAML** | YAML validation for GitHub Actions workflows & issue templates in CI | MIT | https://pyyaml.org/ |

---

## 3. Bundled Binaries (`app/bin/djvu/`)

The Windows distribution bundles prebuilt DjVuLibre tools and their MinGW-w64 runtime DLLs so DjVu decoding, metadata/TOC inspection, and DjVu encoding work out of the box on Windows. Prebuilt `x64` binaries are kept in `app/bin/djvu/`, while native `x86` (`mingw-w64-i686-djvulibre`) and `arm64` (`mingw-w64-clang-aarch64-djvulibre`) builds are collected automatically from MSYS2 during CI/release builds via `packaging/collect_msys2_djvu.py`.

| Files | Component | License | Upstream / Source Availability |
| --- | --- | --- | --- |
| `libdjvulibre-21.dll`, `c44.exe`, `djvm.exe`, `djvused.exe` | **DjVuLibre** | **GNU GPL-2.0-or-later** | https://djvu.sourceforge.net/ · https://sourceforge.net/projects/djvu/ (corresponding source code is available from the upstream DjVuLibre project) |
| `libgcc_s_seh-1.dll`, `libstdc++-6.dll` | **GCC / MinGW-w64 Runtime Libraries** | **GPL-3.0-or-later with GCC Runtime Library Exception 3.1** | https://gcc.gnu.org/ · https://www.mingw-w64.org/ |
| `libwinpthread-1.dll` | **MinGW-w64 winpthreads** | **MIT / BSD-style** | https://www.mingw-w64.org/ |
| `libiconv-2.dll` | **GNU libiconv** | **LGPL-2.1-or-later** | https://www.gnu.org/software/libiconv/ |
| `libjpeg-8.dll` | **libjpeg-turbo / IJG JPEG** | **IJG / Modified BSD-3-Clause / Zlib** | https://libjpeg-turbo.org/ |

---

## 4. OCR Language Models (`app/bin/tessdata/`)

Tesseract OCR trained models are not stored directly in Git history due to their binary size (~30 MB total). Instead, `packaging/fetch_tessdata.py` downloads official models from `tesseract-ocr/tessdata_best` and verifies their exact SHA-256 digests before bundling them into release builds.

| File | Component | License | Expected SHA-256 | Upstream |
| --- | --- | --- | --- | --- |
| `eng.traineddata` | Tesseract `tessdata_best` (English) | **Apache-2.0** (compatible with GPL-3.0) | `8280aed0782fe27257a68ea10fe7ef324ca0f8d85bd2fd145d1c2b560bcb66ba` | https://github.com/tesseract-ocr/tessdata_best |
| `rus.traineddata` | Tesseract `tessdata_best` (Russian) | **Apache-2.0** (compatible with GPL-3.0) | `b617eb6830ffabaaa795dd87ea7fd251adfe9cf0efe05eb9a2e8128b7728d6b6` | https://github.com/tesseract-ocr/tessdata_best |
