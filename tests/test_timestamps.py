from __future__ import annotations

from datetime import datetime, timezone

from PIL import Image

from app import timestamps

MOSCOW = timestamps.get_tz("Europe/Moscow")


def make_exif_image(path, value="2024:05:01 12:30:00"):
    image = Image.new("RGB", (80, 60), (20, 20, 20))
    exif = Image.Exif()
    exif[timestamps.EXIF_DATETIME_ORIGINAL] = value
    image.save(path, "JPEG", exif=exif)
    return path


def test_exif_datetime(tmp_path):
    path = make_exif_image(tmp_path / "shot.jpg")
    parsed = timestamps.parse_exif(path)
    assert parsed == datetime(2024, 5, 1, 12, 30)
    stamp, source = timestamps.resolve_taken_at(path, MOSCOW)
    assert source == "exif"
    # 12:30 по Москве — это 09:30 UTC.
    assert stamp == datetime(2024, 5, 1, 9, 30, tzinfo=timezone.utc)


def test_manifest_time_wins_over_exif(tmp_path):
    path = make_exif_image(tmp_path / "shot.jpg")
    entry = {"time_observed_at": "2025-06-01T10:00:00+03:00"}
    stamp, source = timestamps.resolve_taken_at(path, MOSCOW, entry)
    assert source == "manifest"
    assert stamp == datetime(2025, 6, 1, 7, 0, tzinfo=timezone.utc)


def test_manifest_date_only_becomes_noon(tmp_path):
    path = tmp_path / "plain.jpg"
    Image.new("RGB", (20, 20)).save(path)
    stamp, source = timestamps.resolve_taken_at(path, MOSCOW, {"observed_on": "2025-06-01"})
    assert source == "manifest-date"
    assert stamp == datetime(2025, 6, 1, 9, 0, tzinfo=timezone.utc)


def test_filename_fallback(tmp_path):
    path = tmp_path / "IMG_20240115_183012.jpg"
    Image.new("RGB", (20, 20)).save(path)
    stamp, source = timestamps.resolve_taken_at(path, MOSCOW)
    assert source == "filename"
    assert stamp == datetime(2024, 1, 15, 15, 30, 12, tzinfo=timezone.utc)


def test_mtime_fallback(tmp_path):
    path = tmp_path / "random-name.jpg"
    Image.new("RGB", (20, 20)).save(path)
    stamp, source = timestamps.resolve_taken_at(path, MOSCOW)
    assert source == "mtime"
    assert stamp.tzinfo is not None


def test_night_window_crosses_midnight():
    def at(hour: int) -> datetime:
        return datetime(2026, 8, 1, hour, 0)

    assert timestamps.in_night_window(at(21), 21, 6)
    assert timestamps.in_night_window(at(23), 21, 6)
    assert timestamps.in_night_window(at(0), 21, 6)
    assert timestamps.in_night_window(at(5), 21, 6)
    assert not timestamps.in_night_window(at(6), 21, 6)
    assert not timestamps.in_night_window(at(12), 21, 6)


def test_iso_roundtrip_is_utc():
    value = datetime(2026, 8, 1, 18, 30, tzinfo=MOSCOW)
    stored = timestamps.iso_utc(value)
    assert stored == "2026-08-01T15:30:00+00:00"
    assert timestamps.parse_iso(stored) == value
    assert timestamps.to_local(stored, MOSCOW).hour == 18
