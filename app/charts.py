"""Графики для дашборда.

Строим на сервере и кэшируем PNG: дашборд работает без интернета и без
JS-библиотек. Ключ кэша считается по данным, поэтому после новой загрузки
картинка перерисовывается сама.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # без GUI: сервер всё равно рисует в файл

import matplotlib.pyplot as plt  # noqa: E402  (после matplotlib.use)

from . import db  # noqa: E402
from .config import Settings  # noqa: E402
from .timestamps import get_tz, iso_utc, to_local  # noqa: E402

log = logging.getLogger(__name__)

BG = "#16211b"
TEXT = "#d8e4dc"
MUTED = "#8ba497"
GRID = "#26372d"
ACCENT = "#7fd1a0"
DANGER = "#e2796b"
WARN = "#e0b25c"

_lock = threading.Lock()


def _style_axes(axis) -> None:
    axis.set_facecolor(BG)
    for side in ("top", "right"):
        axis.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axis.spines[side].set_color(GRID)
    axis.tick_params(colors=MUTED, labelsize=9, length=0)
    axis.grid(axis="y", color=GRID, linewidth=0.8, alpha=0.6)
    axis.set_axisbelow(True)


def _cache_path(settings: Settings, name: str, payload: dict) -> Path:
    digest = hashlib.md5(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:10]
    folder = settings.cache_dir / "charts"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{name}-{digest}.png"


def _empty_plot(axis, message: str) -> None:
    _style_axes(axis)
    axis.set_xticks([])
    axis.set_yticks([])
    axis.grid(False)
    axis.text(0.5, 0.5, message, ha="center", va="center", color=MUTED, fontsize=12)


def _window_start(now: datetime, days: int) -> datetime:
    if days <= 0:
        return datetime(1970, 1, 1, tzinfo=timezone.utc)
    return now - timedelta(days=days)


def activity_png(
    conn,
    settings: Settings,
    days: int = 90,
    camera_id: str | None = None,
) -> Path:
    tz = get_tz(settings.timezone)
    now = datetime.now(timezone.utc)
    start = _window_start(now, days)
    rows = db.detections_window(conn, iso_utc(start), iso_utc(now), camera_id)

    animals = [0] * 24
    people = [0] * 24
    for row in rows:
        local = to_local(row["taken_at"], tz)
        if local is None:
            continue
        if row["group_name"] == "animal":
            animals[local.hour] += 1
        else:
            people[local.hour] += 1

    cache = _cache_path(
        settings,
        "activity",
        {"days": days, "camera": camera_id, "animals": animals, "people": people},
    )
    if cache.exists():
        return cache

    with _lock:
        fig, axis = plt.subplots(figsize=(7.2, 3.1), dpi=110)
        fig.patch.set_facecolor(BG)
        _style_axes(axis)
        if not any(animals) and not any(people):
            _empty_plot(axis, "пока нет детекций за этот период")
        else:
            hours = list(range(24))
            width = 0.42
            axis.bar(
                [h - width / 2 for h in hours],
                animals,
                width=width,
                color=ACCENT,
                label="животные",
            )
            axis.bar(
                [h + width / 2 for h in hours],
                people,
                width=width,
                color=DANGER,
                label="люди и техника",
            )
            axis.set_xticks([0, 3, 6, 9, 12, 15, 18, 21])
            axis.set_xlim(-1, 24)
            axis.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(5, integer=True))
            axis.legend(
                loc="upper right",
                frameon=False,
                fontsize=9,
                labelcolor=TEXT,
            )
        fig.tight_layout(pad=0.6)
        fig.savefig(cache, facecolor=BG)
        plt.close(fig)
    return cache


def species_png(
    conn,
    settings: Settings,
    days: int = 90,
    limit: int = 8,
) -> Path:
    now = datetime.now(timezone.utc)
    rows = db.species_counts(conn, iso_utc(_window_start(now, days)), limit)
    payload = {"days": days, "rows": [[row["class_name"], row["n"]] for row in rows]}
    cache = _cache_path(settings, "species", payload)
    if cache.exists():
        return cache

    with _lock:
        fig, axis = plt.subplots(figsize=(7.2, 3.1), dpi=110)
        fig.patch.set_facecolor(BG)
        if not rows:
            _empty_plot(axis, "пока нет данных по видам")
        else:
            _style_axes(axis)
            names = [row["class_ru"] for row in rows][::-1]
            counts = [row["n"] for row in rows][::-1]
            axis.barh(names, counts, color=ACCENT, height=0.62)
            axis.grid(axis="y", visible=False)
            axis.grid(axis="x", color=GRID, linewidth=0.8, alpha=0.6)
            for index, value in enumerate(counts):
                axis.text(value, index, f" {value}", va="center", color=TEXT, fontsize=9)
            axis.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(5, integer=True))
        fig.tight_layout(pad=0.6)
        fig.savefig(cache, facecolor=BG)
        plt.close(fig)
    return cache
