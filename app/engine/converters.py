"""Semantic HTML converters for FB2, FB2.ZIP, DOCX, RTF, and TXT books."""

from __future__ import annotations

import base64
import html
import re
import zipfile
from pathlib import Path

from app.i18n import tr


CHAPTER_RE = re.compile(
    r"^(?:"
    r"(?:глава|часть|книга|раздел|том|действие|акт|пролог|эпилог|введение|предисловие|послесловие)\b.*"
    r"|(?:chapter|part|book|section|prologue|epilogue|preface)\b.*"
    r"|[IVXLCDM]{1,7}\.?(?:\s+.*)?$"
    r")",
    re.IGNORECASE,
)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _esc(text: str | None) -> str:
    return html.escape(text or "", quote=False)


def fb2_to_html(file_path: Path) -> tuple[str, list[tuple[int, str, str]]]:
    """
    Convert FB2 or FB2.ZIP into rich semantic HTML with inline base64 images
    and structured headings. Returns (html_text, toc_anchors[(level, title, anchor_id)]).
    """
    from lxml import etree

    if file_path.name.lower().endswith(".fb2.zip"):
        with zipfile.ZipFile(file_path, "r") as zf:
            fb2_names = [n for n in zf.namelist() if n.lower().endswith(".fb2")]
            if not fb2_names:
                raise ValueError(tr("В архиве .fb2.zip не найден файл .fb2"))
            raw = zf.read(fb2_names[0])
    else:
        raw = file_path.read_bytes()

    root = etree.fromstring(raw, parser=etree.XMLParser(recover=True, resolve_entities=False))
    if root is None:
        raise ValueError(tr("Не удалось разобрать XML-структуру FB2"))

    # Collect embedded binaries (images)
    binaries: dict[str, tuple[str, str]] = {}
    for el in root.iter():
        if _local(el.tag) == "binary" and el.attrib.get("id") and el.text:
            ctype = el.attrib.get("content-type", "image/jpeg")
            b64 = re.sub(r"\s+", "", el.text)
            binaries[el.attrib["id"]] = (ctype, b64)

    toc_entries: list[tuple[int, str, str]] = []
    sec_counter = [0]

    def render_inline(node) -> str:
        parts: list[str] = []
        if node.text:
            parts.append(_esc(node.text))
        for child in node:
            tag = _local(child.tag)
            inner = render_inline(child)
            if tag == "emphasis":
                parts.append(f"<em>{inner}</em>")
            elif tag == "strong":
                parts.append(f"<strong>{inner}</strong>")
            elif tag == "strikethrough":
                parts.append(f"<del>{inner}</del>")
            elif tag == "code":
                parts.append(f"<code>{inner}</code>")
            elif tag == "sup":
                parts.append(f"<sup>{inner}</sup>")
            elif tag == "sub":
                parts.append(f"<sub>{inner}</sub>")
            elif tag == "a":
                parts.append(f"<span class='fb2-link'>{inner}</span>")
            elif tag == "image":
                parts.append(render_image(child))
            else:
                parts.append(inner)
            if child.tail:
                parts.append(_esc(child.tail))
        return "".join(parts)

    def render_image(node) -> str:
        href = ""
        for k, v in node.attrib.items():
            if k.lower().endswith("href"):
                href = v.lstrip("#")
                break
        if href in binaries:
            ctype, b64 = binaries[href]
            return f"<div class='img-wrap'><img src='data:{ctype};base64,{b64}'/></div>"
        return ""

    def render_block(node, depth: int = 1) -> str:
        tag = _local(node.tag)
        if tag == "section":
            out = ["<section>"]
            for child in node:
                out.append(render_block(child, depth=min(depth + 1, 4)))
            out.append("</section>")
            return "\n".join(out)
        if tag == "title":
            plain = re.sub(r"\s+", " ", " ".join(node.itertext())).strip()
            sec_counter[0] += 1
            anchor = f"sec-{sec_counter[0]}"
            level = max(1, min(depth, 3))
            if plain:
                toc_entries.append((level, plain[:120], anchor))
            lines = []
            for child in node:
                if _local(child.tag) == "p":
                    lines.append(render_inline(child))
                elif _local(child.tag) == "empty-line":
                    lines.append("<br/>")
            content = "<br/>".join(lines) if lines else _esc(plain)
            return f"<h{level} id='{anchor}'>{content}</h{level}>"
        if tag == "subtitle":
            return f"<h4 class='subtitle'>{render_inline(node)}</h4>"
        if tag == "p":
            return f"<p>{render_inline(node)}</p>"
        if tag == "empty-line":
            return "<p class='empty-line'>&nbsp;</p>"
        if tag == "epigraph":
            inner = "\n".join(render_block(c, depth) for c in node)
            return f"<blockquote class='epigraph'>{inner}</blockquote>"
        if tag == "cite":
            inner = "\n".join(render_block(c, depth) for c in node)
            return f"<blockquote class='cite'>{inner}</blockquote>"
        if tag == "text-author":
            return f"<p class='text-author'>{render_inline(node)}</p>"
        if tag == "poem":
            inner = "\n".join(render_block(c, depth) for c in node)
            return f"<div class='poem'>{inner}</div>"
        if tag == "stanza":
            inner = "\n".join(render_block(c, depth) for c in node)
            return f"<div class='stanza'>{inner}</div>"
        if tag == "v":
            return f"<p class='verse'>{render_inline(node)}</p>"
        if tag == "image":
            return render_image(node)
        if tag == "table":
            rows = []
            for tr in node:
                if _local(tr.tag) == "tr":
                    cells = []
                    for td in tr:
                        ctag = "th" if _local(td.tag) == "th" else "td"
                        cells.append(f"<{ctag}>{render_inline(td)}</{ctag}>")
                    rows.append("<tr>" + "".join(cells) + "</tr>")
            return "<table>" + "".join(rows) + "</table>"
        # Generic container
        return "\n".join(render_block(c, depth) for c in node)

    html_parts: list[str] = []

    # Cover + Book Title + Annotation from description/title-info
    title_text = ""
    author_text = ""
    annotation_html = ""
    cover_html = ""

    for el in root.iter():
        if _local(el.tag) == "title-info":
            authors = []
            for c in el:
                t = _local(c.tag)
                if t == "book-title":
                    title_text = re.sub(r"\s+", " ", "".join(c.itertext())).strip()
                elif t == "author":
                    p = [s.text.strip() for s in c if _local(s.tag) in ("first-name", "middle-name", "last-name") and s.text]
                    if p:
                        authors.append(" ".join(p))
                elif t == "annotation":
                    annotation_html = "\n".join(render_block(sub, 2) for sub in c)
                elif t == "coverpage":
                    for img in c.iter():
                        if _local(img.tag) == "image":
                            cover_html = render_image(img)
                            break
            author_text = ", ".join(authors)
            break

    if cover_html:
        html_parts.append(f"<div class='cover-page'>{cover_html}</div>")
    if title_text or author_text:
        html_parts.append("<div class='title-block'>")
        if author_text:
            html_parts.append(f"<p class='book-author'>{_esc(author_text)}</p>")
        if title_text:
            html_parts.append(f"<h1 class='book-title'>{_esc(title_text)}</h1>")
        html_parts.append("</div>")
    if annotation_html:
        html_parts.append(f"<div class='annotation'>{annotation_html}</div>")

    # Main bodies (skip duplicate empty bodies, label notes nicely)
    for child in root:
        if _local(child.tag) == "body":
            bname = child.attrib.get("name", "")
            if bname.lower() == "notes":
                sec_counter[0] += 1
                anchor = f"sec-{sec_counter[0]}"
                notes_title = tr("Примечания")
                toc_entries.append((1, notes_title, anchor))
                html_parts.append(f"<hr/><h1 id='{anchor}'>{_esc(notes_title)}</h1>")
            for sub in child:
                html_parts.append(render_block(sub, depth=1))

    doc_html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'/>"
        f"<title>{_esc(title_text)}</title></head><body>\n"
        + "\n".join(html_parts)
        + "\n</body></html>"
    )
    return doc_html, toc_entries


def txt_to_html(file_path: Path) -> tuple[str, list[tuple[int, str, str]]]:
    """Read TXT with automatic Cyrillic/UTF encoding detection and convert to semantic HTML."""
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

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")

    parts: list[str] = []
    toc: list[tuple[int, str, str]] = []
    sec_num = 0
    buf: list[str] = []

    def flush_buf() -> None:
        if buf:
            para = " ".join(s.strip() for s in buf if s.strip())
            if para:
                parts.append(f"<p>{_esc(para)}</p>")
            buf.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_buf()
            continue
        if len(stripped) <= 90 and CHAPTER_RE.match(stripped) and not buf:
            sec_num += 1
            anchor = f"sec-{sec_num}"
            toc.append((1, stripped, anchor))
            parts.append(f"<h2 id='{anchor}'>{_esc(stripped)}</h2>")
        else:
            # Treat indented lines as new paragraphs too
            if (line.startswith("   ") or line.startswith("\t")) and buf:
                flush_buf()
            buf.append(stripped)
            # If line ends with terminal punctuation and looks like a standalone paragraph
            if len(stripped) > 60 and stripped[-1] in ".!?»\"…":
                flush_buf()

    flush_buf()

    doc_html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'/>"
        f"<title>{_esc(file_path.stem)}</title></head><body>\n"
        f"<h1 class='book-title'>{_esc(file_path.stem)}</h1>\n"
        + "\n".join(parts)
        + "\n</body></html>"
    )
    return doc_html, toc


def docx_to_html(file_path: Path) -> tuple[str, list[tuple[int, str, str]]]:
    """Convert DOCX into semantic HTML preserving headings, styles, tables, and images."""
    import docx

    doc = docx.Document(str(file_path))
    parts: list[str] = []
    toc: list[tuple[int, str, str]] = []
    sec_num = 0

    # Extract embedded relationship images
    rel_images: dict[str, str] = {}
    for rel_id, rel in doc.part.rels.items():
        if "image" in rel.reltype:
            try:
                blob = rel.target_part.blob
                ctype = rel.target_part.content_type or "image/png"
                b64 = base64.b64encode(blob).decode("ascii")
                rel_images[rel_id] = f"data:{ctype};base64,{b64}"
            except Exception:
                pass

    for para in doc.paragraphs:
        style_name = (para.style.name or "").lower() if para.style else ""
        run_html: list[str] = []

        # Check for inline drawings/images inside paragraph XML
        for blip in para._element.xpath(".//*[local-name()='blip']"):
            for k, v in blip.attrib.items():
                if k.endswith("embed") and v in rel_images:
                    run_html.append(f"<div class='img-wrap'><img src='{rel_images[v]}'/></div>")

        for run in para.runs:
            txt = _esc(run.text)
            if not txt:
                continue
            if run.bold:
                txt = f"<strong>{txt}</strong>"
            if run.italic:
                txt = f"<em>{txt}</em>"
            if run.underline:
                txt = f"<u>{txt}</u>"
            run_html.append(txt)

        content = "".join(run_html).strip()
        if not content:
            continue

        plain = para.text.strip()
        if style_name.startswith("heading 1") or style_name == "title":
            sec_num += 1
            anchor = f"sec-{sec_num}"
            if plain:
                toc.append((1, plain[:120], anchor))
            parts.append(f"<h1 id='{anchor}'>{content}</h1>")
        elif style_name.startswith("heading 2"):
            sec_num += 1
            anchor = f"sec-{sec_num}"
            if plain:
                toc.append((2, plain[:120], anchor))
            parts.append(f"<h2 id='{anchor}'>{content}</h2>")
        elif style_name.startswith("heading"):
            sec_num += 1
            anchor = f"sec-{sec_num}"
            if plain:
                toc.append((3, plain[:120], anchor))
            parts.append(f"<h3 id='{anchor}'>{content}</h3>")
        else:
            parts.append(f"<p>{content}</p>")

    # Append tables cleanly
    for table in doc.tables:
        rows_html = []
        for row in table.rows:
            cells = [f"<td>{_esc(c.text.strip())}</td>" for c in row.cells]
            rows_html.append("<tr>" + "".join(cells) + "</tr>")
        if rows_html:
            parts.append("<table>" + "".join(rows_html) + "</table>")

    doc_html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'/>"
        f"<title>{_esc(file_path.stem)}</title></head><body>\n"
        + "\n".join(parts)
        + "\n</body></html>"
    )
    return doc_html, toc


def rtf_to_html(file_path: Path) -> tuple[str, list[tuple[int, str, str]]]:
    """Convert RTF into semantic HTML using striprtf with Cyrillic encoding support."""
    from striprtf.striprtf import rtf_to_text

    raw = file_path.read_bytes()
    # Detect codepage from RTF header if present
    encoding = "cp1251"
    m = re.search(rb"\\ansicpg(\d+)", raw[:2048])
    if m:
        cpg = m.group(1).decode("ascii")
        encoding = f"cp{cpg}"

    try:
        rtf_str = raw.decode("latin-1")
        plain = rtf_to_text(rtf_str, encoding=encoding, errors="ignore")
    except Exception:
        plain = raw.decode(encoding, errors="replace")

    parts: list[str] = []
    toc: list[tuple[int, str, str]] = []
    sec_num = 0
    for para in plain.replace("\r\n", "\n").split("\n"):
        s = para.strip()
        if not s:
            continue
        if len(s) <= 85 and CHAPTER_RE.match(s):
            sec_num += 1
            anchor = f"sec-{sec_num}"
            toc.append((1, s, anchor))
            parts.append(f"<h2 id='{anchor}'>{_esc(s)}</h2>")
        else:
            parts.append(f"<p>{_esc(s)}</p>")

    doc_html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'/>"
        f"<title>{_esc(file_path.stem)}</title></head><body>\n"
        f"<h1 class='book-title'>{_esc(file_path.stem)}</h1>\n"
        + "\n".join(parts)
        + "\n</body></html>"
    )
    return doc_html, toc
