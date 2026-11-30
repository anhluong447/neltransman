"""Generate Set-of-Mark (SoM) annotated manga sample pages for Phase 0 agy benchmarking."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DATA_DIR = Path(__file__).resolve().parent / "data"


def _load_font(size: int) -> ImageFont.ImageFont:
    for candidate in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_som_boxes(
    image: Image.Image,
    boxes: list[tuple[int, int, int, int, int]],
    *,
    color: tuple[int, int, int] = (220, 38, 38),
) -> Image.Image:
    annotated = image.copy().convert("RGB")
    draw = ImageDraw.Draw(annotated)
    font = _load_font(20)
    width, height = annotated.size

    for box_id, x1, y1, x2, y2 in boxes:
        draw.rectangle([x1, y1, x2, y2], outline=color, width=3)
        label = f"[{box_id}]"
        text_bbox = draw.textbbox((0, 0), label, font=font)
        tw = text_bbox[2] - text_bbox[0]
        th = text_bbox[3] - text_bbox[1]
        pad_x, pad_y = 6, 3

        lx = max(2, min(x1, width - tw - 2 * pad_x - 2))
        ly = y1 - th - 2 * pad_y - 2
        if ly < 2:
            ly = min(height - th - 2 * pad_y - 2, y2 + 2)

        draw.rectangle([lx, ly, lx + tw + 2 * pad_x, ly + th + 2 * pad_y], fill=color)
        draw.text((lx + pad_x, ly + pad_y - 1), label, fill=(255, 255, 255), font=font)

    return annotated


def main() -> None:
    src_path = DATA_DIR / "sample_page_01.jpg"
    if not src_path.exists():
        raise FileNotFoundError(f"Missing sample page at {src_path}")

    full_img = Image.open(src_path).convert("RGB")

    # Left page (x: 0..827, y: 0..1170) — 6 boxes in right-to-left reading order
    left_page = full_img.crop((0, 0, 827, 1170))
    page1_boxes = [
        (1, 622, 68, 750, 224),
        (2, 506, 58, 592, 185),
        (3, 522, 315, 622, 455),
        (4, 282, 76, 346, 216),
        (5, 102, 115, 192, 232),
        (6, 82, 490, 352, 660),
    ]
    page1_som = _draw_som_boxes(left_page, page1_boxes)
    page1_out = DATA_DIR / "sample_page_01_som.jpg"
    page1_som.save(page1_out, quality=92)

    # Top half of right page (x: 827..1654, y: 0..640) — 4 boxes in R->L reading order
    right_top = full_img.crop((827, 0, 1654, 640))
    page2_boxes = [
        (1, 572, 50, 728, 232),
        (2, 68, 60, 196, 232),
        (3, 578, 442, 722, 575),
        (4, 278, 442, 392, 598),
    ]
    page2_som = _draw_som_boxes(right_top, page2_boxes)
    page2_out = DATA_DIR / "sample_page_02_som.jpg"
    page2_som.save(page2_out, quality=92)

    print(f"Saved {page1_out} ({page1_som.size})")
    print(f"Saved {page2_out} ({page2_som.size})")


if __name__ == "__main__":
    main()
