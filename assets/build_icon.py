"""Build raster icons from assets/icon.svg: icon.ico plus the extension PNG set.

Self-contained: locates Inkscape, renders the vector master and writes every
raster asset the app and both browser extensions consume. Idempotent.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "assets" / "icon.svg"

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICO_RENDER = 1024
ICO_PAD = 0.02

EXT_SIZES = (16, 32, 48, 128)
EXT_PAD = 0.02
EXT_PROBE = 256
EXT_DIRS = (ROOT / "extension" / "chrome", ROOT / "extension" / "firefox")

def find_inkscape() -> Path:
    candidates = []
    override = os.environ.get("INKSCAPE")
    if override:
        candidates.append(Path(override))
    for name in ("inkscape", "inkscape.com"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for env, tail in (
        ("ProgramFiles", ("Inkscape", "bin", "inkscape.com")),
        ("ProgramFiles(x86)", ("Inkscape", "bin", "inkscape.com")),
        ("LOCALAPPDATA", ("Programs", "Inkscape", "bin", "inkscape.com")),
    ):
        base = os.environ.get(env)
        if base:
            candidates.append(Path(base).joinpath(*tail))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    tried = "\n  ".join(str(item) for item in candidates) or "  (none)"
    raise SystemExit(
        f"Inkscape not found. Tried:\n  {tried}\n"
        "Set INKSCAPE=<path to inkscape.com> to override."
    )


_ROOT_TAG = re.compile(r"<svg\b[^>]*>", re.DOTALL)


def square_svg(area: tuple[float, float, float, float], side: int) -> str:
    text = SVG.read_text(encoding="utf-8")
    match = _ROOT_TAG.search(text)
    if not match:
        raise SystemExit("icon.svg: root <svg> tag not found")
    tag = match.group(0)
    x0, y0, x1, y1 = area
    replacements = (
        ("width", f'width="{side}"'),
        ("height", f'height="{side}"'),
        (
            "viewBox",
            f'viewBox="{x0:.4f} {y0:.4f} {x1 - x0:.4f} {y1 - y0:.4f}"',
        ),
    )
    for name, replacement in replacements:
        tag, count = re.subn(
            rf'\b{name}="[^"]*"', replacement, tag, count=1
        )
        if count != 1:
            raise SystemExit(f"icon.svg: root <svg> has no {name} attribute")
    result = text[: match.start()] + tag + text[match.end() :]
    ET.fromstring(result)
    return result


def render_svg(svg_path: Path, width: int, height: int | None = None) -> Image.Image:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "render.png"
        cmd = [
            str(find_inkscape()),
            str(svg_path),
            "--export-type=png",
            f"--export-filename={out}",
            f"--export-width={width}",
            "--export-background-opacity=0",
        ]
        if height is not None:
            cmd.append(f"--export-height={height}")
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(
                f"Inkscape failed ({proc.returncode}):\n{proc.stderr.strip()}"
            )
        with Image.open(out) as img:
            return img.convert("RGBA").copy()


def render_square(
    area: tuple[float, float, float, float], side: int
) -> Image.Image:
    with tempfile.TemporaryDirectory() as tmp:
        square = Path(tmp) / "square.svg"
        square.write_text(square_svg(area, side), encoding="utf-8")
        return render_svg(square, side, side)


def check_frame(frame: Image.Image, size: int) -> float:
    bbox = frame.split()[-1].getbbox()
    if not bbox:
        raise SystemExit(f"{size}px frame is fully transparent")
    x0, y0, x1, y1 = bbox
    return max(x1 - x0, y1 - y0) / size


def check_geometry(frame: Image.Image, size: int, pad: float) -> float:
    coverage = check_frame(frame, size)
    bbox = frame.split()[-1].getbbox()
    if bbox[0] < 1 or bbox[1] < 1 or bbox[2] > size - 1 or bbox[3] > size - 1:
        raise SystemExit(f"{size}px frame touches the edge: {bbox}")
    expected = 1 - 2 * pad
    if abs(coverage - expected) > 0.03:
        raise SystemExit(
            f"{size}px geometry: coverage {coverage:.3f} != {expected:.3f}"
        )
    return coverage


def read_viewbox() -> tuple[float, float, float, float]:
    root = ET.parse(SVG).getroot()
    values = root.attrib["viewBox"].replace(",", " ").split()
    vx, vy, vw, vh = (float(value) for value in values)
    return vx, vy, vw, vh

def square_area(
    page: Image.Image, bbox: tuple, pad: float
) -> tuple[float, float, float, float]:
    vx, vy, vw, vh = read_viewbox()
    pw, ph = page.size
    x0, y0, x1, y1 = bbox
    ux0, uy0 = vx + x0 / pw * vw, vy + y0 / ph * vh
    ux1, uy1 = vx + x1 / pw * vw, vy + y1 / ph * vh
    cx, cy = (ux0 + ux1) / 2, (uy0 + uy1) / 2
    side = max(ux1 - ux0, uy1 - uy0) / (1 - 2 * pad)
    return (cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2)


def square_canvas(img: Image.Image, pad: float) -> Image.Image:
    bbox = img.split()[-1].getbbox()
    if bbox:
        img = img.crop(bbox)
    side = max(img.size)
    inner = int(side * (1 - 2 * pad))
    scale = min(inner / img.width, inner / img.height)
    w, h = round(img.width * scale), round(img.height * scale)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.alpha_composite(
        img.resize((w, h), Image.LANCZOS), ((side - w) // 2, (side - h) // 2)
    )
    return canvas


def main() -> int:
    page = render_svg(SVG, ICO_RENDER)
    bbox = page.split()[-1].getbbox() or (0, 0, *page.size)

    canvas = square_canvas(page, ICO_PAD)
    canvas.resize((256, 256), Image.LANCZOS).save(
        ROOT / "icon.ico",
        format="ICO",
        sizes=[(size, size) for size in ICO_SIZES],
    )

    area = square_area(page, bbox, EXT_PAD)
    probe = check_geometry(render_square(area, EXT_PROBE), EXT_PROBE, EXT_PAD)
    written: list[tuple[Path, str]] = [(ROOT / "icon.ico", "7 frames")]
    for size in EXT_SIZES:
        frame = render_square(area, size)
        check_frame(frame, size)
        name = "icon.png" if size == 128 else f"icon-{size}.png"
        for folder in EXT_DIRS:
            target = folder / name
            frame.save(target, optimize=True)
            written.append((target, f"{size}x{size}"))

    for path, note in written:
        rel = path.relative_to(ROOT).as_posix()
        print(f"{rel:<38} {note:<9} {path.stat().st_size:>7} B")
    print(f"geometry probe {EXT_PROBE}px: coverage={probe:.3f}")
    print("icon.ico frames:", sorted(Image.open(ROOT / "icon.ico").info["sizes"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
