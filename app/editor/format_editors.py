"""Editable load/save support for DOCX, TXT, RTF, FB2/FB2.ZIP, EPUB, and CBZ page management."""

from __future__ import annotations

import html
import io
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from PIL import Image
from app.qt_compat.QtGui import QTextBlock, QTextDocument

from app.editor.annotations import make_note_sheet_pil
from app.i18n import tr

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


def _esc(text: str | None) -> str:
    return html.escape(text or "", quote=False)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _natural_sort_key(text: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


# ── Loaders ───────────────────────────────────────────────────────────────────

def load_editable_content(file_path: Path, fmt: str) -> dict[str, Any]:
    """
    Load TXT, DOCX, RTF, FB2, FB2.ZIP, or EPUB into a unified editable payload:
      - mode="plain": {"mode": "plain", "text": str}
      - mode="rich": {"mode": "rich", "html": str}
      - mode="epub_chapters": {"mode": "epub_chapters", "chapters": [{"href": str, "title": str, "html": str}, ...]}
    """
    fmt = fmt.upper()
    if fmt == "TXT":
        raw = file_path.read_bytes()
        text = ""
        for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1251", "koi8-r", "cp1252"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw.decode("utf-8", errors="replace")
        return {"mode": "plain", "text": text.replace("\r\n", "\n")}

    if fmt == "DOCX":
        import docx
        d = docx.Document(str(file_path))
        parts: list[str] = []
        for para in d.paragraphs:
            style = (para.style.name or "").lower() if para.style else ""
            runs_html: list[str] = []
            for run in para.runs:
                t = _esc(run.text)
                if not t:
                    continue
                if run.bold:
                    t = f"<b>{t}</b>"
                if run.italic:
                    t = f"<i>{t}</i>"
                if run.underline:
                    t = f"<u>{t}</u>"
                runs_html.append(t)
            inner = "".join(runs_html) or "<br/>"
            if style.startswith("heading 1") or style == "title":
                parts.append(f"<h1>{inner}</h1>")
            elif style.startswith("heading 2"):
                parts.append(f"<h2>{inner}</h2>")
            elif style.startswith("heading"):
                parts.append(f"<h3>{inner}</h3>")
            else:
                parts.append(f"<p>{inner}</p>")
        return {"mode": "rich", "html": "\n".join(parts) or "<p></p>"}

    if fmt == "RTF":
        from striprtf.striprtf import rtf_to_text
        raw = file_path.read_bytes()
        encoding = "cp1251"
        m = re.search(rb"\\ansicpg(\d+)", raw[:2048])
        if m:
            encoding = f"cp{m.group(1).decode('ascii')}"
        try:
            plain = rtf_to_text(raw.decode("latin-1"), encoding=encoding, errors="ignore")
        except Exception:
            plain = raw.decode(encoding, errors="replace")
        paras = [f"<p>{_esc(ln)}</p>" if ln.strip() else "<p><br/></p>" for ln in plain.replace("\r\n", "\n").split("\n")]
        return {"mode": "rich", "html": "\n".join(paras) or "<p></p>"}

    if fmt == "FB2":
        from lxml import etree
        if file_path.name.lower().endswith(".fb2.zip"):
            with zipfile.ZipFile(file_path, "r") as zf:
                fb2_names = [n for n in zf.namelist() if n.lower().endswith(".fb2")]
                raw = zf.read(fb2_names[0]) if fb2_names else b""
        else:
            raw = file_path.read_bytes()
        root = etree.fromstring(raw, parser=etree.XMLParser(recover=True, resolve_entities=False))
        parts: list[str] = []

        def inline_html(node) -> str:
            out: list[str] = []
            if node.text:
                out.append(_esc(node.text))
            for ch in node:
                t = _local(ch.tag)
                inn = inline_html(ch)
                if t == "strong":
                    out.append(f"<b>{inn}</b>")
                elif t == "emphasis":
                    out.append(f"<i>{inn}</i>")
                else:
                    out.append(inn)
                if ch.tail:
                    out.append(_esc(ch.tail))
            return "".join(out)

        def walk_fb2(node, depth: int = 1) -> None:
            for ch in node:
                t = _local(ch.tag)
                if t == "section":
                    walk_fb2(ch, min(depth + 1, 3))
                elif t == "title":
                    txt = re.sub(r"\s+", " ", " ".join(ch.itertext())).strip()
                    lvl = max(1, min(depth, 3))
                    if txt:
                        parts.append(f"<h{lvl}>{_esc(txt)}</h{lvl}>")
                elif t == "subtitle":
                    parts.append(f"<h3>{inline_html(ch)}</h3>")
                elif t == "p":
                    parts.append(f"<p>{inline_html(ch)}</p>")
                elif t == "empty-line":
                    parts.append("<p><br/></p>")
                elif t in ("epigraph", "cite", "poem", "stanza"):
                    walk_fb2(ch, depth)
                elif t in ("v", "text-author"):
                    parts.append(f"<p><i>{inline_html(ch)}</i></p>")

        if root is not None:
            for ch in root:
                if _local(ch.tag) == "body" and ch.attrib.get("name", "").lower() != "notes":
                    walk_fb2(ch, 1)
                    break
        return {"mode": "rich", "html": "\n".join(parts) or "<p></p>"}

    if fmt == "EPUB":
        from lxml import etree
        chapters: list[dict[str, str]] = []
        with zipfile.ZipFile(file_path, "r") as zf:
            names = set(zf.namelist())
            opf_path = ""
            if "META-INF/container.xml" in names:
                croot = etree.fromstring(zf.read("META-INF/container.xml"), parser=etree.XMLParser(recover=True))
                for el in croot.iter():
                    if _local(el.tag) == "rootfile":
                        opf_path = el.attrib.get("full-path", "")
                        break
            if not opf_path:
                opfs = [n for n in zf.namelist() if n.lower().endswith(".opf")]
                opf_path = opfs[0] if opfs else ""
            if opf_path and opf_path in names:
                opf_dir = str(Path(opf_path).parent).replace("\\", "/")
                if opf_dir == ".":
                    opf_dir = ""
                root = etree.fromstring(zf.read(opf_path), parser=etree.XMLParser(recover=True))
                manifest: dict[str, str] = {}
                spine_ids: list[str] = []
                for el in root.iter():
                    t = _local(el.tag)
                    if t == "item" and el.attrib.get("id") and el.attrib.get("href"):
                        manifest[el.attrib["id"]] = el.attrib["href"]
                    elif t == "itemref" and el.attrib.get("idref"):
                        spine_ids.append(el.attrib["idref"])
                for idx, sid in enumerate(spine_ids, start=1):
                    href = manifest.get(sid, "")
                    if not href:
                        continue
                    full_href = f"{opf_dir}/{href}".lstrip("/") if opf_dir else href
                    cand = next((c for c in (full_href, unquote(full_href), href) if c in names), None)
                    if not cand:
                        continue
                    raw_html = zf.read(cand).decode("utf-8", errors="replace")
                    body_m = re.search(r"<body[^>]*>(.*)</body>", raw_html, flags=re.IGNORECASE | re.DOTALL)
                    body_html = body_m.group(1).strip() if body_m else raw_html
                    title_m = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", body_html, flags=re.IGNORECASE | re.DOTALL)
                    ch_title = re.sub(r"<[^>]+>", "", title_m.group(1)).strip() if title_m else tr("Глава {num}", num=idx)
                    chapters.append({"href": cand, "title": ch_title[:60] or tr("Глава {num}", num=idx), "html": body_html})
        return {"mode": "epub_chapters", "chapters": chapters}

    raise ValueError(tr("Редактирование текста не поддерживается для формата {fmt}", fmt=fmt))


# ── Block Iterator Helpers from QTextDocument ─────────────────────────────────

def _iter_blocks_from_html(html_str: str) -> list[dict[str, Any]]:
    """Parse Qt QTextDocument HTML cleanly into structured paragraphs/headings/runs."""
    qdoc = QTextDocument()
    qdoc.setHtml(html_str)
    blocks: list[dict[str, Any]] = []
    block: QTextBlock = qdoc.begin()
    while block.isValid():
        b_fmt = block.blockFormat()
        h_level = int(b_fmt.headingLevel())
        runs: list[dict[str, Any]] = []
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid():
                txt = frag.text().replace("\u2028", "\n")
                cf = frag.charFormat()
                if h_level == 0 and cf.fontPointSize() >= 20:
                    h_level = 1
                elif h_level == 0 and cf.fontPointSize() >= 15 and not runs:
                    h_level = 2
                runs.append(
                    {
                        "text": txt,
                        "bold": cf.fontWeight() >= 600,
                        "italic": bool(cf.fontItalic()),
                        "underline": bool(cf.fontUnderline()),
                    }
                )
            it += 1
        blocks.append({"heading": h_level, "runs": runs, "plain": block.text()})
        block = block.next()
    return blocks


def _atomic_write_bytes(dst_path: Path, data: bytes) -> None:
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_doc_", suffix=dst.suffix, dir=str(dst.parent))
    os.close(fd)
    Path(tmp_name).write_bytes(data)
    os.replace(tmp_name, str(dst))


# ── Savers ────────────────────────────────────────────────────────────────────

def save_editable_content(src_path: Path, dst_path: Path, fmt: str, payload: dict[str, Any]) -> None:
    """Save edited TXT, DOCX, RTF, FB2, FB2.ZIP, or EPUB atomically."""
    fmt = fmt.upper()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    if fmt == "TXT":
        _atomic_write_bytes(dst, (payload.get("text") or "").encode("utf-8"))
        return

    if fmt == "DOCX":
        import docx
        d = docx.Document()
        for blk in _iter_blocks_from_html(payload.get("html") or ""):
            lvl = blk["heading"]
            if lvl in (1, 2, 3):
                p = d.add_heading("", level=lvl)
            else:
                p = d.add_paragraph()
            for r in blk["runs"]:
                run = p.add_run(r["text"])
                run.bold = bool(r["bold"])
                run.italic = bool(r["italic"])
                run.underline = bool(r["underline"])
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_docx_", suffix=".docx", dir=str(dst.parent))
        os.close(fd)
        d.save(tmp_name)
        os.replace(tmp_name, str(dst))
        return

    if fmt == "RTF":
        def rtf_escape(s: str) -> str:
            out: list[str] = []
            for ch in s:
                if ch in ("\\", "{", "}"):
                    out.append("\\" + ch)
                elif ch == "\n":
                    out.append("\\line ")
                elif ord(ch) < 128:
                    out.append(ch)
                else:
                    code = ord(ch)
                    if code > 32767:
                        code -= 65536
                    out.append(f"\\u{code}?")
            return "".join(out)

        rtf_lines = [r"{\rtf1\ansi\ansicpg1251\deff0{\fonttbl{\f0 Segoe UI;}}\fs24"]
        for blk in _iter_blocks_from_html(payload.get("html") or ""):
            is_h = blk["heading"] > 0
            if is_h:
                rtf_lines.append(r"\pard\sa180\b\fs32 ")
            else:
                rtf_lines.append(r"\pard\sa120 ")
            for r in blk["runs"]:
                chunk = rtf_escape(r["text"])
                if r["bold"] and not is_h:
                    chunk = r"{\b " + chunk + "}"
                if r["italic"]:
                    chunk = r"{\i " + chunk + "}"
                if r["underline"]:
                    chunk = r"{\ul " + chunk + "}"
                rtf_lines.append(chunk)
            if is_h:
                rtf_lines.append(r"\b0\fs24")
            rtf_lines.append(r"\par")
        rtf_lines.append("}")
        _atomic_write_bytes(dst, "\n".join(rtf_lines).encode("ascii", errors="ignore"))
        return

    if fmt == "FB2":
        from lxml import etree
        if src_path.name.lower().endswith(".fb2.zip"):
            with zipfile.ZipFile(src_path, "r") as zf:
                fb2_names = [n for n in zf.namelist() if n.lower().endswith(".fb2")]
                fb2_inner_name = fb2_names[0] if fb2_names else "book.fb2"
                raw = zf.read(fb2_inner_name)
        else:
            fb2_inner_name = ""
            raw = src_path.read_bytes()

        root = etree.fromstring(raw, parser=etree.XMLParser(recover=True, resolve_entities=False))
        # Build new clean <body> element preserving namespaces
        ns = "http://www.gribuser.ru/xml/fictionbook/2.0"
        if root is not None and "}" in root.tag:
            ns = root.tag.split("}")[0].lstrip("{")

        new_body = etree.Element(f"{{{ns}}}body")
        cur_sec = etree.SubElement(new_body, f"{{{ns}}}section")

        for blk in _iter_blocks_from_html(payload.get("html") or ""):
            if blk["heading"] > 0 and len(cur_sec) > 0:
                cur_sec = etree.SubElement(new_body, f"{{{ns}}}section")
            if blk["heading"] > 0:
                t_el = etree.SubElement(cur_sec, f"{{{ns}}}title")
                p_el = etree.SubElement(t_el, f"{{{ns}}}p")
                p_el.text = blk["plain"]
            elif not blk["plain"].strip():
                etree.SubElement(cur_sec, f"{{{ns}}}empty-line")
            else:
                p_el = etree.SubElement(cur_sec, f"{{{ns}}}p")
                last_el = None
                for r in blk["runs"]:
                    txt = r["text"]
                    if not txt:
                        continue
                    if r["bold"] or r["italic"]:
                        tag_name = f"{{{ns}}}strong" if r["bold"] else f"{{{ns}}}emphasis"
                        sub = etree.SubElement(p_el, tag_name)
                        sub.text = txt
                        last_el = sub
                    else:
                        if last_el is None:
                            p_el.text = (p_el.text or "") + txt
                        else:
                            last_el.tail = (last_el.tail or "") + txt

        # Replace main <body> inside original root
        old_bodies = [ch for ch in root if _local(ch.tag) == "body" and ch.attrib.get("name", "").lower() != "notes"]
        if old_bodies:
            idx = list(root).index(old_bodies[0])
            root.remove(old_bodies[0])
            root.insert(idx, new_body)
        else:
            root.append(new_body)

        xml_bytes = etree.tostring(root, encoding="utf-8", xml_declaration=True, pretty_print=True)
        if dst.name.lower().endswith(".fb2.zip"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(fb2_inner_name or (dst.stem + ".fb2"), xml_bytes)
            _atomic_write_bytes(dst, buf.getvalue())
        else:
            _atomic_write_bytes(dst, xml_bytes)
        return

    if fmt == "EPUB":
        chapters_by_href = {ch["href"]: ch["html"] for ch in payload.get("chapters", [])}
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_epub_", suffix=".epub", dir=str(dst.parent))
        os.close(fd)
        with zipfile.ZipFile(src_path, "r") as zin, zipfile.ZipFile(tmp_name, "w") as zout:
            # EPUB requires 'mimetype' uncompressed as the very first entry
            if "mimetype" in zin.namelist():
                zout.writestr("mimetype", zin.read("mimetype"), compress_type=zipfile.ZIP_STORED)
            for item in zin.infolist():
                if item.filename == "mimetype":
                    continue
                data = zin.read(item.filename)
                if item.filename in chapters_by_href:
                    orig_html = data.decode("utf-8", errors="replace")
                    new_body_inner = chapters_by_href[item.filename]
                    # Strip outer Qt <html><body> wrapper if Qt added one
                    qt_m = re.search(r"<body[^>]*>(.*)</body>", new_body_inner, flags=re.IGNORECASE | re.DOTALL)
                    if qt_m:
                        new_body_inner = qt_m.group(1)
                    if re.search(r"<body[^>]*>.*</body>", orig_html, flags=re.IGNORECASE | re.DOTALL):
                        updated = re.sub(
                            r"(<body[^>]*>).*(</body>)",
                            lambda m: f"{m.group(1)}\n{new_body_inner}\n{m.group(2)}",
                            orig_html,
                            count=1,
                            flags=re.IGNORECASE | re.DOTALL,
                        )
                    else:
                        updated = f"<?xml version='1.0' encoding='utf-8'?><html xmlns='http://www.w3.org/1999/xhtml'><body>{new_body_inner}</body></html>"
                    data = updated.encode("utf-8")
                zout.writestr(item.filename, data, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(tmp_name, str(dst))
        return

    raise ValueError(tr("Сохранение текста не поддерживается для формата {fmt}", fmt=fmt))


# ── CBZ Page Manager ──────────────────────────────────────────────────────────

def apply_cbz_page_plan(src_path: Path, dst_path: Path, page_ops: list[dict]) -> None:
    """Reorder, rotate, delete, or insert images/note sheets inside a CBZ archive."""
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_cbz_", suffix=".cbz", dir=str(dst.parent))
    os.close(fd)

    with zipfile.ZipFile(src_path, "r") as zin:
        img_names = sorted(
            (n for n in zin.namelist() if not n.endswith("/") and Path(n).suffix.lower() in IMAGE_EXTS),
            key=_natural_sort_key,
        )
        with zipfile.ZipFile(tmp_name, "w", zipfile.ZIP_DEFLATED) as zout:
            for out_idx, op in enumerate(page_ops, start=1):
                kind = op.get("kind")
                out_name = f"page_{out_idx:04d}.jpg"
                if kind == "source":
                    s_idx = int(op["src_idx"])
                    if 0 <= s_idx < len(img_names):
                        raw = zin.read(img_names[s_idx])
                        rot = int(op.get("rotation", 0)) % 360
                        if rot == 0:
                            ext = Path(img_names[s_idx]).suffix.lower() or ".jpg"
                            zout.writestr(f"page_{out_idx:04d}{ext}", raw)
                        else:
                            im = Image.open(io.BytesIO(raw)).convert("RGB").rotate(-rot, expand=True)
                            buf = io.BytesIO()
                            im.save(buf, format="JPEG", quality=92)
                            zout.writestr(out_name, buf.getvalue())
                elif kind == "note":
                    sheet = make_note_sheet_pil(str(op.get("style", "lined")), width=1240, height=1754)
                    buf = io.BytesIO()
                    sheet.save(buf, format="JPEG", quality=92)
                    zout.writestr(out_name, buf.getvalue())
                elif kind == "image":
                    with Image.open(op["image_path"]) as im:
                        buf = io.BytesIO()
                        im.convert("RGB").save(buf, format="JPEG", quality=92)
                        zout.writestr(out_name, buf.getvalue())

    os.replace(tmp_name, str(dst))
