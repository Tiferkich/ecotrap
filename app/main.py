"""Сборка приложения и фоновая проверка правил."""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import api, db, ingest, web
from .config import Settings
from .detector import Detector
from .rules import check_aggregate, load_rules
from .timestamps import get_tz

log = logging.getLogger(__name__)

RULE_INTERVAL_SECONDS = 600


def check_rules_once(settings: Settings) -> int:
    with db.open_db(settings.db_path) as conn:
        rules = load_rules(settings.rules_path)
        alerts = check_aggregate(conn, rules, get_tz(settings.timezone))
    if alerts:
        log.info("фоновая проверка добавила алертов: %s", len(alerts))
    return len(alerts)


async def _rule_loop(settings: Settings) -> None:
    while True:
        await asyncio.sleep(RULE_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(check_rules_once, settings)
        except Exception:  # цикл не должен умирать из-за одной ошибки
            log.exception("фоновая проверка правил упала")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.load()
    settings.ensure_dirs()
    # Ultralytics по умолчанию пишет настройки в %APPDATA%. В проекте это
    # лишняя папка, поэтому уводим её в data/cache.
    os.environ.setdefault("YOLO_CONFIG_DIR", str(settings.cache_dir / "ultralytics"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with db.open_db(settings.db_path) as conn:
            db.init_db(conn)
            ingest.sync_cameras(conn, settings)
        task = asyncio.create_task(_rule_loop(settings))
        log.info("запуск: %s", settings.db_path)
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title=settings.title, lifespan=lifespan)
    app.state.settings = settings
    app.state.detector = Detector(
        settings.model.weights_path,
        confidence=settings.model.confidence,
        iou=settings.model.iou,
        imgsz=settings.model.imgsz,
        device=settings.model.device,
    )
    app.mount(
        "/static",
        StaticFiles(directory=str(Path(__file__).parent / "static")),
        name="static",
    )
    app.include_router(web.router)
    app.include_router(api.router)
    return app
