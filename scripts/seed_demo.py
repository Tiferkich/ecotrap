"""Наполнение базы демо-данными из уже скачанных фото.

Пример:
    .venv\\Scripts\\python.exe scripts/seed_demo.py
    .venv\\Scripts\\python.exe scripts/seed_demo.py --reset
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, ingest  # noqa: E402
from app.config import Settings  # noqa: E402
from app.detector import Detector  # noqa: E402
from app.rules import check_aggregate, load_rules  # noqa: E402
from app.timestamps import get_tz  # noqa: E402

# (папка с фото относительно data/raw, камера, сколько взять)
SOURCES = [
    ("inat/bear", "CAM-1", 8),
    ("inat/horse", "CAM-2", 8),
    ("inat/cow", "CAM-3", 6),
    ("inat/sheep", "CAM-4", 6),
    ("inat/bird", "CAM-2", 6),
    ("commons/person", "CAM-1", 15),
    ("commons/vehicle", "CAM-3", 6),
    ("commons/traps", "CAM-4", 8),
]

log = logging.getLogger("seed_demo")


def manifest_for(folder: Path, raw_dir: Path, settings: Settings) -> dict[str, dict[str, str]]:
    if "inat" in folder.parts:
        return ingest.read_manifest(raw_dir / "inat" / "manifest.csv")
    return ingest.read_manifest(folder / "manifest.csv")


def reset_storage(settings: Settings) -> None:
    """Удаляет базу и результаты обработки. Нужно, чтобы начать с чистой страницы."""
    for path in (settings.db_path, settings.db_path.with_name(settings.db_path.name + "-wal"),
                 settings.db_path.with_name(settings.db_path.name + "-shm")):
        path.unlink(missing_ok=True)
    for folder in (settings.processed_dir, settings.thumbs_dir):
        for file in folder.glob("*.jpg"):
            file.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Демо-набор для «Фотоловушки»")
    parser.add_argument("--reset", action="store_true", help="удалить базу и обработанные кадры")
    parser.add_argument(
        "--limit-scale", type=float, default=1.0, help="во сколько раз уменьшить набор"
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings.load()
    settings.ensure_dirs()
    if args.reset:
        reset_storage(settings)
        print("база и обработанные кадры очищены")

    detector = Detector(
        settings.model.weights_path,
        confidence=settings.model.confidence,
        iou=settings.model.iou,
        imgsz=settings.model.imgsz,
        device=settings.model.device,
    )
    rules = load_rules(settings.rules_path)
    raw_dir = settings.raw_dir
    tz = get_tz(settings.timezone)
    clock = time.perf_counter()

    with db.open_db(settings.db_path) as conn:
        db.init_db(conn)
        ingest.sync_cameras(conn, settings)

        total = ingest.IngestStats()
        for relative, camera_id, limit in SOURCES:
            folder = raw_dir / relative
            if not folder.is_dir():
                log.warning("нет папки %s — пропускаю", folder)
                continue
            files = ingest.iter_images(folder)
            if not files:
                log.warning("в %s нет картинок — пропускаю", folder)
                continue
            take = max(1, int(limit * args.limit_scale))
            manifest = manifest_for(folder, raw_dir, settings)
            stats = ingest.ingest_files(
                files[:take],
                camera_id,
                settings,
                detector,
                conn,
                manifest=manifest,
                rules=rules,
                tz=tz,
            )
            total.processed += stats.processed
            total.duplicates += stats.duplicates
            total.failed += stats.failed
            total.empty += stats.empty
            total.detections += stats.detections
            print(
                f"{relative:22s} -> {camera_id}: кадров {stats.processed}, "
                f"детекций {stats.detections}"
            )

        # check_aggregate уже вызывался внутри ingest_files, здесь только отчёт.
        alerts = check_aggregate(conn, rules, tz)
        counts = db.alert_counts(conn)
        summary = db.summary(conn, "1970-01-01T00:00:00+00:00")

    print(
        f"\nготово за {time.perf_counter() - clock:.0f} с: "
        f"кадров {total.processed}, детекций {total.detections}, "
        f"пустых {total.empty}, алертов сейчас {counts['open']}"
    )
    print(f"в базе: животных {summary['animals']}, людей и техники {summary['people_vehicles']}")
    if alerts:
        print("новые агрегированные алерты:")
        for alert in alerts:
            print(f"  [{alert['severity']}] {alert['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
