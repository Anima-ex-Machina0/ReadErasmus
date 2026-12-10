# Contributing to ReadErasmus

Thank you for considering contributing to **ReadErasmus**!

By participating in this project, you agree to abide by the [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).

---

## Development Setup

1. Clone your fork on Windows 10/11 (x64) with Python 3.11 or 3.12 installed:

   ```powershell
   git clone https://github.com/Anima-ex-Machina0/ReadErasmus.git
   cd ReadErasmus
   python -m venv .venv
   .venv\Scripts\activate
   ```

2. Install development dependencies and download verified Tesseract OCR models:

   ```powershell
   pip install -r requirements-dev.txt
   python packaging\fetch_tessdata.py
   python packaging\fetch_tessdata.py --check
   ```

3. Launch from source:

   ```powershell
   python main.py
   ```

---

## Code Style & Guidelines

- Target **Python 3.11+** with clean type annotations (`from __future__ import annotations`).
- Keep `app/i18n.py` **pure Python stdlib** (no `PySide6` imports) because it is shared with the Tkinter-based GUI installer (`packaging/installer_gui.py`).
- Wrap every user-visible Russian source string in the Python UI/installer code in `tr("...")` with literal string keys (use `tr("Text {var}", var=val)` instead of f-strings inside `tr(...)`).
- Never commit files inside `data/` (`library.db`, `covers/`) or large `.traineddata` binaries.
- Add `# SPDX-License-Identifier: GPL-3.0-or-later` headers when introducing new top-level modules or scripts.

---

## Localization & Verification Checks

Before opening a Pull Request, run all local checks cleanly:

```powershell
# 1. Syntax / bytecode compilation
python -m compileall -q main.py app packaging

# 2. Verify OCR models integrity
python packaging\fetch_tessdata.py --check

# 3. Extract strings, check for unwrapped UI strings, and validate all 15 locale JSON files
python packaging\i18n_tool.py --extract --audit --verify
```

If you add or modify user-facing text in UI files:
1. Run `python packaging\i18n_tool.py --extract --audit` to update `app/locales/ru.json`.
2. Add matching translations to the remaining 14 files under `app/locales/`, preserving all `{placeholder}` variable names exactly.
3. Confirm `python packaging\i18n_tool.py --extract --audit --verify` reports `15/15 locales valid, ... 0 errors`.

---

## Pull Request Checklist

- [ ] Code compiles cleanly (`python -m compileall -q main.py app packaging`).
- [ ] `python packaging\i18n_tool.py --extract --audit --verify` passes with 0 errors.
- [ ] Headless smoke tests pass (`QT_QPA_PLATFORM=offscreen` app smoke test and `packaging/installer_gui.py --gui-smoke-test`).
- [ ] [`CHANGELOG.md`](CHANGELOG.md) is updated if your PR introduces user-visible changes.
- [ ] No personal files, database artifacts (`data/`), or unverified binaries are staged.

---

## Licensing for Contributions

ReadErasmus is licensed under **GNU GPL v3.0 or later (`GPL-3.0-or-later`)**; see [`LICENSE`](LICENSE). By submitting a Pull Request, you agree that your contributions will be licensed under **`GPL-3.0-or-later`** (inbound = outbound), Copyright of your modifications retained by you alongside the project notices.
