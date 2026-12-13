"""Правила алертов.

Правила делятся на два вида:
- по кадру: человек/техника в охраняемой зоне, новый вид на камере;
- по истории: вид не появлялся N дней, аномальная ночная активность.

Конфиг читается заново при каждой проверке, поэтому правки в rules.yaml
подхватываются без перезапуска. Схему проверяем руками — pydantic ради
четырёх правил тащить не хочется.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db
from .config import CONFIG_DIR, load_yaml
from .detector import ALLOWED, CLASS_RU
from .timestamps import get_tz, in_night_window, iso_utc, parse_iso, to_local

log = logging.getLogger(__name__)

RULE_NAMES = ("person_in_zone", "new_species", "species_absent", "night_activity")
SEVERITIES = {"high", "medium", "low"}
SEVERITY_RU = {"high": "высокий", "medium": "средний", "low": "низкий"}
ZONES = {"protected", "buffer", "open", "unknown"}


class RulesError(ValueError):
    """rules.yaml не проходит проверку."""


@dataclass(frozen=True)
class PersonRule:
    enabled: bool
    min_confidence: float
    classes: frozenset[str]
    zones: frozenset[str]
    severity: str
    cooldown_minutes: int


@dataclass(frozen=True)
class NewSpeciesRule:
    enabled: bool
    days: int
    severity: str
    cooldown_minutes: int


@dataclass(frozen=True)
class AbsenceRule:
    enabled: bool
    species: tuple[str, ...]
    days: int
    severity: str
    cooldown_minutes: int


@dataclass(frozen=True)
class NightRule:
    enabled: bool
    night_start: int
    night_end: int
    window_days: int
    baseline_days: int
    factor: float
    min_events: int
    severity: str
    cooldown_minutes: int


@dataclass(frozen=True)
class Rules:
    person: PersonRule
    new_species: NewSpeciesRule
    species_absent: AbsenceRule
    night: NightRule


def _section(data: dict, name: str) -> dict:
    raw = data.get(name) or {}
    if not isinstance(raw, dict):
        raise RulesError(f"{name}: ожидался словарь")
    return raw


def _bool(raw: dict, key: str, name: str, default: bool = False) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise RulesError(f"{name}.{key}: ожидалось true/false, получено {value!r}")
    return value


def _int(raw: dict, key: str, name: str, default: int, minimum: int = 0,
         maximum: int | None = None) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise RulesError(f"{name}.{key}: ожидалось целое число, получено {value!r}")
    if value < minimum:
        raise RulesError(f"{name}.{key}: значение {value} меньше {minimum}")
    if maximum is not None and value > maximum:
        raise RulesError(f"{name}.{key}: значение {value} больше {maximum}")
    return value


def _float(raw: dict, key: str, name: str, default: float, minimum: float,
           maximum: float | None = None) -> float:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RulesError(f"{name}.{key}: ожидалось число, получено {value!r}")
    value = float(value)
    if value < minimum:
        raise RulesError(f"{name}.{key}: значение {value} меньше {minimum}")
    if maximum is not None and value > maximum:
        raise RulesError(f"{name}.{key}: значение {value} больше {maximum}")
    return value


def _severity(raw: dict, name: str, default: str) -> str:
    value = str(raw.get("severity", default))
    if value not in SEVERITIES:
        raise RulesError(f"{name}.severity: допустимо {sorted(SEVERITIES)}, получено {value!r}")
    return value


def _class_set(raw: dict, name: str, default: tuple[str, ...]) -> frozenset[str]:
    values = raw.get("classes", list(default))
    if not isinstance(values, list) or not values:
        raise RulesError(f"{name}.classes: нужен непустой список классов")
    unknown = [str(v) for v in values if str(v) not in ALLOWED]
    if unknown:
        raise RulesError(
            f"{name}.classes: неизвестные классы {unknown}. Модель знает: {sorted(ALLOWED)}"
        )
    return frozenset(str(v) for v in values)


def _zone_set(raw: dict, name: str, default: tuple[str, ...]) -> frozenset[str]:
    values = raw.get("zones", list(default))
    if not isinstance(values, list) or not values:
        raise RulesError(f"{name}.zones: нужен непустой список зон")
    unknown = [str(v) for v in values if str(v) not in ZONES]
    if unknown:
        raise RulesError(f"{name}.zones: неизвестные зоны {unknown}, допустимо {sorted(ZONES)}")
    return frozenset(str(v) for v in values)


def _cooldown(cooldowns: dict, rule: str, default: int) -> int:
    value = cooldowns.get(rule, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RulesError(f"cooldown_minutes.{rule}: нужно неотрицательное целое")
    return value


def parse_rules(data: dict) -> Rules:
    cooldowns = data.get("cooldown_minutes") or {}
    if not isinstance(cooldowns, dict):
        raise RulesError("cooldown_minutes: ожидался словарь")

    person_raw = _section(data, "person_in_zone")
    new_raw = _section(data, "new_species")
    absent_raw = _section(data, "species_absent")
    night_raw = _section(data, "night_activity")

    absent_species = absent_raw.get("species", ["bear"])
    if not isinstance(absent_species, list) or not absent_species:
        raise RulesError("species_absent.species: нужен непустой список видов")
    for species in absent_species:
        if str(species) not in ALLOWED:
            raise RulesError(
                f"species_absent.species: модель не знает '{species}', допустимо {sorted(ALLOWED)}"
            )

    night_start = _int(night_raw, "night_start", "night_activity", 21, 0, 23)
    night_end = _int(night_raw, "night_end", "night_activity", 6, 0, 23)
    if night_start == night_end:
        raise RulesError("night_activity: night_start и night_end не могут совпадать")

    return Rules(
        person=PersonRule(
            enabled=_bool(person_raw, "enabled", "person_in_zone"),
            min_confidence=_float(
                person_raw, "min_confidence", "person_in_zone", 0.45, 0.0, 1.0
            ),
            classes=_class_set(
                person_raw,
                "person_in_zone",
                ("person", "car", "truck", "motorcycle", "bicycle"),
            ),
            zones=_zone_set(person_raw, "person_in_zone", ("protected",)),
            severity=_severity(person_raw, "person_in_zone", "high"),
            cooldown_minutes=_cooldown(cooldowns, "person_in_zone", 30),
        ),
        new_species=NewSpeciesRule(
            enabled=_bool(new_raw, "enabled", "new_species"),
            days=_int(new_raw, "days", "new_species", 30, 1),
            severity=_severity(new_raw, "new_species", "medium"),
            cooldown_minutes=_cooldown(cooldowns, "new_species", 720),
        ),
        species_absent=AbsenceRule(
            enabled=_bool(absent_raw, "enabled", "species_absent"),
            species=tuple(str(v) for v in absent_species),
            days=_int(absent_raw, "days", "species_absent", 14, 1),
            severity=_severity(absent_raw, "species_absent", "high"),
            cooldown_minutes=_cooldown(cooldowns, "species_absent", 1440),
        ),
        night=NightRule(
            enabled=_bool(night_raw, "enabled", "night_activity"),
            night_start=night_start,
            night_end=night_end,
            window_days=_int(night_raw, "window_days", "night_activity", 14, 1),
            baseline_days=_int(night_raw, "baseline_days", "night_activity", 14, 1),
            factor=_float(night_raw, "factor", "night_activity", 3.0, 1.1),
            min_events=_int(night_raw, "min_events", "night_activity", 5, 1),
            severity=_severity(night_raw, "night_activity", "medium"),
            cooldown_minutes=_cooldown(cooldowns, "night_activity", 720),
        ),
    )


def load_rules(path: Path | None = None) -> Rules:
    path = path or CONFIG_DIR / "rules.yaml"
    return parse_rules(load_yaml(path))


def _emit(conn, alert: dict, cooldown_minutes: int, now: datetime) -> bool:
    """Пишет алерт, если по этому отпечатку не было алерта в пределах кулдауна."""
    last = db.last_alert_at(conn, alert["fingerprint"])
    if last:
        last_dt = parse_iso(last)
        if last_dt and (now - last_dt) < timedelta(minutes=cooldown_minutes):
            return False
    db.insert_alert(
        conn,
        rule=alert["rule"],
        severity=alert["severity"],
        camera_id=alert.get("camera_id"),
        image_id=alert.get("image_id"),
        message=alert["message"],
        fingerprint=alert["fingerprint"],
        created_at=iso_utc(now),
    )
    return True


def check_image(
    conn,
    rules: Rules,
    image: dict,
    detections: list[dict],
    zone: str | None,
    now: datetime | None = None,
) -> list[dict]:
    """Правила, которые можно проверить по одному кадру."""
    now = now or datetime.now(timezone.utc)
    created: list[dict] = []
    camera_id = image["camera_id"]

    if rules.person.enabled and zone in rules.person.zones:
        matches = [
            d
            for d in detections
            if d["class_name"] in rules.person.classes
            and d["confidence"] >= rules.person.min_confidence
        ]
        if matches:
            top = max(matches, key=lambda d: d["confidence"])
            alert = {
                "rule": "person_in_zone",
                "severity": rules.person.severity,
                "camera_id": camera_id,
                "image_id": image["id"],
                "message": (
                    f"{top['class_ru']} в охраняемой зоне "
                    f"(уверенность {top['confidence']:.2f})"
                ),
                "fingerprint": f"person_in_zone:{camera_id}:{top['class_name']}",
            }
            if _emit(conn, alert, rules.person.cooldown_minutes, now):
                created.append(alert)

    if rules.new_species.enabled:
        since = iso_utc(now - timedelta(days=rules.new_species.days))
        seen_in_image: set[str] = set()
        for detection in detections:
            if detection["group_name"] != "animal":
                continue
            class_name = detection["class_name"]
            if class_name in seen_in_image:
                continue
            seen_in_image.add(class_name)
            if db.class_seen_since(
                conn,
                class_name,
                camera_id,
                since,
                exclude_image_id=image["id"],
            ):
                continue
            alert = {
                "rule": "new_species",
                "severity": rules.new_species.severity,
                "camera_id": camera_id,
                "image_id": image["id"],
                "message": (
                    f"на камере впервые за {rules.new_species.days} дней "
                    f"отмечен вид: {detection['class_ru']}"
                ),
                "fingerprint": f"new_species:{camera_id}:{class_name}",
            }
            if _emit(conn, alert, rules.new_species.cooldown_minutes, now):
                created.append(alert)

    return created


def _night_ratio(rows: list[dict], tz, rule: NightRule) -> tuple[int, float]:
    if not rows:
        return 0, 0.0
    night = sum(
        1
        for row in rows
        if in_night_window(to_local(row["taken_at"], tz), rule.night_start, rule.night_end)
    )
    return night, night / len(rows)


def _absence_alerts(conn, rules: Rules, now: datetime) -> list[dict]:
    if not rules.species_absent.enabled:
        return []
    alerts: list[dict] = []
    for species in rules.species_absent.species:
        last = db.last_detection_at(conn, species)
        last_dt = parse_iso(last)
        if last_dt is None:
            # Вид ещё ни разу не встречался — это не «исчез», а «нет данных».
            continue
        days_gone = (now - last_dt).total_seconds() / 86400
        if days_gone < rules.species_absent.days:
            continue
        alert = {
            "rule": "species_absent",
            "severity": rules.species_absent.severity,
            "camera_id": None,
            "image_id": None,
            "message": (
                f"{CLASS_RU.get(species, species)} не встречался {days_gone:.0f} дн. "
                f"(последний кадр {last_dt.strftime('%d.%m.%Y')})"
            ),
            "fingerprint": f"species_absent:{species}",
        }
        if _emit(conn, alert, rules.species_absent.cooldown_minutes, now):
            alerts.append(alert)
    return alerts


def _night_alerts(conn, rules: Rules, tz, now: datetime) -> list[dict]:
    if not rules.night.enabled:
        return []
    window_start = now - timedelta(days=rules.night.window_days)
    base_start = window_start - timedelta(days=rules.night.baseline_days)
    alerts: list[dict] = []

    for camera in db.list_cameras(conn):
        current = [
            row
            for row in db.detections_window(
                conn, iso_utc(window_start), iso_utc(now), camera["id"]
            )
            if row["group_name"] == "animal"
        ]
        baseline = [
            row
            for row in db.detections_window(
                conn, iso_utc(base_start), iso_utc(window_start), camera["id"]
            )
            if row["group_name"] == "animal"
        ]
        if len(current) < rules.night.min_events or len(baseline) < rules.night.min_events:
            continue

        current_night, current_ratio = _night_ratio(current, tz, rules.night)
        _, baseline_ratio = _night_ratio(baseline, tz, rules.night)

        # Нулевая база означает «ночью раньше не снимали»: сравнивать не с чем,
        # иначе правило срабатывало бы на любой случайной ночной детекции.
        if baseline_ratio <= 0:
            continue
        if current_night < 3:
            continue
        if current_ratio < rules.night.factor * baseline_ratio:
            continue

        alert = {
            "rule": "night_activity",
            "severity": rules.night.severity,
            "camera_id": camera["id"],
            "image_id": None,
            "message": (
                f"ночная активность на «{camera['name']}»: "
                f"{current_ratio:.0%} детекций ночью против {baseline_ratio:.0%} "
                f"в прошлые {rules.night.baseline_days} дн."
            ),
            "fingerprint": f"night_activity:{camera['id']}",
        }
        if _emit(conn, alert, rules.night.cooldown_minutes, now):
            alerts.append(alert)
    return alerts


def check_aggregate(
    conn,
    rules: Rules,
    tz=None,
    now: datetime | None = None,
) -> list[dict]:
    """Правила, которым нужна история за несколько недель."""
    now = now or datetime.now(timezone.utc)
    tz = tz or get_tz("Europe/Moscow")
    alerts = _absence_alerts(conn, rules, now)
    alerts += _night_alerts(conn, rules, tz, now)
    return alerts
