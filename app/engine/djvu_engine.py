"""Native out-of-the-box DjVu rendering engine powered by bundled libdjvulibre-21.dll via ctypes."""

from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np

from app.arch import get_process_arch
from app.config import PROJECT_ROOT
from app.i18n import tr
from app.models import SearchMatch, TocItem

# DjVuLibre C-API constants (ddjvuapi.h)
DDJVU_JOB_NOTSTARTED = 0
DDJVU_JOB_STARTED = 1
DDJVU_JOB_OK = 2
DDJVU_JOB_FAILED = 3
DDJVU_JOB_STOPPED = 4

DDJVU_FORMAT_BGR24 = 0
DDJVU_FORMAT_RGB24 = 1
DDJVU_FORMAT_GREY8 = 4
DDJVU_RENDER_COLOR = 0

DDJVU_DOCTYPE_INDIRECT = 3
DDJVU_DOCTYPE_OLD_INDEXED = 5

# miniexp special values (miniexp.h)
MINIEXP_NIL = 0
MINIEXP_DUMMY = 2


class _DDjVuRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("w", ctypes.c_uint),
        ("h", ctypes.c_uint),
    ]


class _DDjVuPageInfo(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("dpi", ctypes.c_int),
        ("rotation", ctypes.c_int),
        ("version", ctypes.c_int),
    ]


class _DDjVuFileInfo(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_char),
        ("pageno", ctypes.c_int),
        ("size", ctypes.c_int),
        ("id", ctypes.c_char_p),
        ("name", ctypes.c_char_p),
        ("title", ctypes.c_char_p),
    ]


_LIB_SINGLETON: ctypes.CDLL | None = None
_DLL_DIR_HANDLE: Any = None


def get_bundled_djvu_dir() -> Path:
    """Locate bundled libdjvulibre DLL directory (works in dev and PyInstaller builds)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cand = Path(sys._MEIPASS) / "app" / "bin" / "djvu"
        if cand.exists():
            return cand
    arch_cand = PROJECT_ROOT / "app" / "bin" / "djvu" / get_process_arch()
    if (arch_cand / "libdjvulibre-21.dll").is_file():
        return arch_cand
    cand_exec = PROJECT_ROOT / "app" / "bin" / "djvu"
    if cand_exec.exists():
        return cand_exec
    return Path(__file__).resolve().parent.parent / "bin" / "djvu"


def load_djvulibre() -> ctypes.CDLL:
    """Load bundled libdjvulibre-21.dll once and bind C-API signatures."""
    global _LIB_SINGLETON, _DLL_DIR_HANDLE
    if _LIB_SINGLETON is not None:
        return _LIB_SINGLETON

    dll_dir = get_bundled_djvu_dir()
    dll_path = dll_dir / "libdjvulibre-21.dll"
    if not dll_path.exists():
        raise RuntimeError(tr("Не найдена встроенная библиотека DjVu: {path}", path=dll_path))

    if hasattr(os, "add_dll_directory"):
        _DLL_DIR_HANDLE = os.add_dll_directory(str(dll_dir))

    lib = ctypes.CDLL(str(dll_path))

    # Context & message loop
    lib.ddjvu_context_create.argtypes = [ctypes.c_char_p]
    lib.ddjvu_context_create.restype = ctypes.c_void_p
    lib.ddjvu_context_release.argtypes = [ctypes.c_void_p]
    lib.ddjvu_context_release.restype = None
    lib.ddjvu_message_wait.argtypes = [ctypes.c_void_p]
    lib.ddjvu_message_wait.restype = ctypes.c_void_p
    lib.ddjvu_message_peek.argtypes = [ctypes.c_void_p]
    lib.ddjvu_message_peek.restype = ctypes.c_void_p
    lib.ddjvu_message_pop.argtypes = [ctypes.c_void_p]
    lib.ddjvu_message_pop.restype = None

    # Jobs
    lib.ddjvu_document_job.argtypes = [ctypes.c_void_p]
    lib.ddjvu_document_job.restype = ctypes.c_void_p
    lib.ddjvu_page_job.argtypes = [ctypes.c_void_p]
    lib.ddjvu_page_job.restype = ctypes.c_void_p
    lib.ddjvu_job_status.argtypes = [ctypes.c_void_p]
    lib.ddjvu_job_status.restype = ctypes.c_int
    lib.ddjvu_job_release.argtypes = [ctypes.c_void_p]
    lib.ddjvu_job_release.restype = None
    lib.ddjvu_job_stop.argtypes = [ctypes.c_void_p]
    lib.ddjvu_job_stop.restype = None

    # Document
    lib.ddjvu_document_create.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.ddjvu_document_create.restype = ctypes.c_void_p
    lib.ddjvu_stream_write.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_ulong]
    lib.ddjvu_stream_write.restype = None
    lib.ddjvu_stream_close.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.ddjvu_stream_close.restype = None
    lib.ddjvu_document_get_type.argtypes = [ctypes.c_void_p]
    lib.ddjvu_document_get_type.restype = ctypes.c_int
    lib.ddjvu_document_create_by_filename_utf8.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.ddjvu_document_create_by_filename_utf8.restype = ctypes.c_void_p
    lib.ddjvu_document_get_pagenum.argtypes = [ctypes.c_void_p]
    lib.ddjvu_document_get_pagenum.restype = ctypes.c_int
    lib.ddjvu_document_get_pageinfo_imp.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_DDjVuPageInfo), ctypes.c_uint,
    ]
    lib.ddjvu_document_get_pageinfo_imp.restype = ctypes.c_int
    lib.ddjvu_document_get_filenum.argtypes = [ctypes.c_void_p]
    lib.ddjvu_document_get_filenum.restype = ctypes.c_int
    lib.ddjvu_document_get_fileinfo_imp.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_DDjVuFileInfo), ctypes.c_uint,
    ]
    lib.ddjvu_document_get_fileinfo_imp.restype = ctypes.c_int
    lib.ddjvu_document_get_outline.argtypes = [ctypes.c_void_p]
    lib.ddjvu_document_get_outline.restype = ctypes.c_void_p
    lib.ddjvu_document_get_pagetext.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
    lib.ddjvu_document_get_pagetext.restype = ctypes.c_void_p
    lib.ddjvu_document_get_anno.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.ddjvu_document_get_anno.restype = ctypes.c_void_p
    lib.ddjvu_miniexp_release.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.ddjvu_miniexp_release.restype = None

    # Page & Render
    lib.ddjvu_page_create_by_pageno.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.ddjvu_page_create_by_pageno.restype = ctypes.c_void_p
    lib.ddjvu_page_get_width.argtypes = [ctypes.c_void_p]
    lib.ddjvu_page_get_width.restype = ctypes.c_int
    lib.ddjvu_page_get_height.argtypes = [ctypes.c_void_p]
    lib.ddjvu_page_get_height.restype = ctypes.c_int
    lib.ddjvu_page_get_resolution.argtypes = [ctypes.c_void_p]
    lib.ddjvu_page_get_resolution.restype = ctypes.c_int
    lib.ddjvu_page_render.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(_DDjVuRect),
        ctypes.POINTER(_DDjVuRect),
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    lib.ddjvu_page_render.restype = ctypes.c_int

    # Pixel formats
    lib.ddjvu_format_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    lib.ddjvu_format_create.restype = ctypes.c_void_p
    lib.ddjvu_format_set_row_order.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.ddjvu_format_set_row_order.restype = None
    lib.ddjvu_format_set_y_direction.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.ddjvu_format_set_y_direction.restype = None
    lib.ddjvu_format_release.argtypes = [ctypes.c_void_p]
    lib.ddjvu_format_release.restype = None

    # miniexp serialization (safe, zero pointer bit-hacking)
    lib.miniexp_pname.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.miniexp_pname.restype = ctypes.c_void_p
    lib.miniexp_to_str.argtypes = [ctypes.c_void_p]
    lib.miniexp_to_str.restype = ctypes.c_char_p

    _LIB_SINGLETON = lib
    return lib


# ── Safe S-Expression Parser for DjVu Outlines, Metadata, and OCR Text ────────

def _decode_djvu_escaped_str(raw_bytes: bytes) -> str:
    """Decode DjVu S-expression string escapes (\\n, \\", \\ooo octal UTF-8 bytes)."""
    out = bytearray()
    i = 0
    n = len(raw_bytes)
    while i < n:
        b = raw_bytes[i]
        if b == 0x5C and i + 1 < n:  # backslash
            nxt = raw_bytes[i + 1]
            if 0x30 <= nxt <= 0x37:  # octal escape \ooo
                j = i + 1
                while j < n and j < i + 4 and 0x30 <= raw_bytes[j] <= 0x37:
                    j += 1
                out.append(int(raw_bytes[i + 1 : j], 8) & 0xFF)
                i = j
                continue
            esc_map = {
                ord("n"): 10, ord("r"): 13, ord("t"): 9,
                ord("b"): 8, ord("f"): 12, ord('"'): 34, ord("\\"): 92,
            }
            if nxt in esc_map:
                out.append(esc_map[nxt])
                i += 2
                continue
            out.append(nxt)
            i += 2
        else:
            out.append(b)
            i += 1
    return out.decode("utf-8", errors="replace")


def parse_sexpr(raw: bytes) -> Any:
    """Parse DjVuLibre miniexp_pname output bytes into nested Python lists/strings/ints."""
    tokens: list[Any] = []
    i = 0
    n = len(raw)

    while i < n:
        c = raw[i]
        if c in (32, 9, 10, 13):
            i += 1
        elif c == 40:  # '('
            tokens.append("(")
            i += 1
        elif c == 41:  # ')'
            tokens.append(")")
            i += 1
        elif c == 34:  # '"'
            i += 1
            start = i
            while i < n:
                if raw[i] == 92:  # backslash
                    i += 2
                    continue
                if raw[i] == 34:
                    break
                i += 1
            tokens.append(("STR", _decode_djvu_escaped_str(raw[start:i])))
            i += 1
        else:
            start = i
            while i < n and raw[i] not in (32, 9, 10, 13, 40, 41):
                i += 1
            atom = raw[start:i].decode("utf-8", errors="replace")
            try:
                tokens.append(int(atom))
            except ValueError:
                tokens.append(("SYM", atom))

    pos = [0]

    def read_expr() -> Any:
        if pos[0] >= len(tokens):
            return None
        tok = tokens[pos[0]]
        pos[0] += 1
        if tok == "(":
            lst = []
            while pos[0] < len(tokens) and tokens[pos[0]] != ")":
                lst.append(read_expr())
            if pos[0] < len(tokens) and tokens[pos[0]] == ")":
                pos[0] += 1
            return lst
        if isinstance(tok, tuple):
            return tok[1]
        return tok

    return read_expr()


class DjVuDocument:
    """
    Fast, out-of-the-box native DjVu document reader using bundled libdjvulibre-21.dll.
    Supports instant HiDPI page rendering, auto margin crop, native TOC, and OCR text layer.
    """

    def __init__(self, file_path: str | Path) -> None:
        self.file_path = Path(file_path).resolve()
        self._lib = load_djvulibre()

        self._ctx = self._lib.ddjvu_context_create(b"readerasmus")
        if not self._ctx:
            raise RuntimeError(tr("Не удалось создать контекст DjVuLibre"))

        self._fmt_rgb = self._lib.ddjvu_format_create(DDJVU_FORMAT_RGB24, 0, None)
        self._fmt_gray = self._lib.ddjvu_format_create(DDJVU_FORMAT_GREY8, 0, None)
        if not self._fmt_rgb or not self._fmt_gray:
            self.close()
            raise RuntimeError(tr("Не удалось инициализировать форматы пикселей DjVuLibre"))
        self._lib.ddjvu_format_set_row_order(self._fmt_rgb, 1)
        self._lib.ddjvu_format_set_y_direction(self._fmt_rgb, 1)
        self._lib.ddjvu_format_set_row_order(self._fmt_gray, 1)
        self._lib.ddjvu_format_set_y_direction(self._fmt_gray, 1)

        # Stream-load into libdjvulibre to avoid DataPool::OpenFiles holding permanent OS file locks on Windows
        self._doc = self._lib.ddjvu_document_create(self._ctx, None, 1)
        if not self._doc:
            self.close()
            raise RuntimeError(tr("Не удалось открыть DjVu файл: {name}", name=self.file_path.name))

        with self.file_path.open("rb") as fh:
            while True:
                chunk = fh.read(4 * 1024 * 1024)
                if not chunk:
                    break
                self._lib.ddjvu_stream_write(self._doc, 0, chunk, len(chunk))
        self._lib.ddjvu_stream_close(self._doc, 0, 0)

        self._wait_job(self._lib.ddjvu_document_job(self._doc), timeout_s=15.0)
        doc_type = self._lib.ddjvu_document_get_type(self._doc)
        if doc_type in (DDJVU_DOCTYPE_INDIRECT, DDJVU_DOCTYPE_OLD_INDEXED):
            job = self._lib.ddjvu_document_job(self._doc)
            self._lib.ddjvu_job_stop(job)
            self._lib.ddjvu_job_release(job)
            path_utf8 = str(self.file_path).encode("utf-8")
            self._doc = self._lib.ddjvu_document_create_by_filename_utf8(self._ctx, path_utf8, 1)
            if not self._doc:
                self.close()
                raise RuntimeError(tr("Не удалось открыть DjVu файл: {name}", name=self.file_path.name))
            self._wait_job(self._lib.ddjvu_document_job(self._doc), timeout_s=15.0)

        status = self._lib.ddjvu_job_status(self._lib.ddjvu_document_job(self._doc))
        if status >= DDJVU_JOB_FAILED:
            self.close()
            raise RuntimeError(tr("Повреждённый или неподдерживаемый DjVu файл: {name}", name=self.file_path.name))

        self._page_count = max(0, int(self._lib.ddjvu_document_get_pagenum(self._doc)))
        self._page_info_cache: dict[int, tuple[int, int, int]] = {}  # page_idx -> (w_px, h_px, dpi)
        self._crop_cache: dict[int, tuple[float, float, float, float]] = {}  # normalized (nx0, ny0, nx1, ny1)
        self._words_cache: OrderedDict[int, list[tuple[float, float, float, float, str]]] = OrderedDict()
        self._toc_cache: list[TocItem] | None = None

    def _drain_messages(self) -> None:
        while self._lib.ddjvu_message_peek(self._ctx):
            self._lib.ddjvu_message_pop(self._ctx)

    def _wait_job(self, job: int, timeout_s: float = 10.0) -> int:
        deadline = time.monotonic() + timeout_s
        while True:
            st = int(self._lib.ddjvu_job_status(job))
            if st >= DDJVU_JOB_OK:
                self._drain_messages()
                return st
            if time.monotonic() >= deadline:
                return st
            if self._lib.ddjvu_message_peek(self._ctx):
                self._drain_messages()
            else:
                time.sleep(0.005)

    def _wait_miniexp(self, getter, timeout_s: float = 2.0, idle_timeout_s: float = 0.35) -> bytes | None:
        """Poll a ddjvu miniexp getter non-blockingly so deadline & idle_timeout never deadlock."""
        now = time.monotonic()
        deadline = now + timeout_s
        last_activity = now
        while True:
            expr = getter()
            if not expr or expr == MINIEXP_NIL:
                return None
            if expr != MINIEXP_DUMMY:
                try:
                    p = self._lib.miniexp_pname(expr, 0)
                    raw = self._lib.miniexp_to_str(p) if p else None
                    return bytes(raw) if raw else None
                finally:
                    self._lib.ddjvu_miniexp_release(self._doc, expr)
            now = time.monotonic()
            if now >= deadline:
                return None
            if self._lib.ddjvu_message_peek(self._ctx):
                self._drain_messages()
                last_activity = now
            else:
                if (now - last_activity) >= idle_timeout_s:
                    return None
                time.sleep(0.005)

    @property
    def page_count(self) -> int:
        return self._page_count

    def _get_page_pixel_info(self, page_idx: int) -> tuple[int, int, int]:
        if page_idx in self._page_info_cache:
            return self._page_info_cache[page_idx]

        info = _DDjVuPageInfo()
        deadline = time.monotonic() + 5.0
        while True:
            st = int(
                self._lib.ddjvu_document_get_pageinfo_imp(
                    self._doc, page_idx, ctypes.byref(info), ctypes.sizeof(info)
                )
            )
            if st >= DDJVU_JOB_OK or time.monotonic() >= deadline:
                break
            if self._lib.ddjvu_message_peek(self._ctx):
                self._drain_messages()
            else:
                time.sleep(0.005)

        w = max(1, info.width)
        h = max(1, info.height)
        dpi = info.dpi if info.dpi > 20 else 300
        self._page_info_cache[page_idx] = (w, h, dpi)
        return w, h, dpi

    def _decode_page(self, page_idx: int) -> int:
        page = self._lib.ddjvu_page_create_by_pageno(self._doc, page_idx)
        if not page:
            raise RuntimeError(tr("Не удалось открыть страницу {page}", page=page_idx + 1))
        self._wait_job(self._lib.ddjvu_page_job(page), timeout_s=15.0)
        return page

    def _release_page(self, page: int) -> None:
        if page:
            self._lib.ddjvu_job_release(self._lib.ddjvu_page_job(page))

    def _get_crop_norm(self, page_idx: int) -> tuple[float, float, float, float]:
        """Compute normalized tight content bounding box (nx0, ny0, nx1, ny1) for auto margin crop."""
        if page_idx in self._crop_cache:
            return self._crop_cache[page_idx]

        pw, ph, _ = self._get_page_pixel_info(page_idx)
        # Render fast low-res grayscale thumbnail (~240px wide) to detect margins
        tw = min(240, max(64, pw // 6))
        th = max(64, int(round(tw * (ph / float(pw)))))

        page = self._decode_page(page_idx)
        try:
            prect = _DDjVuRect(0, 0, tw, th)
            rrect = _DDjVuRect(0, 0, tw, th)
            buf = np.full((th, tw), 255, dtype=np.uint8)
            ok = self._lib.ddjvu_page_render(
                page,
                DDJVU_RENDER_COLOR,
                ctypes.byref(prect),
                ctypes.byref(rrect),
                self._fmt_gray,
                tw,
                buf.ctypes.data,
            )
            if not ok:
                res = (0.0, 0.0, 1.0, 1.0)
            else:
                ys, xs = np.where(buf < 242)
                if len(xs) < 12 or len(ys) < 12:
                    res = (0.0, 0.0, 1.0, 1.0)
                else:
                    pad_x = 0.02
                    pad_y = 0.015
                    nx0 = max(0.0, float(xs.min()) / tw - pad_x)
                    ny0 = max(0.0, float(ys.min()) / th - pad_y)
                    nx1 = min(1.0, float(xs.max() + 1) / tw + pad_x)
                    ny1 = min(1.0, float(ys.max() + 1) / th + pad_y)
                    if (nx1 - nx0) < 0.25 or (ny1 - ny0) < 0.2:
                        res = (0.0, 0.0, 1.0, 1.0)
                    else:
                        res = (nx0, ny0, nx1, ny1)
        finally:
            self._release_page(page)

        self._crop_cache[page_idx] = res
        return res

    def get_page_size_pt(self, page_idx: int, crop_margins: bool = False) -> tuple[float, float]:
        """Return page dimensions in 72-dpi points (matching PyMuPDF conventions)."""
        if page_idx < 0 or page_idx >= self._page_count:
            return (600.0, 800.0)
        pw, ph, dpi = self._get_page_pixel_info(page_idx)
        w_pt = pw * 72.0 / float(dpi)
        h_pt = ph * 72.0 / float(dpi)
        if crop_margins:
            nx0, ny0, nx1, ny1 = self._get_crop_norm(page_idx)
            w_pt *= (nx1 - nx0)
            h_pt *= (ny1 - ny0)
        return (max(1.0, w_pt), max(1.0, h_pt))

    def render_page_rgb(
        self,
        page_idx: int,
        target_width_px: int,
        target_height_px: int,
        crop_margins: bool = False,
    ) -> np.ndarray:
        """Render DjVu page directly into an RGB uint8 numpy array at exact HiDPI resolution."""
        w_px = max(16, int(target_width_px))
        h_px = max(16, int(target_height_px))

        if crop_margins:
            nx0, ny0, nx1, ny1 = self._get_crop_norm(page_idx)
            full_w = max(w_px, int(round(w_px / max(0.1, nx1 - nx0))))
            full_h = max(h_px, int(round(h_px / max(0.1, ny1 - ny0))))
            rx = min(max(0, int(round(nx0 * full_w))), max(0, full_w - w_px))
            ry = min(max(0, int(round(ny0 * full_h))), max(0, full_h - h_px))
        else:
            full_w, full_h = w_px, h_px
            rx, ry = 0, 0

        page = self._decode_page(page_idx)
        try:
            prect = _DDjVuRect(0, 0, full_w, full_h)
            rrect = _DDjVuRect(rx, ry, w_px, h_px)
            buf = np.full((h_px, w_px, 3), 255, dtype=np.uint8)
            self._lib.ddjvu_page_render(
                page,
                DDJVU_RENDER_COLOR,
                ctypes.byref(prect),
                ctypes.byref(rrect),
                self._fmt_rgb,
                w_px * 3,
                buf.ctypes.data,
            )
            return buf
        finally:
            self._release_page(page)

    # ── Native Table of Contents (Outline) ────────────────────────────────────

    def _build_file_id_map(self) -> dict[str, int]:
        mapping: dict[str, int] = {}
        fnum = int(self._lib.ddjvu_document_get_filenum(self._doc))
        finfo = _DDjVuFileInfo()
        for i in range(max(0, fnum)):
            st = int(
                self._lib.ddjvu_document_get_fileinfo_imp(
                    self._doc, i, ctypes.byref(finfo), ctypes.sizeof(finfo)
                )
            )
            if st >= DDJVU_JOB_OK and finfo.pageno >= 0:
                if finfo.id:
                    mapping[finfo.id.decode("utf-8", errors="ignore")] = int(finfo.pageno)
                if finfo.name:
                    mapping[finfo.name.decode("utf-8", errors="ignore")] = int(finfo.pageno)
        return mapping

    def get_toc(self) -> list[TocItem]:
        if self._toc_cache is not None:
            return self._toc_cache

        items: list[TocItem] = []
        raw = self._wait_miniexp(lambda: self._lib.ddjvu_document_get_outline(self._doc))
        if raw:
            parsed = parse_sexpr(raw)
            if isinstance(parsed, list) and parsed and parsed[0] == "bookmarks":
                id_map = self._build_file_id_map()

                def resolve_page(url: str) -> int:
                    if not isinstance(url, str):
                        return 0
                    ref = url.lstrip("#").strip()
                    if ref.isdigit():
                        return max(0, min(self._page_count - 1, int(ref) - 1))
                    if ref in id_map:
                        return max(0, min(self._page_count - 1, id_map[ref]))
                    return 0

                def walk(nodes: list[Any], level: int) -> None:
                    for node in nodes:
                        if not isinstance(node, list) or len(node) < 2:
                            continue
                        title = str(node[0]).strip()
                        url = str(node[1]) if len(node) >= 2 else ""
                        if title:
                            items.append(TocItem(level=level, title=title, page=resolve_page(url)))
                        if len(node) > 2:
                            walk(node[2:], level + 1)

                walk(parsed[1:], 1)

        self._toc_cache = items
        return items

    # ── Native Metadata (Title / Author from DjVu Annotations) ────────────────

    def get_metadata(self) -> dict[str, str]:
        meta: dict[str, str] = {}
        raw = self._wait_miniexp(lambda: self._lib.ddjvu_document_get_anno(self._doc, 1), timeout_s=2.0)
        if not raw:
            return meta
        parsed = parse_sexpr(raw)
        if not isinstance(parsed, list):
            return meta

        def scan(node: Any) -> None:
            if not isinstance(node, list) or not node:
                return
            if node[0] == "metadata":
                for pair in node[1:]:
                    if isinstance(pair, list) and len(pair) >= 2:
                        k = str(pair[0]).lower()
                        v = str(pair[1]).strip()
                        if v:
                            meta[k] = v
            else:
                for sub in node:
                    scan(sub)

        scan(parsed)
        return meta

    # ── Native OCR Text Layer (Word Selection & Full-Text Search) ─────────────

    def _get_raw_page_words(self, page_idx: int) -> list[tuple[float, float, float, float, str]]:
        """Extract normalized top-left [0..1] word boxes from DjVu embedded OCR text."""
        if page_idx in self._words_cache:
            self._words_cache.move_to_end(page_idx)
            return self._words_cache[page_idx]

        raw = self._wait_miniexp(
            lambda: self._lib.ddjvu_document_get_pagetext(self._doc, page_idx, b"word"),
            timeout_s=3.0,
            idle_timeout_s=0.06,
        )
        words: list[tuple[float, float, float, float, str]] = []
        if raw:
            parsed = parse_sexpr(raw)
            pw, ph, _ = self._get_page_pixel_info(page_idx)
            fw, fh = float(max(1, pw)), float(max(1, ph))

            def walk_text(node: Any) -> None:
                if not isinstance(node, list) or len(node) < 6:
                    return
                kind = node[0]
                if kind == "word" and isinstance(node[5], str):
                    try:
                        x0, y0, x1, y1 = int(node[1]), int(node[2]), int(node[3]), int(node[4])
                        txt = node[5].strip()
                        if txt:
                            # DjVu text coordinates have origin at bottom-left; flip Y to top-left
                            nx0 = max(0.0, min(1.0, x0 / fw))
                            nx1 = max(0.0, min(1.0, x1 / fw))
                            ny0 = max(0.0, min(1.0, 1.0 - (y1 / fh)))
                            ny1 = max(0.0, min(1.0, 1.0 - (y0 / fh)))
                            if nx1 > nx0 and ny1 > ny0:
                                words.append((nx0, ny0, nx1, ny1, txt))
                    except Exception:
                        pass
                else:
                    for child in node[5:]:
                        walk_text(child)

            walk_text(parsed)

        self._words_cache[page_idx] = words
        while len(self._words_cache) > 20:
            self._words_cache.popitem(last=False)
        return words

    def get_page_words(
        self,
        page_idx: int,
        crop_margins: bool = False,
    ) -> list[tuple[float, float, float, float, str]]:
        raw_words = self._get_raw_page_words(page_idx)
        if not crop_margins or not raw_words:
            return raw_words

        cx0, cy0, cx1, cy1 = self._get_crop_norm(page_idx)
        cw = max(0.05, cx1 - cx0)
        ch = max(0.05, cy1 - cy0)
        out: list[tuple[float, float, float, float, str]] = []
        for x0, y0, x1, y1, txt in raw_words:
            nx0 = max(0.0, min(1.0, (x0 - cx0) / cw))
            ny0 = max(0.0, min(1.0, (y0 - cy0) / ch))
            nx1 = max(0.0, min(1.0, (x1 - cx0) / cw))
            ny1 = max(0.0, min(1.0, (y1 - cy0) / ch))
            if nx1 > nx0 and ny1 > ny0:
                out.append((nx0, ny0, nx1, ny1, txt))
        return out

    def search(self, query: str, crop_margins: bool = False, max_results: int = 250) -> list[SearchMatch]:
        q = query.strip()
        if not q:
            return []
        q_tokens = [t.lower() for t in re.split(r"\s+", q) if t]
        if not q_tokens:
            return []

        matches: list[SearchMatch] = []
        for p in range(self._page_count):
            if len(matches) >= max_results:
                break
            words = self.get_page_words(p, crop_margins=crop_margins)
            if not words:
                continue

            lower_words = [w[4].lower() for w in words]
            hit_rects: list[tuple[float, float, float, float]] = []
            first_hit_idx = -1

            if len(q_tokens) == 1:
                needle = q_tokens[0]
                for idx, lw in enumerate(lower_words):
                    if needle in lw:
                        if first_hit_idx < 0:
                            first_hit_idx = idx
                        hit_rects.append(words[idx][:4])
            else:
                k = len(q_tokens)
                for idx in range(len(lower_words) - k + 1):
                    if all(q_tokens[j] in lower_words[idx + j] for j in range(k)):
                        if first_hit_idx < 0:
                            first_hit_idx = idx
                        for j in range(k):
                            hit_rects.append(words[idx + j][:4])

            if hit_rects:
                s_lo = max(0, first_hit_idx - 6)
                s_hi = min(len(words), first_hit_idx + len(q_tokens) + 10)
                snippet = (
                    ("…" if s_lo > 0 else "")
                    + " ".join(w[4] for w in words[s_lo:s_hi])
                    + ("…" if s_hi < len(words) else "")
                )
                matches.append(SearchMatch(page=p, snippet=snippet, rects=hit_rects))

        return matches

    def close(self) -> None:
        if getattr(self, "_doc", None):
            job = self._lib.ddjvu_document_job(self._doc)
            self._lib.ddjvu_job_stop(job)
            self._lib.ddjvu_job_release(job)
            self._doc = None
        if getattr(self, "_fmt_rgb", None):
            self._lib.ddjvu_format_release(self._fmt_rgb)
            self._fmt_rgb = None
        if getattr(self, "_fmt_gray", None):
            self._lib.ddjvu_format_release(self._fmt_gray)
            self._fmt_gray = None
        if getattr(self, "_ctx", None):
            self._lib.ddjvu_context_release(self._ctx)
            self._ctx = None
        self._page_info_cache.clear()
        self._crop_cache.clear()
        self._words_cache.clear()
        self._toc_cache = None
