"""Зависимости FastAPI: одно соединение с базой на запрос."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from fastapi import Request

from . import db
from .config import Settings
from .detector import Detector


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_detector(request: Request) -> Detector:
    return request.app.state.detector


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    settings: Settings = request.app.state.settings
    with db.open_db(settings.db_path) as conn:
        yield conn
