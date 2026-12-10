"""Native DJVU Editor: bake markup, manage pages, edit TOC & OCR layer using bundled DjVuLibre tools."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

from app.editor.annotations import PageAnnotationStore, make_note_sheet_pil, render_annotations_to_pil
from app.engine.djvu_engine import DjVuDocument, get_bundled_djvu_dir
from app.i18n import tr
from app.models import TocItem


def _run_djvu_tool(tool_name: str, args: list[str], cwd: Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    bin_dir = get_bundled_djvu_dir()
    exe = bin_dir / tool_name
    if not exe.exists():
        raise RuntimeError(tr("Не найден встроенный инструмент {tool} в {dir}", tool=tool_name, dir=bin_dir))

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir};{env.get('PATH', '')}"
    kwargs: dict = {
        "capture_output": True,
        "env": env,
        "timeout": timeout,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    res = subprocess.run([str(exe), *args], **kwargs)
    if res.returncode != 0:
        raw_err = res.stderr.decode("utf-8", errors="ignore") or res.stdout.decode("utf-8", errors="ignore")
        err = raw_err.strip()
        lines = err.splitlines()
        if len(lines) > 14 or len(err) > 900:
            err = "\n".join(lines[:14])[:900].rstrip() + "\n" + tr("... (сообщение сокращено)")
        raise RuntimeError(tr("{tool} завершился с ошибкой ({code}): {err}", tool=tool_name, code=res.returncode, err=err))
    return res


def djvu_escape_str(text: str) -> str:
    """Escape string for djvused S-expressions using UTF-8 octal \\ooo escapes for Cyrillic."""
    out: list[str] = []
    for b in text.encode("utf-8"):
        if b == 0x5C:  # \
            out.append("\\\\")
        elif b == 0x22:  # "
            out.append('\\"')
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x0D:
            out.append("\\r")
        elif b == 0x09:
            out.append("\\t")
        elif 0x20 <= b <= 0x7E:
            out.append(chr(b))
        else:
            out.append(f"\\{b:03o}")
    return "".join(out)


def _encode_pil_to_djvu(pil_img: Image.Image, out_djvu: Path, dpi: int = 150, work_dir: Path | None = None) -> None:
    tmp_ppm = (work_dir or out_djvu.parent) / f"{out_djvu.stem}.ppm"
    pil_img.convert("RGB").save(tmp_ppm, format="PPM")
    _run_djvu_tool("c44.exe", ["-dpi", str(max(72, min(600, dpi))), str(tmp_ppm), str(out_djvu)])


def _batch_save_djvu_pages_with(ascii_djvu: Path, items: list[tuple[int, str]], work_dir: Path) -> None:
    """Export self-contained DJVU pages (embedding shared INCL chunks like *.djbz) in one djvused pass."""
    if not items:
        return
    cmds: list[str] = []
    for src_idx, out_name in items:
        cmds.append(f"select {int(src_idx) + 1}")
        cmds.append(f"save-page-with {out_name}")
    script = work_dir / f"extract_{os.getpid()}_{abs(hash(str(ascii_djvu))) % 100000}.dsed"
    script.write_text("\n".join(cmds) + "\n", encoding="utf-8")
    try:
        _run_djvu_tool("djvused.exe", ["-f", str(script), str(ascii_djvu)], cwd=work_dir, timeout=600)
    finally:
        script.unlink(missing_ok=True)


def _assemble_djvu_pages(page_files: list[Path], out_djvu: Path) -> None:
    if not page_files:
        raise ValueError(tr("Нельзя сохранить документ без страниц"))
    if len(page_files) == 1:
        shutil.copy2(page_files[0], out_djvu)
        return

    base_dir = page_files[0].parent
    same_dir = all(p.parent == base_dir for p in page_files)
    cwd = base_dir if same_dir else None
    names = [p.name if same_dir else str(p) for p in page_files]

    batch_size = 200
    first_batch = names[:batch_size]
    _run_djvu_tool("djvm.exe", ["-c", str(out_djvu), *first_batch], cwd=cwd, timeout=600)

    for b_idx, start in enumerate(range(batch_size, len(names), batch_size)):
        batch = names[start : start + batch_size]
        if len(batch) == 1:
            _run_djvu_tool("djvm.exe", ["-i", str(out_djvu), batch[0]], cwd=cwd, timeout=600)
        else:
            chunk_path = base_dir / f".djvm_chunk_{b_idx}.djvu"
            try:
                _run_djvu_tool("djvm.exe", ["-c", str(chunk_path), *batch], cwd=cwd, timeout=600)
                _run_djvu_tool("djvm.exe", ["-i", str(out_djvu), str(chunk_path)], cwd=cwd, timeout=600)
            finally:
                chunk_path.unlink(missing_ok=True)


def _export_djvu_global_meta_and_outline(ascii_src: Path, work_dir: Path) -> tuple[str, str]:
    """Extract raw djvused metadata & outline strings (empty if absent)."""
    res_meta = _run_djvu_tool("djvused.exe", [str(ascii_src), "-e", "select; print-meta"])
    meta_txt = res_meta.stdout.decode("utf-8", errors="ignore").strip()

    res_out = _run_djvu_tool("djvused.exe", [str(ascii_src), "-e", "select; print-outline"])
    outline_txt = res_out.stdout.decode("utf-8", errors="ignore").strip()
    return meta_txt, outline_txt


def _apply_raw_meta_and_outline(ascii_dst: Path, meta_txt: str, outline_txt: str, work_dir: Path) -> None:
    parts: list[str] = ["select"]
    if meta_txt:
        parts.append(f"set-meta\n{meta_txt}\n.")
    if outline_txt and outline_txt.startswith("(bookmarks"):
        parts.append(f"set-outline\n{outline_txt}\n.")
    if len(parts) <= 1:
        return
    parts.append("save")
    script = work_dir / "restore_meta.dsed"
    script.write_text("\n".join(parts) + "\n", encoding="utf-8")
    _run_djvu_tool("djvused.exe", ["-f", str(script), str(ascii_dst)])


def save_djvu_with_annotations(src_path: Path, dst_path: Path, store: PageAnnotationStore) -> None:
    """
    Bake visual annotations onto modified DjVu pages while keeping unmodified pages lossless,
    preserving per-page OCR text layers, outline bookmarks, and metadata.
    """
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    modified = set(store.modified_pages())

    with tempfile.TemporaryDirectory(prefix="djvu_edit_", ignore_cleanup_errors=True) as td:
        work = Path(td)
        # Always operate on ASCII paths inside TemporaryDirectory for maximum Windows CLI reliability
        ascii_src = work / "src.djvu"
        shutil.copy2(src, ascii_src)

        meta_txt, outline_txt = _export_djvu_global_meta_and_outline(ascii_src, work)

        doc = DjVuDocument(ascii_src)
        try:
            n_pages = doc.page_count
            page_files: list[Path] = []
            untouched_items: list[tuple[int, str]] = []
            preserved_ocr: dict[int, str] = {}

            for i in range(n_pages):
                p_out = work / f"page_{i:04d}.djvu"
                if i not in modified:
                    untouched_items.append((i, p_out.name))
                else:
                    # Save original OCR text layer before re-encoding page image
                    txt_res = _run_djvu_tool("djvused.exe", [str(ascii_src), "-e", f"select {i + 1}; print-txt"])
                    raw_txt = txt_res.stdout.decode("utf-8", errors="ignore").strip()
                    if raw_txt:
                        preserved_ocr[i] = raw_txt

                    pw_px, ph_px, dpi = doc._get_page_pixel_info(i)
                    # Cap extreme ultra-huge scans cleanly while keeping high print crispness
                    scale = min(1.0, 2600.0 / max(1, pw_px))
                    rw = max(100, int(round(pw_px * scale)))
                    rh = max(100, int(round(ph_px * scale)))
                    rgb = doc.render_page_rgb(i, rw, rh, crop_margins=False)
                    pil_img = Image.fromarray(rgb, mode="RGB")
                    annotated = render_annotations_to_pil(pil_img, store.get_page(i))
                    _encode_pil_to_djvu(annotated, p_out, dpi=max(72, int(round(dpi * scale))), work_dir=work)
                page_files.append(p_out)
        finally:
            doc.close()

        _batch_save_djvu_pages_with(ascii_src, untouched_items, work)

        ascii_out = work / "out.djvu"
        _assemble_djvu_pages(page_files, ascii_out)
        _apply_raw_meta_and_outline(ascii_out, meta_txt, outline_txt, work)

        # Re-inject preserved OCR layers on modified pages
        if preserved_ocr:
            ocr_cmds: list[str] = []
            for idx, raw_txt in preserved_ocr.items():
                ocr_cmds.append(f"select {idx + 1}")
                ocr_cmds.append(f"set-txt\n{raw_txt}\n.")
            ocr_cmds.append("save")
            ocr_script = work / "restore_ocr.dsed"
            ocr_script.write_text("\n".join(ocr_cmds) + "\n", encoding="utf-8")
            _run_djvu_tool("djvused.exe", ["-f", str(ocr_script), str(ascii_out)])

        fd, tmp_dst = tempfile.mkstemp(prefix=".tmp_djvu_", suffix=".djvu", dir=str(dst.parent))
        os.close(fd)
        shutil.copy2(ascii_out, tmp_dst)
        os.replace(tmp_dst, str(dst))


def apply_djvu_page_plan(src_path: Path, dst_path: Path, page_ops: list[dict]) -> None:
    """
    Rebuild a DJVU document according to page_ops:
      - {"kind": "source", "src_idx": int, "rotation": int}
      - {"kind": "note", "style": "blank"|"lined"|"grid", "w": float, "h": float}
      - {"kind": "image", "image_path": str}
      - {"kind": "external_djvu", "file_path": str, "src_idx": int}
    """
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="djvu_plan_", ignore_cleanup_errors=True) as td:
        work = Path(td)
        ascii_src = work / "src.djvu"
        shutil.copy2(src, ascii_src)
        meta_txt, _ = _export_djvu_global_meta_and_outline(ascii_src, work)

        src_doc: DjVuDocument | None = None
        ext_copies: dict[str, Path] = {}
        src_batch: list[tuple[int, str]] = []
        ext_batches: dict[Path, list[tuple[int, str]]] = {}
        candidate_files: list[Path] = []
        try:
            for out_idx, op in enumerate(page_ops):
                kind = op.get("kind")
                p_out = work / f"p_{out_idx:04d}.djvu"

                if kind == "source":
                    s_idx = int(op["src_idx"])
                    rot = int(op.get("rotation", 0)) % 360
                    if rot == 0:
                        src_batch.append((s_idx, p_out.name))
                    else:
                        if src_doc is None:
                            src_doc = DjVuDocument(ascii_src)
                        pw_px, ph_px, dpi = src_doc._get_page_pixel_info(s_idx)
                        scale = min(1.0, 2400.0 / max(1, pw_px))
                        rgb = src_doc.render_page_rgb(s_idx, max(100, int(pw_px * scale)), max(100, int(ph_px * scale)))
                        pil_img = Image.fromarray(rgb, mode="RGB").rotate(-rot, expand=True)
                        _encode_pil_to_djvu(pil_img, p_out, dpi=max(72, int(round(dpi * scale))), work_dir=work)
                    candidate_files.append(p_out)

                elif kind == "note":
                    sheet = make_note_sheet_pil(str(op.get("style", "lined")), width=1240, height=1754)
                    _encode_pil_to_djvu(sheet, p_out, dpi=150, work_dir=work)
                    candidate_files.append(p_out)

                elif kind == "image":
                    with Image.open(op["image_path"]) as im:
                        _encode_pil_to_djvu(im.convert("RGB"), p_out, dpi=150, work_dir=work)
                    candidate_files.append(p_out)

                elif kind == "external_djvu":
                    ext_path = str(Path(op["file_path"]).resolve())
                    if ext_path not in ext_copies:
                        cp = work / f"ext_{len(ext_copies)}.djvu"
                        shutil.copy2(ext_path, cp)
                        ext_copies[ext_path] = cp
                    ascii_ext = ext_copies[ext_path]
                    s_idx = int(op.get("src_idx", 0))
                    ext_batches.setdefault(ascii_ext, []).append((s_idx, p_out.name))
                    candidate_files.append(p_out)
        finally:
            if src_doc is not None:
                src_doc.close()

        _batch_save_djvu_pages_with(ascii_src, src_batch, work)
        for ascii_ext, ext_items in ext_batches.items():
            _batch_save_djvu_pages_with(ascii_ext, ext_items, work)
        page_files = [p for p in candidate_files if p.exists()]

        ascii_out = work / "out.djvu"
        _assemble_djvu_pages(page_files, ascii_out)
        _apply_raw_meta_and_outline(ascii_out, meta_txt, "", work)

        fd, tmp_dst = tempfile.mkstemp(prefix=".tmp_djvu_", suffix=".djvu", dir=str(dst.parent))
        os.close(fd)
        shutil.copy2(ascii_out, tmp_dst)
        os.replace(tmp_dst, str(dst))


def extract_djvu_pages(src_path: Path, dst_path: Path, page_indices: list[int]) -> None:
    ops = [{"kind": "source", "src_idx": i, "rotation": 0} for i in page_indices]
    apply_djvu_page_plan(src_path, dst_path, ops)


def _build_bookmarks_sexpr(toc_items: list[TocItem]) -> str:
    if not toc_items:
        return "(bookmarks)"

    # Build tree from flat (level, title, page) list
    root_children: list[dict] = []
    stack: list[tuple[int, dict]] = []
    for it in toc_items:
        node = {"title": it.title.strip() or tr("Раздел"), "page": max(1, int(it.page) + 1), "children": []}
        lvl = max(1, int(it.level))
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            root_children.append(node)
        stack.append((lvl, node))

    def fmt_node(n: dict, indent: int) -> str:
        pad = "  " * indent
        title_esc = djvu_escape_str(n["title"])
        if not n["children"]:
            return f'{pad}("{title_esc}" "#{n["page"]}")'
        inner = "\n".join(fmt_node(c, indent + 1) for c in n["children"])
        return f'{pad}("{title_esc}" "#{n["page"]}"\n{inner})'

    body = "\n".join(fmt_node(c, 1) for c in root_children)
    return f"(bookmarks\n{body}\n)"


def save_djvu_toc(src_path: Path, dst_path: Path, toc_items: list[TocItem]) -> None:
    """Write new outline bookmarks directly into a DjVu document."""
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    with tempfile.TemporaryDirectory(prefix="djvu_toc_", ignore_cleanup_errors=True) as td:
        work = Path(td)
        ascii_file = work / "doc.djvu"
        shutil.copy2(src, ascii_file)

        sexpr = _build_bookmarks_sexpr(toc_items)
        script = work / "set_toc.dsed"
        script.write_text(f"select\nset-outline\n{sexpr}\n.\nsave\n", encoding="utf-8")
        _run_djvu_tool("djvused.exe", ["-f", str(script), str(ascii_file)])

        fd, tmp_dst = tempfile.mkstemp(prefix=".tmp_djvu_", suffix=".djvu", dir=str(dst.parent))
        os.close(fd)
        shutil.copy2(ascii_file, tmp_dst)
        os.replace(tmp_dst, str(dst))


def get_djvu_page_plain_text(src_path: Path, page_idx: int) -> str:
    """Return human-editable lines of OCR text on a DjVu page."""
    doc = DjVuDocument(src_path)
    try:
        words = doc.get_page_words(page_idx, crop_margins=False)
        if not words:
            return ""
        # Reconstruct lines by Y coordinate clustering
        lines: list[list[tuple[float, str]]] = []
        last_y = -1.0
        for x0, y0, _x1, _y1, txt in words:
            if not lines or abs(y0 - last_y) > 0.015:
                lines.append([(x0, txt)])
                last_y = y0
            else:
                lines[-1].append((x0, txt))
        return "\n".join(" ".join(t for _, t in sorted(line, key=lambda p: p[0])) for line in lines)
    finally:
        doc.close()


def save_djvu_page_ocr_text(src_path: Path, dst_path: Path, page_idx: int, new_text: str) -> None:
    """Replace the searchable/selectable OCR text layer of page_idx in a DjVu file."""
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()

    with tempfile.TemporaryDirectory(prefix="djvu_ocr_", ignore_cleanup_errors=True) as td:
        work = Path(td)
        ascii_file = work / "doc.djvu"
        shutil.copy2(src, ascii_file)

        doc = DjVuDocument(ascii_file)
        try:
            pw, ph, _ = doc._get_page_pixel_info(page_idx)
        finally:
            doc.close()

        lines = [ln.strip() for ln in new_text.replace("\r\n", "\n").split("\n") if ln.strip()]
        if not lines:
            txt_sexpr = f"(page 0 0 {pw} {ph})"
        else:
            step_y = max(20, int(ph * 0.85 / max(1, len(lines))))
            line_blocks: list[str] = []
            for li, line in enumerate(lines):
                # DjVu bottom-left coordinate system: top line has highest Y
                y_top = max(20, int(ph * 0.92) - li * step_y)
                y_bot = max(5, y_top - int(step_y * 0.72))
                tokens = [t for t in re.split(r"\s+", line) if t]
                if not tokens:
                    continue
                total_chars = sum(len(t) for t in tokens) + max(0, len(tokens) - 1)
                usable_w = max(100, int(pw * 0.84))
                cur_x = int(pw * 0.08)
                word_sexprs: list[str] = []
                for tok in tokens:
                    w_w = max(12, int(usable_w * (len(tok) / max(1, total_chars))))
                    x1 = min(pw - 10, cur_x + w_w)
                    word_sexprs.append(f'    (word {cur_x} {y_bot} {x1} {y_top} "{djvu_escape_str(tok)}")')
                    cur_x = min(pw - 20, x1 + max(6, int(usable_w / max(1, total_chars))))
                line_blocks.append(f"  (line {int(pw * 0.08)} {y_bot} {min(pw - 10, cur_x)} {y_top}\n" + "\n".join(word_sexprs) + ")")
            txt_sexpr = f"(page 0 0 {pw} {ph}\n" + "\n".join(line_blocks) + "\n)"

        script = work / "set_ocr.dsed"
        script.write_text(f"select {page_idx + 1}\nset-txt\n{txt_sexpr}\n.\nsave\n", encoding="utf-8")
        _run_djvu_tool("djvused.exe", ["-f", str(script), str(ascii_file)])

        fd, tmp_dst = tempfile.mkstemp(prefix=".tmp_djvu_", suffix=".djvu", dir=str(dst.parent))
        os.close(fd)
        shutil.copy2(ascii_file, tmp_dst)
        os.replace(tmp_dst, str(dst))
