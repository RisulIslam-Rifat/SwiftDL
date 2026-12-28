"""Generates all visual assets: extension icons + app icon (PNG/ICO).

Run:  python build/make_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = ROOT / "src" / "swiftdl" / "integration"


def draw_icon(size: int) -> Image.Image:
    """Dark rounded square, blue gradient, bold white down-arrow + speed bars."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # background: vertical gradient #2b6fe0 -> #163a7a with rounded corners
    top, bottom = (43, 111, 224), (18, 48, 108)
    radius = max(2, size // 5)
    for y in range(size):
        t = y / max(1, size - 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        d.line([(0, y), (size, y)], fill=c + (255,))
    # round the corners by stamping transparency
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    img.putalpha(mask)

    d = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    u = size / 16.0  # unit

    # arrow shaft
    shaft_w = max(1, int(3.2 * u))
    x0 = int(8 * u - shaft_w / 2)
    d.rectangle([x0, int(3 * u), x0 + shaft_w, int(9.5 * u)], fill=white)

    # arrow head (triangle)
    head_w = 8.4 * u
    cx = 8 * u
    d.polygon(
        [
            (cx, 13.2 * u),
            (cx - head_w / 2, 8.6 * u),
            (cx + head_w / 2, 8.6 * u),
        ],
        fill=white,
    )
    return img


def main() -> None:
    for sub in ("extension_chromium", "extension_firefox"):
        out = ICON_DIR / sub / "icons"
        out.mkdir(parents=True, exist_ok=True)
        for s in (16, 48, 128):
            draw_icon(s).save(out / f"icon{s}.png")

    # application icon
    app_icon = ROOT / "build" / "swiftdl_icon.png"
    app_icon.parent.mkdir(parents=True, exist_ok=True)
    big = draw_icon(256)
    big.save(app_icon)
    ico = ROOT / "build" / "swiftdl.ico"
    big.save(ico, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {app_icon} and {ico}")
    for sub in ("extension_chromium", "extension_firefox"):
        print(f"icons -> {ICON_DIR / sub / 'icons'}")


if __name__ == "__main__":
    main()
