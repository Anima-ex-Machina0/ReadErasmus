## Summary

Describe what this pull request changes and why.

## Related Issue

Closes #(issue number, if applicable)

## Type of Change

- [ ] Bug fix
- [ ] New feature
- [ ] Localization / translation update
- [ ] Documentation / packaging / CI update

## Checklist

- [ ] `python -m compileall -q main.py app packaging` passes
- [ ] `python packaging/fetch_tessdata.py --check` passes
- [ ] `python packaging/i18n_tool.py --extract --audit --verify` reports `15/15 locales valid, 0 errors`
- [ ] No files inside `data/` (`library.db`, `covers/`) or large `.traineddata` binaries are committed
- [ ] Tested GUI / headless smoke checks on Windows (`QT_QPA_PLATFORM=offscreen` and/or `packaging/installer_gui.py --gui-smoke-test`)
- [ ] Updated `CHANGELOG.md` (if user-facing)
- [ ] Contributions are submitted under **GNU GPL v3.0 or later (`GPL-3.0-or-later`)**
