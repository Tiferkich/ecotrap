"""Отрисовка рамок и превью.

PIL, а не OpenCV: нужна только картинка и текст, а шрифт с кириллицей
уже лежит внутри matplotlib — его и берём, чтобы не тащить ttf в репозиторий.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .detector import Detection

log = logging.getLogger(__name__)

BOX_COLORS = {
    "animal": (126, 209, 160),
    "person": (226, 121, 107),
    "vehicle": (224, 178, 92),
}
THUMB_SIZE = (480, 480)


@lru_cache(maxsize=6)
def _font(size: int):
    """TrueType с кириллицей. Если ничего не нашли — стандартный bitmap."""
    candidates = []
    try:
        import matplotlib

        candidates.append(
            Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"
        )
    except Exception as exc:  # matplotlib может отсутствовать в урезанной установке
        log.debug("не нашёл шрифт matplotlib: %s", exc)
    candidates += [
        Path("C:/Windows/Fonts/segoeui.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for candidate in candidates:
        if candidate.exists():
            try:
                return ImageFont.truetype(str(candidate), size)
            except OSError:
                continue
    return ImageFont.load_default()


def image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        return img.size


def annotate(
    source: Path,
    detections: list[Detection],
    target: Path,
    max_side: int = 1600,
) -> tuple[int, int]:
    """Рисует рамки и подписи, сохраняет JPEG. Возвращает размер результата."""
    with Image.open(source) as img:
        image = img.convert("RGB")

    width, height = image.size
    scale = 1.0
    longest = max(width, height)
    if longest > max_side:
        scale = max_side / longest
        image = image.resize((int(width * scale), int(height * scale)), Image.LANCZOS)

    draw = ImageDraw.Draw(image)
    line = max(2, min(image.size) // 300)
    font = _font(max(14, min(image.size) // 40))

    for detection in detections:
        x1, y1, x2, y2 = (int(v * scale) for v in detection.box)
        color = BOX_COLORS.get(detection.group, (200, 200, 200))
        draw.rectangle([x1, y1, x2, y2], outline=color, width=line)

        text = f"{detection.label_ru} {detection.confidence:.2f}"
        text_box = draw.textbbox((0, 0), text, font=font)
        text_w = text_box[2] - text_box[0] + 8
        text_h = text_box[3] - text_box[1] + 6
        # Подпись над рамкой, но не за пределами кадра.
        label_y = y1 - text_h if y1 - text_h > 0 else y2
        draw.rectangle([x1, label_y, x1 + text_w, label_y + text_h], fill=color)
        draw.text((x1 + 4, label_y + 3), text, fill=(16, 23, 19), font=font)

    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, "JPEG", quality=85, optimize=True)
    return image.size


def thumbnail(source: Path, target: Path, size: tuple[int, int] = THUMB_SIZE) -> None:
    with Image.open(source) as img:
        image = img.convert("RGB")
        image.thumbnail(size, Image.LANCZOS)
        target.parent.mkdir(parents=True, exist_ok=True)
        image.save(target, "JPEG", quality=82, optimize=True)
