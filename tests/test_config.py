from __future__ import annotations

import pytest

from app.config import ConfigError, ModelConfig, Settings, load_cameras


def test_settings_from_project_config():
    settings = Settings.load()
    assert settings.timezone == "Europe/Moscow"
    assert settings.model.name == "yolov8n.pt"
    assert settings.db_path.name == "ecotrap.db"
    assert settings.upload_limit_mb == 25


def test_cameras_config():
    settings = Settings.load()
    cameras = load_cameras(settings.cameras_path)
    assert len(cameras) == 4
    assert {camera["zone"] for camera in cameras} == {"protected", "buffer"}
    assert all(camera["id"].startswith("CAM-") for camera in cameras)


def test_invalid_confidence_rejected():
    with pytest.raises(ConfigError):
        ModelConfig(confidence=1.4)


def test_invalid_iou_rejected():
    with pytest.raises(ConfigError):
        ModelConfig(iou=0)


def test_unknown_zone_rejected(tmp_path):
    path = tmp_path / "cameras.yaml"
    path.write_text("cameras:\n  - id: A\n    zone: forbidden\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_cameras(path)


def test_camera_without_id_rejected(tmp_path):
    path = tmp_path / "cameras.yaml"
    path.write_text("cameras:\n  - name: без id\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_cameras(path)
