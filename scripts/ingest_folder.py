"""Загрузка папки с кадрами в базу.

Пример:
    .venv\\Scripts\\python.exe scripts/ingest_folder.py --source data/raw/inat/bear --camera CAM-1
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Запускаем из scripts/, поэтому корень проекта добавляем в путь руками.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, ingest  # noqa: E402
from app.config import Settings  # noqa: E402
from app.detector import Detector  # noqa: E402
from app.rules import load_rules  # noqa: E402
from app.timestamps import get_tz  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Обработать папку с кадрами")
    parser.add_argument("--source", required=True, help="папка с картинками")
    parser.add_argument("--camera", required=True, help="id камеры, например CAM-1")
    parser.add_argument("--limit", type=int, default=0, help="сколько файлов взять (0 — все)")
    parser.add_argument("--manifest", default="", help="CSV с атрибуцией (по умолчанию ищем рядом)")
    parser.add_argument("--no-rules", action="store_true", help="не считать алерты")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    source = Path(args.source)
    if not source.is_dir():
        print(f"нет папки {source}")
        return 2

    settings = Settings.load()
    settings.ensure_dirs()
    detector = Detector(
        settings.model.weights_path,
        confidence=settings.model.confidence,
        iou=settings.model.iou,
        imgsz=settings.model.imgsz,
        device=settings.model.device,
    )

    manifest_path = Path(args.manifest) if args.manifest else source / "manifest.csv"
    manifest = ingest.read_manifest(manifest_path)
    files = ingest.iter_images(source)
    if args.limit:
        files = files[: args.limit]
    if not files:
        print(f"в {source} нет картинок")
        return 1

    rules = None if args.no_rules else load_rules(settings.rules_path)
    with db.open_db(settings.db_path) as conn:
        db.init_db(conn)
        ingest.sync_cameras(conn, settings)
        stats = ingest.ingest_files(
            files,
            args.camera,
            settings,
            detector,
            conn,
            manifest=manifest,
            rules=rules,
            tz=get_tz(settings.timezone),
        )

    print(
        f"обработано {stats.processed}, дубликатов {stats.duplicates}, "
        f"ошибок {stats.failed}, пустых {stats.empty}, "
        f"детекций {stats.detections}, алертов {stats.alerts}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
