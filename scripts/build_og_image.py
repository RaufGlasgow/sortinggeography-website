#!/usr/bin/env python3
"""Build the 1200x630 Open Graph share image at images/og/og-1200x630.png.

Reads the site's own palette from style.css (--primary forest green,
--on-primary parchment white, --surface-alt, --hi), uses the globe app icon
from images/app-icon-1024.png, and renders "Sorting Geography" in the site's
self-hosted Comfortaa 700 heading font (fonts/comfortaa/), followed by
"Daily Quiz: Rank the Countries" and "Android and iOS".

No gold or orange, no emoji, high contrast.

    python3 scripts/build_og_image.py           # generate images/og/og-1200x630.png
    python3 scripts/build_og_image.py --check   # verify the PNG exists and is 1200x630
"""
from __future__ import annotations

import base64
import io
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_REL = pathlib.Path("images/og/og-1200x630.png")
ICON_REL = pathlib.Path("images/app-icon-1024.png")
CSS_REL = pathlib.Path("style.css")
FONT_WOFF2_REL = pathlib.Path("fonts/comfortaa/comfortaa-latin-700-normal.woff2")

WIDTH = 1200
HEIGHT = 630

LINE_1 = "Sorting Geography"
LINE_2 = "Daily Quiz: Rank the Countries"
LINE_3 = "Android and iOS"

SYSTEM_BOLD_FONTS = (
    "/System/Library/Fonts/Supplemental/Arial Rounded Bold.ttf",
    "/System/Library/Fonts/SFNSRounded.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)

SYSTEM_UI_FONTS = (
    "/System/Library/Fonts/SFNSRounded.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def read_palette(root: pathlib.Path = ROOT) -> dict[str, str]:
    """Read light-theme colour tokens from the first :root block in style.css."""
    css = (root / CSS_REL).read_text(encoding="utf-8")
    m = re.search(r":root\s*\{([^}]*)\}", css, re.S)
    scope = m.group(1) if m else css
    tokens: dict[str, str] = {}
    for name in ("primary", "on-primary", "surface-alt", "hi"):
        found = re.search(rf"--{re.escape(name)}\s*:\s*(#[0-9A-Fa-f]{{6}})\b", scope)
        if not found:
            raise SystemExit(f"{CSS_REL}: missing --{name} hex token in :root")
        tokens[name] = found.group(1)
    return tokens


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def blend(c1: tuple[int, int, int], c2: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return tuple(int(round(a * (1.0 - alpha) + b * alpha)) for a, b in zip(c1, c2))


def png_dimensions(path: pathlib.Path) -> tuple[int, int] | None:
    try:
        head = path.read_bytes()[:24]
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


def _woff2_to_ttf_bytes(woff2_path: pathlib.Path) -> bytes | None:
    """Decompress a .woff2 font to .ttf bytes using fontTools or woff2_decompress."""
    try:
        from fontTools.ttLib import TTFont  # type: ignore

        buf = io.BytesIO()
        tt = TTFont(str(woff2_path))
        tt.flavor = None
        tt.save(buf)
        return buf.getvalue()
    except Exception:
        pass

    decomp = shutil.which("woff2_decompress")
    if decomp:
        with tempfile.TemporaryDirectory(prefix="sg-woff2-") as td:
            src = pathlib.Path(td) / woff2_path.name
            shutil.copy2(woff2_path, src)
            r = subprocess.run([decomp, str(src)], capture_output=True)
            ttf = src.with_suffix(".ttf")
            if r.returncode == 0 and ttf.is_file():
                return ttf.read_bytes()
    return None


def _load_heading_font(root: pathlib.Path, size: int):
    from PIL import ImageFont  # type: ignore

    font_dir = root / FONT_WOFF2_REL.parent
    for ext in ("*.ttf", "*.otf"):
        for cand in sorted(font_dir.glob(ext)):
            return ImageFont.truetype(str(cand), size), str(cand.relative_to(root))

    woff2 = root / FONT_WOFF2_REL
    if woff2.is_file():
        ttf_bytes = _woff2_to_ttf_bytes(woff2)
        if ttf_bytes is not None:
            return ImageFont.truetype(io.BytesIO(ttf_bytes), size), str(FONT_WOFF2_REL)

    for sys_font in SYSTEM_BOLD_FONTS:
        if pathlib.Path(sys_font).is_file():
            return ImageFont.truetype(sys_font, size), f"fallback:{sys_font}"

    return ImageFont.load_default(), "fallback:default"


def _load_body_font(size: int, bold: bool = False):
    from PIL import ImageFont  # type: ignore

    candidates = SYSTEM_BOLD_FONTS if bold else SYSTEM_UI_FONTS
    for sys_font in candidates:
        if pathlib.Path(sys_font).is_file():
            try:
                return ImageFont.truetype(sys_font, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _render_with_pillow(root: pathlib.Path, out_path: pathlib.Path) -> str:
    from PIL import Image, ImageDraw  # type: ignore

    pal = read_palette(root)
    bg_rgb = hex_to_rgb(pal["primary"])            # #103A22 forest green
    fg_rgb = hex_to_rgb(pal["on-primary"])         # #F7F4EA warm parchment
    sub_rgb = hex_to_rgb(pal["surface-alt"])       # #E7E1CE soft parchment
    hi_rgb = hex_to_rgb(pal["hi"])                 # #146B3A brighter forest green

    line_subtle = blend(bg_rgb, hi_rgb, 0.45)
    ring_subtle = blend(bg_rgb, fg_rgb, 0.14)
    pill_fill = blend(bg_rgb, hi_rgb, 0.85)
    pill_border = blend(hi_rgb, fg_rgb, 0.32)

    img = Image.new("RGB", (WIDTH, HEIGHT), bg_rgb)
    draw = ImageDraw.Draw(img)

    # Subtle decorative meridian arcs on the far right (strictly forest green).
    for radius in (460, 560, 660):
        draw.ellipse(
            (WIDTH - radius + 180, HEIGHT // 2 - radius, WIDTH + radius + 180, HEIGHT // 2 + radius),
            outline=line_subtle,
            width=2,
        )

    # Crisp outer framing inset.
    draw.rounded_rectangle(
        (28, 28, WIDTH - 28, HEIGHT - 28),
        radius=28,
        outline=ring_subtle,
        width=2,
    )

    # Left: globe logo from images/app-icon-1024.png in a circular medallion.
    icon_path = root / ICON_REL
    if not icon_path.is_file():
        raise SystemExit(f"missing app icon: {icon_path}")
    icon_size = 336
    icon = Image.open(icon_path).convert("RGBA").resize((icon_size, icon_size), Image.Resampling.LANCZOS)

    mask = Image.new("L", (icon_size, icon_size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, icon_size - 1, icon_size - 1), fill=255)

    icon_x = 92
    icon_y = (HEIGHT - icon_size) // 2

    # Soft framing ring behind medallion.
    draw.ellipse(
        (icon_x - 10, icon_y - 10, icon_x + icon_size + 10, icon_y + icon_size + 10),
        outline=ring_subtle,
        width=3,
    )
    img.paste(icon, (icon_x, icon_y), mask)

    # Right: three-line typography stack.
    text_x = 486
    max_text_w = WIDTH - text_x - 72

    heading_size = 64
    heading_font, font_source = _load_heading_font(root, heading_size)
    while heading_size > 36:
        bbox = draw.textbbox((0, 0), LINE_1, font=heading_font)
        if (bbox[2] - bbox[0]) <= max_text_w:
            break
        heading_size -= 2
        heading_font, font_source = _load_heading_font(root, heading_size)

    sub_font = _load_body_font(31, bold=False)
    plat_font = _load_body_font(24, bold=True)

    # Measure vertical stack to center it cleanly alongside the medallion.
    b1 = draw.textbbox((0, 0), LINE_1, font=heading_font)
    h1 = b1[3] - b1[1]
    b2 = draw.textbbox((0, 0), LINE_2, font=sub_font)
    h2 = b2[3] - b2[1]
    b3 = draw.textbbox((0, 0), LINE_3, font=plat_font)
    w3 = b3[2] - b3[0]
    h3 = b3[3] - b3[1]

    pill_pad_x, pill_pad_y = 24, 12
    pill_h = h3 + 2 * pill_pad_y
    gap_12 = 26
    gap_2rule = 28
    gap_rule3 = 28
    total_h = h1 + gap_12 + h2 + gap_2rule + 3 + gap_rule3 + pill_h
    y = (HEIGHT - total_h) // 2

    draw.text((text_x, y - b1[1]), LINE_1, fill=fg_rgb, font=heading_font)
    y += h1 + gap_12

    draw.text((text_x, y - b2[1]), LINE_2, fill=sub_rgb, font=sub_font)
    y += h2 + gap_2rule

    draw.rounded_rectangle((text_x, y, text_x + 120, y + 3), radius=2, fill=pill_border)
    y += 3 + gap_rule3

    pill_w = w3 + 2 * pill_pad_x
    draw.rounded_rectangle(
        (text_x, y, text_x + pill_w, y + pill_h),
        radius=pill_h // 2,
        fill=pill_fill,
        outline=pill_border,
        width=2,
    )
    draw.text(
        (text_x + pill_pad_x - b3[0], y + pill_pad_y - b3[1]),
        LINE_3,
        fill=fg_rgb,
        font=plat_font,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG", optimize=True)
    return f"pillow ({font_source})"


def _svg_markup(root: pathlib.Path) -> str:
    pal = read_palette(root)
    icon_b64 = base64.b64encode((root / ICON_REL).read_bytes()).decode("ascii")
    woff2 = root / FONT_WOFF2_REL
    font_css = ""
    if woff2.is_file():
        font_b64 = base64.b64encode(woff2.read_bytes()).decode("ascii")
        font_css = (
            "@font-face { font-family: 'Comfortaa'; font-weight: 700; "
            f"src: url('data:font/woff2;base64,{font_b64}') format('woff2'); }}"
        )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
  <defs>
    <style>{font_css}</style>
    <clipPath id="globeClip"><circle cx="260" cy="315" r="168"/></clipPath>
  </defs>
  <rect width="{WIDTH}" height="{HEIGHT}" fill="{pal['primary']}"/>
  <rect x="28" y="28" width="{WIDTH - 56}" height="{HEIGHT - 56}" rx="28" fill="none" stroke="{pal['on-primary']}" stroke-opacity="0.14" stroke-width="2"/>
  <circle cx="260" cy="315" r="178" fill="none" stroke="{pal['on-primary']}" stroke-opacity="0.14" stroke-width="3"/>
  <image href="data:image/png;base64,{icon_b64}" x="92" y="147" width="336" height="336" clip-path="url(#globeClip)"/>
  <text x="486" y="255" fill="{pal['on-primary']}" font-family="Comfortaa, 'Arial Rounded MT Bold', sans-serif" font-size="60" font-weight="700">{LINE_1}</text>
  <text x="486" y="318" fill="{pal['surface-alt']}" font-family="system-ui, -apple-system, sans-serif" font-size="31" font-weight="500">{LINE_2}</text>
  <rect x="486" y="348" width="120" height="3" rx="2" fill="{pal['hi']}"/>
  <rect x="486" y="379" width="236" height="50" rx="25" fill="{pal['hi']}" stroke="{pal['on-primary']}" stroke-opacity="0.3" stroke-width="2"/>
  <text x="514" y="412" fill="{pal['on-primary']}" font-family="system-ui, -apple-system, sans-serif" font-size="24" font-weight="700">{LINE_3}</text>
</svg>
"""


def _render_via_svg(root: pathlib.Path, out_path: pathlib.Path) -> str:
    svg = _svg_markup(root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sg-og-") as td:
        svg_path = pathlib.Path(td) / "og.svg"
        svg_path.write_text(svg, encoding="utf-8")
        for tool, args in (
            ("rsvg-convert", ["-w", str(WIDTH), "-h", str(HEIGHT), "-o", str(out_path), str(svg_path)]),
            ("resvg", ["--width", str(WIDTH), "--height", str(HEIGHT), str(svg_path), str(out_path)]),
            ("inkscape", [str(svg_path), f"--export-filename={out_path}", f"--export-width={WIDTH}", f"--export-height={HEIGHT}"]),
        ):
            exe = shutil.which(tool)
            if exe:
                r = subprocess.run([exe, *args], capture_output=True, text=True)
                if r.returncode == 0 and png_dimensions(out_path) == (WIDTH, HEIGHT):
                    return f"svg:{tool}"
    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=str(out_path), output_width=WIDTH, output_height=HEIGHT)
        if png_dimensions(out_path) == (WIDTH, HEIGHT):
            return "svg:cairosvg"
    except Exception:
        pass
    raise SystemExit("Cannot build OG image: neither Pillow (PIL) nor an SVG->PNG converter (rsvg-convert/resvg/inkscape/cairosvg) is available")


def build(root: pathlib.Path = ROOT) -> tuple[pathlib.Path, str]:
    out_path = root / OUT_REL
    try:
        import PIL  # noqa: F401
    except ImportError:
        backend = _render_via_svg(root, out_path)
    else:
        backend = _render_with_pillow(root, out_path)
    dims = png_dimensions(out_path)
    if dims != (WIDTH, HEIGHT):
        raise SystemExit(f"{out_path}: produced {dims}, expected {WIDTH}x{HEIGHT}")
    return out_path, backend


def check(root: pathlib.Path = ROOT) -> list[str]:
    p = root / OUT_REL
    if not p.is_file():
        return [f"{OUT_REL}: missing; run scripts/build_og_image.py"]
    dims = png_dimensions(p)
    if dims != (WIDTH, HEIGHT):
        return [f"{OUT_REL}: dimensions are {dims}, expected {WIDTH}x{HEIGHT}"]
    return []


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        problems = check()
        if problems:
            print("og image check FAILED:")
            for b in problems:
                print("  " + b)
            sys.exit(1)
        print(f"ok   og image: {OUT_REL} ({WIDTH}x{HEIGHT})")
    else:
        path, backend = build()
        print(f"wrote {path.relative_to(ROOT)} ({WIDTH}x{HEIGHT}, {backend})")
