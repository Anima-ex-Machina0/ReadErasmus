"""Reading themes for ReadErasmus (Day, Night, Sepia, Console, Twilight) & image tinting."""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from app.i18n import N_, tr


@dataclass(frozen=True)
class ReadingTheme:
    id: str
    name: str
    canvas_bg: str      # Background around the book page
    page_bg: str        # Page background color
    text_color: str     # Primary text color
    muted_text: str     # Footer / captions / secondary text
    accent: str         # Active highlights, links, progress
    divider: str        # Spine / page border color
    is_dark: bool


READING_THEMES: dict[str, ReadingTheme] = {
    "day": ReadingTheme(
        id="day",
        name=N_("День"),
        canvas_bg="#E8E9EC",
        page_bg="#FFFFFF",
        text_color="#1B1D20",
        muted_text="#6B7280",
        accent="#D97706",
        divider="#D1D5DB",
        is_dark=False,
    ),
    "sepia": ReadingTheme(
        id="sepia",
        name=N_("Сепия"),
        canvas_bg="#DFD3BC",
        page_bg="#F5ECD7",
        text_color="#3B2E1E",
        muted_text="#7C6A52",
        accent="#B45309",
        divider="#D6C4A4",
        is_dark=False,
    ),
    "twilight": ReadingTheme(
        id="twilight",
        name=N_("Сумерки"),
        canvas_bg="#181C24",
        page_bg="#212733",
        text_color="#D8DEE9",
        muted_text="#8892A6",
        accent="#E5A93C",
        divider="#323B4B",
        is_dark=True,
    ),
    "night": ReadingTheme(
        id="night",
        name=N_("Ночь"),
        canvas_bg="#0C0D10",
        page_bg="#141619",
        text_color="#D0D3D8",
        muted_text="#787E87",
        accent="#F59E0B",
        divider="#262A31",
        is_dark=True,
    ),
    "console": ReadingTheme(
        id="console",
        name=N_("Консоль"),
        canvas_bg="#050806",
        page_bg="#0B110D",
        text_color="#6BE084",
        muted_text="#3A834B",
        accent="#22C55E",
        divider="#183221",
        is_dark=True,
    ),
}


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def get_theme(theme_id: str) -> ReadingTheme:
    return READING_THEMES.get(theme_id, READING_THEMES["sepia"])


def get_theme_name(theme_id: str) -> str:
    return tr(get_theme(theme_id).name)


_THEME_LUT_CACHE: dict[str, tuple] = {}


def _get_theme_luts(theme: ReadingTheme) -> tuple:
    cached = _THEME_LUT_CACHE.get(theme.id)
    if cached is not None:
        return cached
    bg = np.array(hex_to_rgb(theme.page_bg), dtype=np.float32)
    fg = np.array(hex_to_rgb(theme.text_color), dtype=np.float32)
    v = np.arange(256, dtype=np.float32)
    if not theme.is_dark:
        dm = np.clip(1.0 - (v / 255.0) * 3.0, 0.0, 1.0)
        channels = [
            np.clip((v * (bg[c] / 255.0)) * (1.0 - dm * 0.55) + fg[c] * (dm * 0.55), 0, 255).astype(np.uint8)
            for c in range(3)
        ]
        res = ("light", np.stack(channels, axis=0))
    else:
        t = (v / 255.0)[:, None]
        mono_lut = np.clip(fg[None, :] * (1.0 - t) + bg[None, :] * t, 0, 255).astype(np.uint8)
        dim_lut = np.clip(v[:, None] * (205.0 / 255.0) + bg[None, :] * 0.15, 0, 255).astype(np.uint8)
        res = ("dark", mono_lut, dim_lut)
    _THEME_LUT_CACHE[theme.id] = res
    return res


def apply_theme_to_rgb_array(rgb: np.ndarray, theme: ReadingTheme) -> np.ndarray:
    """
    Fast precomputed uint8 LUT tinting for fixed-layout pages (PDF / DJVU).
    Maps bright paper (255) -> theme.page_bg and dark ink (0) -> theme.text_color
    while keeping color saturation readable for light themes (Sepia) and cleanly
    remapping luminance for dark themes (Night, Twilight, Console).
    """
    if theme.id == "day":
        return rgb

    luts = _get_theme_luts(theme)
    if luts[0] == "light":
        ch_lut = luts[1]
        out = np.empty_like(rgb)
        out[:, :, 0] = ch_lut[0, rgb[:, :, 0]]
        out[:, :, 1] = ch_lut[1, rgb[:, :, 1]]
        out[:, :, 2] = ch_lut[2, rgb[:, :, 2]]
        return out

    mono_lut, dim_lut = luts[1], luts[2]
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    luma = r.astype(np.uint16)
    luma *= 77
    luma += g.astype(np.uint16) * 150
    luma += b.astype(np.uint16) * 29
    luma >>= 8
    out = mono_lut[luma]

    if theme.id == "console":
        return out

    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    sat = cmax - cmin
    mask = sat > 38  # ~0.15 * 255
    if np.any(mask):
        w = np.clip((sat[mask].astype(np.float32) / 255.0 - 0.15) * 1.8, 0.0, 0.85)[:, None]
        m_px = out[mask].astype(np.float32)
        src_m = rgb[mask]
        dim_px = np.column_stack((
            dim_lut[src_m[:, 0], 0],
            dim_lut[src_m[:, 1], 1],
            dim_lut[src_m[:, 2], 2],
        )).astype(np.float32)
        out[mask] = np.clip(m_px * (1.0 - w) + dim_px * w, 0, 255).astype(np.uint8)
    return out
