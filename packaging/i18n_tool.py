# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""i18n extraction, untranslated-string audit, and locale verification tool for ReadErasmus."""

from __future__ import annotations

import argparse
import ast
import json
import re
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.i18n import SUPPORTED_LANGUAGES  # noqa: E402

LOCALES_DIR = ROOT / "app" / "locales"
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_FORMATTER = string.Formatter()

_AUDIT_FILES = [
    *sorted((ROOT / "app" / "ui").glob("*.py")),
    ROOT / "app" / "config.py",
    ROOT / "app" / "database.py",
    ROOT / "app" / "metadata_extractor.py",
    ROOT / "app" / "models.py",
    ROOT / "app" / "themes.py",
    ROOT / "app" / "windows_integration.py",
    ROOT / "main.py",
    ROOT / "packaging" / "installer_gui.py",
]

# Legacy Windows shortcut filenames on disk & deprecated compat constant (not runtime UI text)
_AUDIT_ALLOWLIST = {
    "Удалить ReadEra Studio.lnk",
    "Удалить ",
    "Все книги (*.fb2 *.fb2.zip *.epub *.pdf *.mobi *.azw *.azw3 *.txt *.docx *.rtf *.cbz *.cbr *.djvu *.djv *.xps);;Художественные (FB2, EPUB, MOBI) (*.fb2 *.fb2.zip *.epub *.mobi *.azw *.azw3);;Документы (PDF, DOCX, RTF, TXT, DJVU, XPS) (*.pdf *.docx *.rtf *.txt *.djvu *.djv *.xps);;Комиксы (CBZ, CBR) (*.cbz *.cbr);;Все файлы (*.*)",
}


def _collect_source_files() -> list[Path]:
    files = [p for p in sorted((ROOT / "app").rglob("*.py")) if "__pycache__" not in p.parts]
    files.append(ROOT / "main.py")
    files.append(ROOT / "packaging" / "installer_gui.py")
    return files


def _is_i18n_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Name) and fn.id in ("tr", "N_"):
        return True
    if isinstance(fn, ast.Attribute) and fn.attr in ("tr", "N_"):
        return True
    return False


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


def extract_keys() -> list[str]:
    keys: set[str] = set()
    for path in _collect_source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if _is_i18n_call(node) and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    keys.add(arg0.value)
    return sorted(keys)


def cmd_extract() -> int:
    keys = extract_keys()
    LOCALES_DIR.mkdir(parents=True, exist_ok=True)
    ru_path = LOCALES_DIR / "ru.json"
    data = {k: k for k in keys}
    ru_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Extracted {len(keys)} unique i18n keys to {ru_path}")
    return 0


def cmd_audit() -> int:
    findings: list[str] = []
    for path in _AUDIT_FILES:
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        docs = _docstring_ids(tree)
        wrapped_ids: set[int] = set()
        for node in ast.walk(tree):
            if _is_i18n_call(node) and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    wrapped_ids.add(id(arg0))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) in docs or id(node) in wrapped_ids:
                    continue
                if node.value in _AUDIT_ALLOWLIST:
                    continue
                if _CYRILLIC_RE.search(node.value):
                    rel = path.relative_to(ROOT)
                    findings.append(f"{rel}:{node.lineno}: {node.value!r}")
    if findings:
        print(f"AUDIT FAILED: {len(findings)} unwrapped Cyrillic string(s):")
        for f in findings:
            print(" ", f)
        return 1
    print(f"AUDIT PASSED: 0 unwrapped Cyrillic strings across {len(_AUDIT_FILES)} files.")
    return 0


def _placeholder_fields(text: str) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = []
    for _lit, fname, fspec, _conv in _FORMATTER.parse(text):
        if fname is not None:
            fields.append((fname, fspec or ""))
    return sorted(fields)


def cmd_verify() -> int:
    ru_path = LOCALES_DIR / "ru.json"
    if not ru_path.is_file():
        print(f"Missing base locale: {ru_path}")
        return 1
    base_keys = set(json.loads(ru_path.read_text(encoding="utf-8")).keys())
    extracted_keys = set(extract_keys())
    if base_keys != extracted_keys:
        missing_in_ru = sorted(extracted_keys - base_keys)
        extra_in_ru = sorted(base_keys - extracted_keys)
        print(f"ru.json out of sync with source! missing={len(missing_in_ru)}, extra={len(extra_in_ru)}")
        if missing_in_ru:
            print("  Missing in ru.json:", missing_in_ru[:10])
        if extra_in_ru:
            print("  Extra in ru.json:", extra_in_ru[:10])
        return 1

    errors: list[str] = []
    for lang in SUPPORTED_LANGUAGES:
        p = LOCALES_DIR / f"{lang.code}.json"
        if not p.is_file():
            errors.append(f"[{lang.code}] Missing file {p}")
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"[{lang.code}] Invalid JSON: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"[{lang.code}] Top-level JSON must be object")
            continue

        keys = set(data.keys())
        missing = sorted(base_keys - keys)
        extra = sorted(keys - base_keys)
        if missing:
            errors.append(f"[{lang.code}] Missing {len(missing)} keys (e.g. {missing[:5]})")
        if extra:
            errors.append(f"[{lang.code}] Extra {len(extra)} keys (e.g. {extra[:5]})")

        for k, v in data.items():
            if not isinstance(v, str) or not v.strip():
                errors.append(f"[{lang.code}] Empty/non-str value for {k!r}")
                continue
            try:
                src_ph = _placeholder_fields(k)
                dst_ph = _placeholder_fields(v)
            except Exception as exc:
                errors.append(f"[{lang.code}] Bad format braces in {k!r} -> {v!r}: {exc}")
                continue
            if src_ph != dst_ph:
                errors.append(f"[{lang.code}] Placeholder mismatch for {k!r}: expected {src_ph}, got {dst_ph}")
                continue
            if src_ph:
                dummy = {name: (1 if ("d" in spec or "f" in spec) else "X") for name, spec in src_ph}
                try:
                    v.format(**dummy)
                except Exception as exc:
                    errors.append(f"[{lang.code}] Dry-run format failed for {k!r} -> {v!r}: {exc}")
            if lang.code not in ("ru", "uk") and _CYRILLIC_RE.search(v):
                errors.append(f"[{lang.code}] Untranslated Cyrillic in {k!r} -> {v!r}")

    if errors:
        print(f"VERIFY FAILED ({len(errors)} issue(s)):")
        for e in errors[:40]:
            print(" ", e)
        if len(errors) > 40:
            print(f"  ... +{len(errors) - 40} more")
        return 1

    print(f"VERIFY PASSED: {len(SUPPORTED_LANGUAGES)}/15 locales valid, {len(base_keys)} keys each, 0 errors.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="ReadErasmus i18n utility")
    parser.add_argument("--extract", action="store_true", help="Extract keys to app/locales/ru.json")
    parser.add_argument("--audit", action="store_true", help="Audit UI/app files for unwrapped Cyrillic strings")
    parser.add_argument("--verify", action="store_true", help="Verify all 15 locale JSON catalogs")
    args = parser.parse_args()

    rc = 0
    if args.extract:
        rc |= cmd_extract()
    if args.audit:
        rc |= cmd_audit()
    if args.verify:
        rc |= cmd_verify()
    if not (args.extract or args.audit or args.verify):
        parser.print_help()
        return 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
