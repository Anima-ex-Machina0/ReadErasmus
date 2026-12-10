"""Fast metadata & cover extractor for FB2, EPUB, PDF, MOBI, DOCX, RTF, TXT, CBZ, CBR, DJVU."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from app.config import COVERS_DIR, WINDOWS_FONTS_DIR, detect_book_format, ensure_dirs
from app.i18n import tr
from app.models import Book

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}

# Palette for stylish fallback covers (deterministic by book hash)
COVER_PALETTES: list[tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = [
    ((34, 52, 74), (20, 32, 48), (242, 189, 98)),     # Deep Navy & Gold
    ((74, 34, 42), (48, 20, 26), (244, 204, 150)),    # Burgundy & Cream
    ((32, 66, 56), (19, 43, 36), (222, 200, 148)),    # Forest & Sand
    ((66, 50, 34), (42, 31, 20), (240, 212, 162)),    # Espresso & Parchment
    ((49, 42, 78), (30, 25, 52), (218, 198, 252)),    # Indigo & Lavender
    ((36, 60, 74), (22, 39, 49), (168, 224, 240)),    # Slate Teal & Ice
    ((82, 48, 30), (54, 30, 18), (248, 206, 152)),    # Terracotta & Amber
    ((46, 56, 62), (28, 35, 40), (235, 179, 82)),     # Charcoal & Ochre
]


def compute_fast_hash(file_path: Path) -> str:
    """Fast fingerprint using file size + head & tail chunks."""
    h = hashlib.sha1()
    size = file_path.stat().st_size
    h.update(str(size).encode())
    with file_path.open("rb") as f:
        h.update(f.read(65536))
        if size > 131072:
            f.seek(max(0, size - 65536))
            h.update(f.read(65536))
    return h.hexdigest()[:16]


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _save_cover_image(img: Image.Image, file_hash: str) -> str:
    ensure_dirs()
    out = COVERS_DIR / f"{file_hash}.jpg"
    rgb = img.convert("RGB")
    rgb.thumbnail((360, 520), Image.Resampling.LANCZOS)
    rgb.save(out, format="JPEG", quality=88, optimize=True)
    return str(out)


def generate_fallback_cover(title: str, author: str, fmt: str, file_hash: str) -> str:
    """Create a refined minimal book cover PNG/JPG when a file has no embedded cover."""
    ensure_dirs()
    out = COVERS_DIR / f"{file_hash}_gen.jpg"
    if out.exists():
        return str(out)

    w, h = 320, 460
    idx = int(file_hash[:6], 16) % len(COVER_PALETTES) if file_hash else 0
    top_c, bot_c, accent_c = COVER_PALETTES[idx]

    img = Image.new("RGB", (w, h), top_c)
    draw = ImageDraw.Draw(img)

    # Vertical gradient
    for y in range(h):
        t = y / float(h - 1)
        r = int(top_c[0] * (1 - t) + bot_c[0] * t)
        g = int(top_c[1] * (1 - t) + bot_c[1] * t)
        b = int(top_c[2] * (1 - t) + bot_c[2] * t)
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    # Subtle book spine shadow & decorative border
    draw.rectangle([(0, 0), (14, h)], fill=(0, 0, 0))
    draw.rectangle([(14, 0), (17, h)], fill=accent_c)
    draw.rectangle([(28, 22), (w - 22, h - 22)], outline=accent_c, width=1)

    # Load Windows font for Cyrillic support
    def load_font(names: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        for n in names:
            p = WINDOWS_FONTS_DIR / n
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    pass
        return ImageFont.load_default()

    title_font = load_font(["georgiab.ttf", "segoeuib.ttf", "arialbd.ttf"], 25)
    author_font = load_font(["georgiai.ttf", "segoeui.ttf", "arial.ttf"], 17)
    badge_font = load_font(["segoeuib.ttf", "arialbd.ttf"], 13)

    # Format badge in bottom right (avoids overlapping top-right favorite button)
    badge_text = fmt.upper()
    draw.rounded_rectangle([(w - 96, h - 62), (w - 34, h - 36)], radius=6, fill=accent_c)
    draw.text((w - 65, h - 49), badge_text, fill=bot_c, font=badge_font, anchor="mm")

    # Word-wrap title
    def wrap_lines(text: str, font: Any, max_w: int, max_lines: int) -> list[str]:
        words = text.split()
        lines: list[str] = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip()
            bbox = draw.textbbox((0, 0), cand, font=font)
            if bbox[2] - bbox[0] <= max_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = word
                if len(lines) >= max_lines - 1:
                    break
        if cur:
            lines.append(cur)
        return lines[:max_lines]

    y_pos = 120
    for line in wrap_lines(title or tr("Без названия"), title_font, w - 76, 6):
        draw.text((42, y_pos), line, fill=(248, 246, 240), font=title_font)
        y_pos += 33

    # Accent separator line
    sep_y = min(y_pos + 18, h - 110)
    draw.line([(42, sep_y), (112, sep_y)], fill=accent_c, width=3)

    if author:
        ay = sep_y + 18
        for line in wrap_lines(author, author_font, w - 76, 3):
            draw.text((42, ay), line, fill=accent_c, font=author_font)
            ay += 24

    img.save(out, format="JPEG", quality=88)
    return str(out)


def _extract_fb2_metadata(file_path: Path, file_hash: str) -> dict[str, Any]:
    from lxml import etree

    meta: dict[str, Any] = {}
    raw: bytes
    if file_path.name.lower().endswith(".fb2.zip"):
        with zipfile.ZipFile(file_path, "r") as zf:
            fb2_names = [n for n in zf.namelist() if n.lower().endswith(".fb2")]
            if not fb2_names:
                return meta
            raw = zf.read(fb2_names[0])
    else:
        raw = file_path.read_bytes()

    parser = etree.XMLParser(recover=True, resolve_entities=False)
    root = etree.fromstring(raw, parser=parser)
    if root is None:
        return meta

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""

    title_info = None
    for el in root.iter():
        if local(el.tag) == "title-info":
            title_info = el
            break

    cover_href = ""
    if title_info is not None:
        authors: list[str] = []
        for child in title_info:
            tag = local(child.tag)
            if tag == "book-title":
                meta["title"] = _clean_text("".join(child.itertext()))
            elif tag == "author":
                parts = []
                for sub_tag in ("first-name", "middle-name", "last-name", "nickname"):
                    for sub in child:
                        if local(sub.tag) == sub_tag and sub.text:
                            parts.append(sub.text.strip())
                            if sub_tag == "nickname" and len(parts) > 1:
                                parts.pop()
                if parts:
                    authors.append(" ".join(parts))
            elif tag == "sequence":
                meta["series"] = _clean_text(child.attrib.get("name", ""))
                meta["series_index"] = _clean_text(child.attrib.get("number", ""))
            elif tag == "lang":
                meta["language"] = _clean_text(child.text)
            elif tag == "annotation":
                meta["description"] = _clean_text(" ".join(child.itertext()))[:1200]
            elif tag == "coverpage":
                for img_el in child.iter():
                    if local(img_el.tag) == "image":
                        for k, v in img_el.attrib.items():
                            if k.lower().endswith("href"):
                                cover_href = v.lstrip("#")
                                break
        if authors:
            meta["author"] = ", ".join(authors)

    # Extract embedded base64 cover binary
    if cover_href:
        for el in root.iter():
            if local(el.tag) == "binary" and el.attrib.get("id") == cover_href and el.text:
                try:
                    img_bytes = base64.b64decode(el.text.strip())
                    img = Image.open(io.BytesIO(img_bytes))
                    meta["cover_path"] = _save_cover_image(img, file_hash)
                except Exception:
                    pass
                break

    return meta


def _extract_epub_metadata(file_path: Path, file_hash: str) -> dict[str, Any]:
    from lxml import etree

    meta: dict[str, Any] = {}
    with zipfile.ZipFile(file_path, "r") as zf:
        opf_path = ""
        if "META-INF/container.xml" in zf.namelist():
            croot = etree.fromstring(
                zf.read("META-INF/container.xml"),
                parser=etree.XMLParser(recover=True),
            )
            for el in croot.iter():
                if isinstance(el.tag, str) and el.tag.lower().endswith("rootfile"):
                    opf_path = el.attrib.get("full-path", "")
                    break

        if not opf_path:
            opfs = [n for n in zf.namelist() if n.lower().endswith(".opf")]
            opf_path = opfs[0] if opfs else ""

        if not opf_path or opf_path not in zf.namelist():
            return meta

        opf_dir = str(Path(opf_path).parent).replace("\\", "/")
        if opf_dir == ".":
            opf_dir = ""

        root = etree.fromstring(zf.read(opf_path), parser=etree.XMLParser(recover=True))

        def local(tag: str) -> str:
            return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""

        cover_id = ""
        manifest: dict[str, str] = {}
        authors: list[str] = []

        for el in root.iter():
            t = local(el.tag)
            if t == "title" and not meta.get("title"):
                meta["title"] = _clean_text(el.text)
            elif t == "creator":
                txt = _clean_text(el.text)
                if txt:
                    authors.append(txt)
            elif t == "description" and not meta.get("description"):
                meta["description"] = _clean_text("".join(el.itertext()))[:1200]
            elif t == "language" and not meta.get("language"):
                meta["language"] = _clean_text(el.text)
            elif t == "meta":
                name = el.attrib.get("name", "").lower()
                prop = el.attrib.get("property", "").lower()
                if name == "cover":
                    cover_id = el.attrib.get("content", "")
                elif name == "calibre:series":
                    meta["series"] = _clean_text(el.attrib.get("content", ""))
                elif name == "calibre:series_index":
                    meta["series_index"] = _clean_text(el.attrib.get("content", ""))
                elif prop == "belongs-to-collection" and el.text:
                    meta["series"] = _clean_text(el.text)
                elif prop == "group-position" and el.text:
                    meta["series_index"] = _clean_text(el.text)
            elif t == "item":
                iid = el.attrib.get("id", "")
                href = el.attrib.get("href", "")
                props = el.attrib.get("properties", "")
                if iid and href:
                    manifest[iid] = href
                if "cover-image" in props and href:
                    cover_id = iid

        if authors:
            meta["author"] = ", ".join(authors)

        # Resolve cover image
        cover_href = manifest.get(cover_id, "")
        if not cover_href:
            for iid, href in manifest.items():
                if "cover" in iid.lower() or "cover" in href.lower():
                    if Path(href).suffix.lower() in IMAGE_EXTS:
                        cover_href = href
                        break

        if cover_href:
            full_href = f"{opf_dir}/{cover_href}".lstrip("/") if opf_dir else cover_href
            # Handle URL-encoded paths
            from urllib.parse import unquote
            candidates = [full_href, unquote(full_href), cover_href]
            for cand in candidates:
                if cand in zf.namelist():
                    try:
                        img = Image.open(io.BytesIO(zf.read(cand)))
                        meta["cover_path"] = _save_cover_image(img, file_hash)
                    except Exception:
                        pass
                    break

    return meta


def _extract_pymupdf_metadata(file_path: Path, file_hash: str) -> dict[str, Any]:
    import pymupdf

    meta: dict[str, Any] = {}
    doc = pymupdf.open(str(file_path))
    try:
        info = doc.metadata or {}
        if info.get("title"):
            meta["title"] = _clean_text(info["title"])
        if info.get("author"):
            meta["author"] = _clean_text(info["author"])
        if info.get("subject"):
            meta["description"] = _clean_text(info["subject"])[:1200]
        meta["total_pages"] = len(doc)

        if len(doc) > 0:
            page = doc[0]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(0.75, 0.75), alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            meta["cover_path"] = _save_cover_image(img, file_hash)
    finally:
        doc.close()
    return meta


def _extract_docx_metadata(file_path: Path) -> dict[str, Any]:
    import docx

    meta: dict[str, Any] = {}
    d = docx.Document(str(file_path))
    props = d.core_properties
    if props.title:
        meta["title"] = _clean_text(props.title)
    if props.author:
        meta["author"] = _clean_text(props.author)
    if props.comments or props.subject:
        meta["description"] = _clean_text(props.comments or props.subject)[:1200]
    return meta


def _extract_comic_metadata(file_path: Path, fmt: str, file_hash: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if fmt == "CBZ":
        with zipfile.ZipFile(file_path, "r") as zf:
            imgs = sorted(
                n for n in zf.namelist()
                if not n.endswith("/") and Path(n).suffix.lower() in IMAGE_EXTS
            )
            meta["total_pages"] = len(imgs)
            if imgs:
                img = Image.open(io.BytesIO(zf.read(imgs[0])))
                meta["cover_path"] = _save_cover_image(img, file_hash)
    elif fmt == "CBR":
        try:
            import rarfile
            with rarfile.RarFile(str(file_path)) as rf:
                imgs = sorted(
                    n for n in rf.namelist()
                    if Path(n).suffix.lower() in IMAGE_EXTS
                )
                meta["total_pages"] = len(imgs)
                if imgs:
                    img = Image.open(io.BytesIO(rf.read(imgs[0])))
                    meta["cover_path"] = _save_cover_image(img, file_hash)
        except Exception:
            pass
    return meta


def _extract_djvu_metadata(file_path: Path, file_hash: str) -> dict[str, Any]:
    from app.engine.djvu_engine import DjVuDocument

    meta: dict[str, Any] = {}
    doc = DjVuDocument(file_path)
    try:
        meta["total_pages"] = doc.page_count
        dj_meta = doc.get_metadata()
        if dj_meta.get("title"):
            meta["title"] = _clean_text(dj_meta["title"])
        if dj_meta.get("author"):
            meta["author"] = _clean_text(dj_meta["author"])
        if dj_meta.get("subject") or dj_meta.get("description"):
            meta["description"] = _clean_text(dj_meta.get("subject") or dj_meta.get("description"))[:1200]
        if doc.page_count > 0:
            pw, ph = doc.get_page_size_pt(0)
            cw = 320
            ch = max(120, min(520, int(round(cw * (ph / max(1.0, pw))))))
            rgb = doc.render_page_rgb(0, cw, ch, crop_margins=False)
            img = Image.fromarray(rgb, mode="RGB")
            meta["cover_path"] = _save_cover_image(img, file_hash)
    finally:
        doc.close()
    return meta


def extract_book_metadata(file_path: str | Path) -> Book | None:
    """Inspect a book file and build a populated Book record with cover thumbnail."""
    path = Path(file_path).resolve()
    if not path.is_file():
        return None

    fmt = detect_book_format(path)
    if not fmt:
        return None

    file_size = path.stat().st_size
    file_hash = compute_fast_hash(path)

    # Clean fallback title from filename
    stem = path.name
    if stem.lower().endswith(".fb2.zip"):
        stem = stem[:-8]
    else:
        stem = path.stem
    fallback_title = re.sub(r"[_\.]+", " ", stem).strip()

    meta: dict[str, Any] = {}
    try:
        if fmt == "FB2":
            meta = _extract_fb2_metadata(path, file_hash)
        elif fmt == "EPUB":
            meta = _extract_epub_metadata(path, file_hash)
            if not meta.get("cover_path"):
                # Fallback cover render via PyMuPDF
                pm = _extract_pymupdf_metadata(path, file_hash)
                meta.setdefault("title", pm.get("title", ""))
                meta.setdefault("author", pm.get("author", ""))
                if pm.get("cover_path"):
                    meta["cover_path"] = pm["cover_path"]
        elif fmt in ("PDF", "MOBI", "AZW", "AZW3", "XPS"):
            meta = _extract_pymupdf_metadata(path, file_hash)
        elif fmt == "DOCX":
            meta = _extract_docx_metadata(path)
        elif fmt == "DJVU":
            meta = _extract_djvu_metadata(path, file_hash)
        elif fmt in ("CBZ", "CBR"):
            meta = _extract_comic_metadata(path, fmt, file_hash)
    except Exception:
        # Never fail import because of malformed metadata
        pass

    title = meta.get("title") or fallback_title
    author = meta.get("author") or ""
    cover_path = meta.get("cover_path") or generate_fallback_cover(title, author, fmt, file_hash)

    return Book(
        file_path=str(path),
        file_hash=file_hash,
        file_size=file_size,
        format=fmt,
        title=title,
        author=author,
        series=meta.get("series", ""),
        series_index=meta.get("series_index", ""),
        language=meta.get("language", ""),
        description=meta.get("description", ""),
        cover_path=cover_path,
        total_pages=int(meta.get("total_pages", 0)),
    )
