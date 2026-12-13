"""Общие фикстуры тестов.

База у каждого теста своя (в tmp_path), конфиги читаются настоящие:
если сломается config/rules.yaml, тесты это заметят.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db  # noqa: E402
from app.config import Settings  # noqa: E402

CONFIG_DIR = ROOT / "config"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        data_dir=data,
        db_path=data / "test.db",
        cameras_path=CONFIG_DIR / "cameras.yaml",
        rules_path=CONFIG_DIR / "rules.yaml",
    )


@pytest.fixture()
def conn(settings: Settings):
    settings.ensure_dirs()
    connection = db.connect(settings.db_path)
    db.init_db(connection)
    yield connection
    connection.close()


@pytest.fixture()
def make_image(tmp_path: Path):
    def factory(size=(640, 480), color=(40, 90, 60), name: str | None = None) -> Path:
        target = tmp_path / (name or f"img-{uuid.uuid4().hex[:8]}.jpg")
        Image.new("RGB", size, color).save(target, "JPEG")
        return target

    return factory


@pytest.fixture()
def add_image(conn, cameras):
    def factory(
        *,
        sha1: str | None = None,
        camera_id: str = "CAM-1",
        taken_at: str = "2026-08-01T09:00:00+00:00",
        detections: tuple[tuple, ...] = (),
        path: str = "processed/test.jpg",
        time_source: str = "exif",
    ) -> int:
        image_id = db.insert_image(
            conn,
            camera_id=camera_id,
            sha1=sha1 or uuid.uuid4().hex,
            path=path,
            thumb="thumbs/test.jpg",
            taken_at=taken_at,
            time_source=time_source,
            width=640,
            height=480,
            n_detections=len(detections),
            processed_at=taken_at,
        )
        db.insert_detections(conn, image_id, [tuple(row) for row in detections])
        return image_id

    return factory


@pytest.fixture()
def cameras(conn):
    db.upsert_camera(conn, "CAM-1", "Кордон Северный", 56.05, 37.48, "protected")
    db.upsert_camera(conn, "CAM-2", "Полевая дорога", 56.04, 37.52, "buffer")
    return conn


BEAR_ROW = ("bear", "медведь", "animal", 0.90, 10, 10, 300, 300)
PERSON_ROW = ("person", "человек", "person", 0.90, 10, 10, 200, 200)
