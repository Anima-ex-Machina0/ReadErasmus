# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Fetch and verify official Tesseract OCR models (`tessdata_best`) for ReadErasmus."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
TESSDATA_DIR = ROOT / "app" / "bin" / "tessdata"

TESSDATA_MANIFEST: dict[str, dict[str, object]] = {
    "eng.traineddata": {
        "sha256": "8280aed0782fe27257a68ea10fe7ef324ca0f8d85bd2fd145d1c2b560bcb66ba",
        "size": 15400601,
        "url": "https://github.com/tesseract-ocr/tessdata_best/raw/main/eng.traineddata",
    },
    "rus.traineddata": {
        "sha256": "b617eb6830ffabaaa795dd87ea7fd251adfe9cf0efe05eb9a2e8128b7728d6b6",
        "size": 15301764,
        "url": "https://github.com/tesseract-ocr/tessdata_best/raw/main/rus.traineddata",
    },
}


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_model(name: str, spec: dict[str, object]) -> tuple[bool, str]:
    target = TESSDATA_DIR / name
    expected_sha = str(spec["sha256"]).lower()
    expected_size = int(spec["size"])
    if not target.is_file():
        return False, f"MISSING: {target}"
    actual_size = target.stat().st_size
    if actual_size != expected_size:
        return False, f"SIZE MISMATCH for {name}: got {actual_size}, expected {expected_size}"
    actual_sha = compute_sha256(target)
    if actual_sha != expected_sha:
        return False, f"SHA256 MISMATCH for {name}: got {actual_sha}, expected {expected_sha}"
    return True, f"OK: {name} ({actual_size} bytes, sha256={actual_sha[:12]}...)"


def download_model(name: str, spec: dict[str, object]) -> None:
    TESSDATA_DIR.mkdir(parents=True, exist_ok=True)
    target = TESSDATA_DIR / name
    url = str(spec["url"])
    expected_sha = str(spec["sha256"]).lower()
    expected_size = int(spec["size"])

    print(f"Downloading {name} from {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "ReadErasmus-FetchTessdata/1.0"})
    fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".part", dir=str(TESSDATA_DIR))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_file:
            with urllib.request.urlopen(req, timeout=120) as resp:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    out_file.write(chunk)
        actual_size = tmp_path.stat().st_size
        actual_sha = compute_sha256(tmp_path)
        if actual_size != expected_size or actual_sha != expected_sha:
            raise ValueError(
                f"Downloaded {name} failed integrity check: "
                f"size={actual_size}/{expected_size}, sha256={actual_sha}/{expected_sha}"
            )
        os.replace(tmp_path, target)
        print(f"Verified & saved {name} ({actual_size} bytes).")
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch or verify Tesseract traineddata models.")
    parser.add_argument("--check", action="store_true", help="Verify existing models without downloading")
    parser.add_argument("--force", action="store_true", help="Re-download models even if already verified")
    args = parser.parse_args(argv)

    all_ok = True
    for name, spec in TESSDATA_MANIFEST.items():
        ok, msg = verify_model(name, spec)
        if args.check:
            print(msg)
            if not ok:
                all_ok = False
            continue

        if ok and not args.force:
            print(msg)
            continue

        try:
            download_model(name, spec)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"ERROR fetching {name}: {exc}", file=sys.stderr)
            all_ok = False

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
