# Changelog

All notable changes to **ReadErasmus** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.0] - 2026-12-10

### Added
- Licensed the project publicly under **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**, Copyright (C) 2026 **Anima ex Machina**.
- Added full official GNU GPL v3.0 [`LICENSE`](LICENSE) and comprehensive [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) covering Python dependencies (including PyMuPDF AGPL-3.0 Section 13 compatibility notice), DjVuLibre binaries (`app/bin/djvu/`), and Tesseract OCR models.
- Added localized **About & License dialog** (`AboutDialog`) accessible from the Library sidebar, displaying app metadata, description, verbatim GNU GPL v3.0 license text, and third-party notices across all 15 supported UI languages.
- Added [`packaging/fetch_tessdata.py`](packaging/fetch_tessdata.py) to fetch and SHA-256 verify official `eng.traineddata` and `rus.traineddata` models (`tesseract-ocr/tessdata_best`) on developer machines and CI without bloating Git history.
- Added bilingual repository documentation ([`README.md`](README.md), [`README.ru.md`](README.ru.md)), [`CONTRIBUTING.md`](CONTRIBUTING.md), [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md), [`SECURITY.md`](SECURITY.md), and `requirements-dev.txt`.
- Added `.github/workflows/ci.yml` and `.github/workflows/release.yml` along with GitHub Issue and Pull Request templates.
- Release build script now bundles `LICENSE` and `THIRD_PARTY_NOTICES.md` into the executable, portable ZIP, and installer payload, and generates `release/SHA256SUMS.txt`.

### Changed
- Bumped application version from `1.1.0` to `1.2.0` across runtime config, package metadata, GUI installer, and Inno Setup recipe.
- Added SPDX license and copyright headers to top-level entrypoints and packaging scripts.
- Updated all 15 localization catalogs (`app/locales/*.json`) to 700 keys covering the new About dialog and license views.

## [1.1.0] - 2026-12-09

### Added
- Full 15-language internationalization (`ru`, `en`, `zh`, `es`, `fr`, `de`, `pt`, `it`, `ja`, `ko`, `ar` with RTL layout, `hi`, `tr`, `uk`, `pl`) across the desktop application, GUI installer, and uninstaller.
- Language switcher menu in the Library sidebar and installer UI, plus OS system locale auto-detection and install-time language hint propagation.
- Automated string extraction, unwrapped Cyrillic audit, and catalog verification CLI tool (`packaging/i18n_tool.py`).
- Improved Windows uninstaller and legacy install cleanup alongside `--self-test` verification for frozen builds.
