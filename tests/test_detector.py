from __future__ import annotations

from pathlib import Path

import pytest

from app.detector import ALLOWED, Detector, ModelNotReady, group_of

WEIGHTS = Path(__file__).resolve().parent.parent / "models" / "yolov8n.pt"


def test_class_groups():
    assert group_of("bear") == "animal"
    assert group_of("person") == "person"
    assert group_of("car") == "vehicle"
    assert group_of("zebra") == "animal"


def test_allowed_classes_cover_animals():
    animals = (
        "bird", "cat", "dog", "horse", "sheep",
        "cow", "elephant", "bear", "zebra", "giraffe",
    )
    for label in animals:
        assert label in ALLOWED


def test_missing_weights_raises(tmp_path):
    detector = Detector(tmp_path / "nope.pt")
    assert not detector.ready
    with pytest.raises(ModelNotReady):
        detector.predict(tmp_path / "image.jpg")


@pytest.mark.slow
def test_real_model_smoke(make_image):
    if not WEIGHTS.exists():
        pytest.skip("нет весов yolov8n.pt")
    detector = Detector(WEIGHTS)
    detections = detector.predict(make_image(size=(320, 240)))
    assert isinstance(detections, list)
    for detection in detections:
        assert detection.label in ALLOWED
        x1, y1, x2, y2 = detection.box
        assert 0 <= x1 < x2 <= 319
        assert 0 <= y1 < y2 <= 239
