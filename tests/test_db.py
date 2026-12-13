from __future__ import annotations

from conftest import BEAR_ROW, PERSON_ROW

from app import db


def test_insert_and_read(conn, add_image):
    image_id = add_image(sha1="a" * 40, detections=(BEAR_ROW,))
    assert db.image_exists(conn, "a" * 40)
    assert not db.image_exists(conn, "b" * 40)

    image = db.get_image(conn, image_id)
    assert image["camera_name"] == "Кордон Северный"
    assert image["n_detections"] == 1

    detections = db.get_detections(conn, image_id)
    assert len(detections) == 1
    assert detections[0]["class_name"] == "bear"
    assert detections[0]["confidence"] == 0.9


def test_filters_by_camera_group_and_date(conn, add_image):
    add_image(sha1="1" * 40, camera_id="CAM-1", detections=(BEAR_ROW,),
              taken_at="2026-08-01T09:00:00+00:00")
    add_image(sha1="2" * 40, camera_id="CAM-2", detections=(PERSON_ROW,),
              taken_at="2026-09-01T09:00:00+00:00")

    rows, total = db.query_images(conn, db.ImageFilter(camera_id="CAM-1"))
    assert total == 1 and rows[0]["camera_id"] == "CAM-1"

    rows, total = db.query_images(conn, db.ImageFilter(group="person"))
    assert total == 1 and rows[0]["top_class"] == "person"

    rows, total = db.query_images(conn, db.ImageFilter(class_name="bear"))
    assert total == 1 and rows[0]["top_class_ru"] == "медведь"

    rows, total = db.query_images(
        conn, db.ImageFilter(date_from="2026-08-15T00:00:00+00:00")
    )
    assert total == 1 and rows[0]["camera_id"] == "CAM-2"


def test_summary_counts(conn, add_image):
    add_image(sha1="1" * 40, detections=(BEAR_ROW,))
    add_image(sha1="2" * 40, detections=())
    add_image(sha1="3" * 40, camera_id="CAM-2", detections=(PERSON_ROW,))

    summary = db.summary(conn, "2026-01-01T00:00:00+00:00")
    assert summary["images"] == 3
    assert summary["empty"] == 1
    assert summary["animals"] == 1
    assert summary["people_vehicles"] == 1
    assert summary["species"] == 1
    assert summary["open_alerts"] == 0


def test_pagination(conn, add_image):
    for index in range(25):
        add_image(sha1=f"{index:040d}", detections=(BEAR_ROW,))

    first, total = db.query_images(conn, db.ImageFilter(), page=1, per_page=24)
    second, _ = db.query_images(conn, db.ImageFilter(), page=2, per_page=24)
    assert total == 25
    assert len(first) == 24
    assert len(second) == 1


def test_alerts_flow(conn):
    first = db.insert_alert(
        conn, rule="person_in_zone", severity="high", camera_id="CAM-1", image_id=None,
        message="человек", fingerprint="person_in_zone:CAM-1:person",
        created_at="2026-08-01T09:00:00+00:00",
    )
    db.insert_alert(
        conn, rule="new_species", severity="medium", camera_id="CAM-1", image_id=None,
        message="медведь", fingerprint="new_species:CAM-1:bear",
        created_at="2026-08-02T09:00:00+00:00",
    )
    assert db.alert_counts(conn) == {"open": 2, "total": 2}
    assert len(db.list_alerts(conn, "active")) == 2

    db.ack_alert(conn, first)
    assert db.alert_counts(conn)["open"] == 1
    assert db.last_alert_at(conn, "person_in_zone:CAM-1:person") == "2026-08-01T09:00:00+00:00"

    db.ack_all(conn)
    assert db.alert_counts(conn)["open"] == 0
    assert len(db.list_alerts(conn, "active")) == 0


def test_export_rows(conn, add_image):
    add_image(sha1="1" * 40, detections=(BEAR_ROW,))
    rows = db.export_rows(conn, db.ImageFilter(class_name="bear"))
    assert len(rows) == 1
    assert rows[0]["class_ru"] == "медведь"
    assert rows[0]["x1"] == 10


def test_camera_stats(conn, add_image):
    add_image(sha1="1" * 40, detections=(BEAR_ROW,))
    add_image(sha1="2" * 40, camera_id="CAM-2", detections=())
    stats = db.camera_stats(conn)
    assert stats["CAM-1"]["images"] == 1
    assert stats["CAM-1"]["detections"] == 1
    assert stats["CAM-2"]["images"] == 1
    assert db.camera_last_seen(conn)["CAM-1"] == "2026-08-01T09:00:00+00:00"
