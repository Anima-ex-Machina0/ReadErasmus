# Security Policy

## Supported Versions

Only the latest minor release series receives security updates and fixes:

| Version | Supported          |
| ------- | ------------------ |
| 1.2.x   | :white_check_mark: |
| < 1.2.0 | :x:                |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, please use GitHub's **Private Vulnerability Reporting** feature on the repository's **Security** tab (`Security` -> `Advisories` -> `Report a vulnerability`), or contact the maintainer **Anima ex Machina** privately if an alternate channel is enabled on the repository.

When reporting a vulnerability, please include:
- ReadErasmus version (`1.2.0` or commit hash) and Windows version
- Affected file parser or component (e.g., PDF, EPUB, FB2, CBZ/CBR, DjVuLibre CLI wrapper, IPC socket, or installer)
- Minimal proof-of-concept steps or sample document description
- Potential impact (e.g., arbitrary file write, code execution, crash, privilege escalation in installer)

We aim to acknowledge reports within 5 business days and provide an assessment or fix timeline once reproduced.

## Offline Design & Verification

- ReadErasmus operates fully offline at runtime: reading, local SQLite library indexing, and Tesseract OCR do not make outbound network requests.
- Official release binaries (`ReadErasmus_Setup.exe`, `ReadErasmus_Portable.zip`) ship with `SHA256SUMS.txt` generated during the build; always verify checksums before running downloaded executables.
- OCR models fetched by `packaging/fetch_tessdata.py` are strictly verified against pinned SHA-256 digests before installation into `app/bin/tessdata/`.
