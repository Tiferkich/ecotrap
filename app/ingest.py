"""Конвейер обработки: файл -> детекции -> БД -> алерты.

Один и тот же код используют и веб-загрузка, и скрипты, иначе в проекте
появятся две разные обработки, которые начнут расходиться.
"""
from __future__ import annotations

import csv
import hashlib
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from . import db, render, timestamps
from . import rules as rules_mod
from .config import Settings, load_cameras
from .detector import Detector

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}


@dataclass
class IngestStats:
    processed: int = 0
    duplicates: int = 0
    failed: int = 0
    empty: int = 0
    detections: int = 0
    alerts: int = 0
    by_class: dict[str, int] = field(default_factory=dict)

    def add_detection(self, label_ru: str) -> None:
        self.by_class[label_ru] = self.by_class.get(label_ru, 0) + 1

    @property
    def images(self) -> int:
        return self.processed


def file_sha1(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def read_manifest(path: Path) -> dict[str, dict[str, str]]:
    """Манифест с атрибуцией: ключ — имя файла."""
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8", newline="") as fh:
        return {row["filename"]: row for row in csv.DictReader(fh)}


def iter_images(folder: Path) -> list[Path]:
    files = [
        path
        for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    ]
    return sorted(files)


def sync_cameras(conn, settings: Settings) -> int:
    """Переносит камеры из config/cameras.yaml в базу."""
    cameras = load_cameras(settings.cameras_path)
    for camera in cameras:
        db.upsert_camera(
            conn,
            camera_id=camera["id"],
            name=camera["name"],
            lat=camera["lat"],
            lon=camera["lon"],
            zone=camera["zone"],
            active=camera["active"],
        )
    return len(cameras)


def _ensure_camera(conn, camera_id: str) -> dict[str, Any]:
    camera = db.get_camera(conn, camera_id)
    if camera:
        return camera
    # Камеру могли не завести в конфиге — терять из-за этого кадр глупо.
    log.warning("камера %s не найдена в конфиге, создаю с зоной unknown", camera_id)
    db.upsert_camera(conn, camera_id, camera_id, None, None, "unknown", 1)
    return db.get_camera(conn, camera_id)  # type: ignore[return-value]


def ingest_files(
    paths: Iterable[Path],
    camera_id: str,
    settings: Settings,
    detector: Detector,
    conn,
    manifest: dict[str, dict[str, str]] | None = None,
    rules: rules_mod.Rules | None = None,
    tz=None,
    now: datetime | None = None,
) -> IngestStats:
    stats = IngestStats()
    manifest = manifest or {}
    tz = tz or timestamps.get_tz(settings.timezone)
    now = now or datetime.now(timezone.utc)
    camera = _ensure_camera(conn, camera_id)
    zone = camera.get("zone")

    for path in paths:
        try:
            _ingest_one(
                path, camera_id, zone, settings, detector, conn, manifest, rules, tz, now, stats
            )
        except Exception as exc:  # битый файл не должен ронять пачку
            stats.failed += 1
            log.warning("пропускаю %s: %s", path, exc)

    if rules is not None:
        try:
            stats.alerts += len(rules_mod.check_aggregate(conn, rules, tz, now))
        except Exception:
            log.exception("не удалось проверить агрегированные правила")

    return stats


def _ingest_one(
    path: Path,
    camera_id: str,
    zone: str | None,
    settings: Settings,
    detector: Detector,
    conn,
    manifest: dict[str, dict[str, str]],
    rules: rules_mod.Rules | None,
    tz,
    now: datetime,
    stats: IngestStats,
) -> None:
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(f"не картинка: {path.suffix}")

    sha1 = file_sha1(path)
    if db.image_exists(conn, sha1):
        stats.duplicates += 1
        log.debug("дубликат %s", path.name)
        return

    with Image.open(path) as img:
        width, height = img.size
        img.load()  # проверка, что файл не обрезан

    entry = manifest.get(path.name)
    taken_at, time_source = timestamps.resolve_taken_at(path, tz, entry)

    detections = detector.predict(path)
    processed_name = f"{sha1[:16]}.jpg"
    processed_rel = f"processed/{processed_name}"
    thumb_rel = f"thumbs/{processed_name}"
    out_width, out_height = render.annotate(
        path, detections, settings.processed_dir / processed_name, max_side=1600
    )
    render.thumbnail(settings.processed_dir / processed_name, settings.thumbs_dir / processed_name)

    image_id = db.insert_image(
        conn,
        camera_id=camera_id,
        sha1=sha1,
        path=processed_rel,
        thumb=thumb_rel,
        taken_at=timestamps.iso_utc(taken_at),
        time_source=time_source,
        width=out_width or width,
        height=out_height or height,
        n_detections=len(detections),
        processed_at=timestamps.iso_utc(now),
        source=(entry or {}).get("source") or ("iNaturalist" if entry else "upload"),
        credit=(entry or {}).get("credit"),
        license=(entry or {}).get("license"),
        source_url=(entry or {}).get("source_url"),
    )
    db.insert_detections(conn, image_id, [d.as_row() for d in detections])

    stats.processed += 1
    stats.detections += len(detections)
    if not detections:
        stats.empty += 1
    for detection in detections:
        stats.add_detection(detection.label_ru)

    if rules is not None and detections:
        image = {
            "id": image_id,
            "camera_id": camera_id,
            "taken_at": timestamps.iso_utc(taken_at),
        }
        rows = [
            {
                "class_name": d.label,
                "class_ru": d.label_ru,
                "group_name": d.group,
                "confidence": d.confidence,
            }
            for d in detections
        ]
        created = rules_mod.check_image(conn, rules, image, rows, zone, now)
        stats.alerts += len(created)
