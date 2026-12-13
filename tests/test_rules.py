from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest
from conftest import BEAR_ROW, CONFIG_DIR, PERSON_ROW

from app import db, rules, timestamps

MOSCOW = timestamps.get_tz("Europe/Moscow")
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)

BASE_RULES = {
    "cooldown_minutes": {
        "person_in_zone": 30,
        "new_species": 720,
        "species_absent": 1440,
        "night_activity": 720,
    },
    "person_in_zone": {
        "enabled": True,
        "min_confidence": 0.45,
        "classes": ["person"],
        "zones": ["protected"],
        "severity": "high",
    },
    "new_species": {"enabled": True, "days": 30, "severity": "medium"},
    "species_absent": {"enabled": True, "species": ["bear"], "days": 14, "severity": "high"},
    "night_activity": {
        "enabled": True,
        "night_start": 21,
        "night_end": 6,
        "window_days": 14,
        "baseline_days": 14,
        "factor": 3.0,
        "min_events": 5,
        "severity": "medium",
    },
}


def build_rules(**sections):
    data = copy.deepcopy(BASE_RULES)
    for name, values in sections.items():
        data[name].update(values)
    return rules.parse_rules(data)


@pytest.fixture()
def rule_set():
    return build_rules()


def run_image(conn, rule_set, image_id, zone="protected", now=NOW):
    image = db.get_image(conn, image_id)
    detections = db.get_detections(conn, image_id)
    return rules.check_image(
        conn,
        rule_set,
        {"id": image_id, "camera_id": image["camera_id"]},
        detections,
        zone,
        now,
    )


def add_detection(conn, add_image, *, when: datetime, sha_prefix: str, index: int,
                  detections=(BEAR_ROW,), camera_id="CAM-1"):
    return add_image(
        sha1=f"{sha_prefix}{index:03d}".ljust(40, "0"),
        camera_id=camera_id,
        taken_at=timestamps.iso_utc(when),
        detections=detections,
    )


def test_person_alert_in_protected_zone(conn, cameras, rule_set, add_image):
    image_id = add_image(detections=(PERSON_ROW,))
    created = run_image(conn, rule_set, image_id)
    assert [alert["rule"] for alert in created] == ["person_in_zone"]
    assert "человек" in created[0]["message"]


def test_person_no_alert_in_buffer_zone(conn, cameras, rule_set, add_image):
    image_id = add_image(detections=(PERSON_ROW,))
    assert run_image(conn, rule_set, image_id, zone="buffer") == []


def test_person_no_alert_below_threshold(conn, cameras, add_image):
    strict = build_rules(person_in_zone={"min_confidence": 0.95})
    image_id = add_image(detections=(PERSON_ROW,))
    assert run_image(conn, strict, image_id) == []


def test_person_alert_cooldown(conn, cameras, rule_set, add_image):
    image_id = add_image(detections=(PERSON_ROW,))
    assert len(run_image(conn, rule_set, image_id, now=NOW)) == 1
    assert run_image(conn, rule_set, image_id, now=NOW + timedelta(minutes=1)) == []
    assert len(run_image(conn, rule_set, image_id, now=NOW + timedelta(minutes=31))) == 1


def test_new_species_after_long_break(conn, cameras, rule_set, add_image):
    add_detection(conn, add_image, when=NOW - timedelta(days=40), sha_prefix="old", index=0)
    image_id = add_image(detections=(BEAR_ROW,), taken_at=timestamps.iso_utc(NOW))
    created = run_image(conn, rule_set, image_id)
    assert [alert["rule"] for alert in created] == ["new_species"]
    assert "медведь" in created[0]["message"]


def test_new_species_silent_if_seen_recently(conn, cameras, rule_set, add_image):
    add_detection(conn, add_image, when=NOW - timedelta(days=5), sha_prefix="old", index=0)
    image_id = add_image(detections=(BEAR_ROW,), taken_at=timestamps.iso_utc(NOW))
    assert run_image(conn, rule_set, image_id) == []


def test_species_absent(conn, cameras, rule_set, add_image):
    add_detection(conn, add_image, when=NOW - timedelta(days=20), sha_prefix="old", index=0)
    alarms = rules.check_aggregate(conn, rule_set, MOSCOW, NOW)
    assert [alert["rule"] for alert in alarms] == ["species_absent"]
    assert "медведь" in alarms[0]["message"]


def test_species_absent_without_history(conn, cameras, rule_set):
    assert rules.check_aggregate(conn, rule_set, MOSCOW, NOW) == []


def test_night_activity_spike(conn, cameras, rule_set, add_image):
    baseline_day = (NOW - timedelta(days=20)).replace(hour=9, minute=0)
    baseline_night = (NOW - timedelta(days=20)).replace(hour=20, minute=0)
    current_day = (NOW - timedelta(days=3)).replace(hour=9, minute=0)
    current_night = (NOW - timedelta(days=3)).replace(hour=20, minute=0)

    # Прошлые две недели: 10 детекций, 2 ночью (20%).
    for index in range(8):
        add_detection(conn, add_image, when=baseline_day, sha_prefix="base-day", index=index)
    for index in range(2):
        add_detection(conn, add_image, when=baseline_night, sha_prefix="base-night", index=index)
    # Последние две недели: 8 детекций, 6 ночью (75%).
    for index in range(2):
        add_detection(conn, add_image, when=current_day, sha_prefix="cur-day", index=index)
    for index in range(6):
        add_detection(conn, add_image, when=current_night, sha_prefix="cur-night", index=index)

    alarms = rules.check_aggregate(conn, rule_set, MOSCOW, NOW)
    night = [alert for alert in alarms if alert["rule"] == "night_activity"]
    assert len(night) == 1
    assert "ночная активность" in night[0]["message"]


def test_night_activity_ignored_without_baseline(conn, cameras, rule_set, add_image):
    current_night = (NOW - timedelta(days=3)).replace(hour=20, minute=0)
    for index in range(6):
        add_detection(conn, add_image, when=current_night, sha_prefix="cur-night", index=index)
    alarms = rules.check_aggregate(conn, rule_set, MOSCOW, NOW)
    assert not [alert for alert in alarms if alert["rule"] == "night_activity"]


def test_project_rules_load():
    loaded = rules.load_rules(CONFIG_DIR / "rules.yaml")
    assert loaded.person.enabled
    assert loaded.night.factor == 3.0
    assert "bear" in loaded.species_absent.species


def test_unknown_class_rejected():
    with pytest.raises(rules.RulesError):
        build_rules(person_in_zone={"classes": ["dragon"]})


def test_bad_severity_rejected():
    with pytest.raises(rules.RulesError):
        build_rules(person_in_zone={"severity": "critical"})


def test_night_window_same_hours_rejected():
    with pytest.raises(rules.RulesError):
        build_rules(night_activity={"night_start": 5, "night_end": 5})


def test_negative_cooldown_rejected():
    with pytest.raises(rules.RulesError):
        build_rules(cooldown_minutes={"person_in_zone": -5})


def test_unknown_absent_species_rejected():
    with pytest.raises(rules.RulesError):
        build_rules(species_absent={"species": ["dragon"]})
