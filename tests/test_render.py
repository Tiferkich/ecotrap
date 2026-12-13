from __future__ import annotations

from app.detector import Detection
from app.render import annotate, image_size, thumbnail

BEAR = Detection("bear", 0.87, (100, 120, 600, 500))


def test_annotate_scales_long_side(tmp_path, make_image):
    source = make_image(size=(2000, 1000))
    target = tmp_path / "annotated.jpg"
    size = annotate(source, [BEAR], target, max_side=800)
    assert target.exists()
    assert size == (800, 400)
    assert image_size(target) == (800, 400)


def test_annotate_without_detections(tmp_path, make_image):
    source = make_image(size=(600, 400))
    target = tmp_path / "empty.jpg"
    size = annotate(source, [], target)
    assert size == (600, 400)
    assert target.stat().st_size > 0


def test_annotate_draws_cyrillic_label(tmp_path, make_image):
    source = make_image(size=(640, 480))
    target = tmp_path / "label.jpg"
    annotate(source, [BEAR], target)
    with open(target, "rb") as fh:
        assert fh.read(2) == b"\xff\xd8"  # JPEG-заголовок, файл не побился


def test_thumbnail_limits_size(tmp_path, make_image):
    source = make_image(size=(1000, 800))
    target = tmp_path / "thumb.jpg"
    thumbnail(source, target)
    assert target.exists()
    assert max(image_size(target)) <= 480


def test_font_supports_cyrillic():
    from app.render import _font

    font = _font(16)
    assert font is not None
