"""Время кадра.

Источники и приоритет:
1) iNaturalist (time_observed_at / observed_on) — если кадр пришёл из манифеста;
2) EXIF DateTimeOriginal;
3) дата-время в имени файла (IMG_20240115_183012);
4) mtime файла.

Наружу отдаём UTC с таймзоной, в интерфейсе показываем локальное время.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image

EXIF_DATETIME_ORIGINAL = 36867
EXIF_DATETIME = 306

_FILENAME_PATTERNS = (
    re.compile(r"(?P<date>\d{8})[_-](?P<time>\d{6})"),
    re.compile(r"(?P<date>\d{4}-\d{2}-\d{2})[ _T](?P<time>\d{2}[-:]\d{2}[-:]\d{2})"),
)


def get_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:  # битая таймзона — не повод падать на каждом кадре
        return ZoneInfo("UTC")


def iso_utc(value: datetime) -> str:
    """Единый формат хранения: строки сравниваются лексикографически."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def to_local(value: datetime | str | None, tz: ZoneInfo) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = parse_iso(value)
        if value is None:
            return None
    return value.astimezone(tz)


def parse_exif(path: Path) -> datetime | None:
    """EXIF без таймзоны — считаем, что камера писала локальное время."""
    try:
        with Image.open(path) as img:
            exif = img.getexif()
    except Exception:
        return None
    raw = exif.get(EXIF_DATETIME_ORIGINAL) or exif.get(EXIF_DATETIME)
    if not raw:
        return None
    return _parse_exif_string(str(raw))


def _parse_exif_string(raw: str) -> datetime | None:
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw.strip(), fmt)
        except ValueError:
            continue
    return None


def parse_filename(name: str) -> datetime | None:
    for pattern in _FILENAME_PATTERNS:
        match = pattern.search(name)
        if not match:
            continue
        date_part = re.sub(r"\D", "", match.group("date"))
        time_part = re.sub(r"\D", "", match.group("time"))
        try:
            return datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
        except ValueError:
            continue
    return None


def from_manifest(entry: dict[str, Any] | None, tz: ZoneInfo) -> tuple[datetime | None, str]:
    """Время из записи манифеста (iNaturalist или Commons)."""
    if not entry:
        return None, ""
    stamp = parse_iso(entry.get("time_observed_at"))
    if stamp is not None:
        return stamp, "manifest"
    observed = entry.get("observed_on")
    if observed:
        try:
            day = datetime.strptime(str(observed), "%Y-%m-%d")
        except ValueError:
            day = None
        if day is not None:
            # Время наблюдения в таких записях не указано — ставим полдень.
            return day.replace(hour=12, tzinfo=tz), "manifest-date"
    return None, ""


def resolve_taken_at(
    path: Path,
    tz: ZoneInfo,
    manifest_entry: dict[str, Any] | None = None,
) -> tuple[datetime, str]:
    """Возвращает (UTC-время, источник). Падает только если файла нет."""
    stamp, source = from_manifest(manifest_entry, tz)
    if stamp is not None:
        return stamp.astimezone(timezone.utc), source

    exif_stamp = parse_exif(path)
    if exif_stamp is not None:
        return exif_stamp.replace(tzinfo=tz).astimezone(timezone.utc), "exif"

    name_stamp = parse_filename(path.name)
    if name_stamp is not None:
        return name_stamp.replace(tzinfo=tz).astimezone(timezone.utc), "filename"

    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return mtime, "mtime"


def noon_local(tz: ZoneInfo) -> datetime:
    """Полдень по местному времени — заглушка, когда время кадра неизвестно."""
    return datetime.now(tz).replace(hour=12, minute=0, second=0, microsecond=0)


def in_night_window(local_dt: datetime, night_start: int, night_end: int) -> bool:
    """Ночное окно может пересекать полночь: [21, 6) — это 21-23 и 0-5."""
    hour = local_dt.hour
    if night_start == night_end:
        return False
    if night_start < night_end:
        return night_start <= hour < night_end
    return hour >= night_start or hour < night_end
