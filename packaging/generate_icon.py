"""Generate high-resolution multi-size Windows icon (.ico) and PNG badge for ReadErasmus."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def generate_icons(out_dir: Path | None = None) -> tuple[Path, Path]:
    root = Path(__file__).resolve().parent.parent
    assets = out_dir or (root / "app" / "assets")
    assets.mkdir(parents=True, exist_ok=True)

    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Outer dark rounded squircle card + border
    pad = 28
    radius = 104
    d.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(22, 25, 32, 255),
        outline=(43, 49, 63, 255),
        width=10,
    )

    # Subtle inner amber accent ring
    d.rounded_rectangle(
        [pad + 18, pad + 18, size - pad - 18, size - pad - 18],
        radius=max(32, radius - 16),
        outline=(229, 154, 43, 68),
        width=4,
    )

    # Open-book emblem in crisp warm amber (#E59A2B) with bright page highlights
    amber = (229, 154, 43, 255)
    amber_light = (247, 198, 107, 255)
    cream = (250, 245, 232, 255)
    spine_dark = (28, 33, 43, 255)

    cx = size // 2
    top_y = 148
    bot_y = 374
    outer_dx = 146

    # Back cover slab
    d.rounded_rectangle(
        [cx - outer_dx - 16, top_y - 12, cx + outer_dx + 16, bot_y + 18],
        radius=26,
        fill=amber,
    )

    # Left & right open pages
    d.polygon(
        [
            (cx - 8, top_y + 6),
            (cx - outer_dx, top_y - 2),
            (cx - outer_dx, bot_y - 6),
            (cx - 8, bot_y + 6),
        ],
        fill=cream,
    )
    d.polygon(
        [
            (cx + 8, top_y + 6),
            (cx + outer_dx, top_y - 2),
            (cx + outer_dx, bot_y - 6),
            (cx + 8, bot_y + 6),
        ],
        fill=(242, 234, 216, 255),
    )

    # Center spine crease
    d.rectangle([cx - 5, top_y + 2, cx + 5, bot_y + 10], fill=spine_dark)

    # Decorative text lines on left page
    for i, lx1 in enumerate((cx - 32, cx - 28, cx - 42, cx - 34)):
        ly = top_y + 48 + i * 38
        d.rounded_rectangle([cx - outer_dx + 26, ly, lx1, ly + 14], radius=7, fill=(198, 174, 134, 255))

    # Decorative highlight lines on right page
    d.rounded_rectangle([cx + 28, top_y + 48, cx + outer_dx - 28, top_y + 64], radius=8, fill=amber_light)
    for i, rx1 in enumerate((cx + outer_dx - 26, cx + outer_dx - 38, cx + outer_dx - 26)):
        ly = top_y + 92 + i * 38
        d.rounded_rectangle([cx + 28, ly, rx1, ly + 14], radius=7, fill=(184, 162, 126, 255))

    # Bookmark ribbon extending neatly at top right page
    d.polygon(
        [
            (cx + 82, top_y - 12),
            (cx + 114, top_y - 12),
            (cx + 114, top_y + 58),
            (cx + 98, top_y + 42),
            (cx + 82, top_y + 58),
        ],
        fill=(217, 78, 52, 255),
    )

    png_path = assets / "readerasmus.png"
    ico_path = assets / "readerasmus.ico"

    png_img = img.resize((256, 256), Image.Resampling.LANCZOS)
    png_img.save(png_path, format="PNG")

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ico_path, format="ICO", sizes=ico_sizes)
    return ico_path, png_path


if __name__ == "__main__":
    ico, png = generate_icons()
    print(f"Generated {ico} ({ico.stat().st_size} bytes) and {png} ({png.stat().st_size} bytes)")
