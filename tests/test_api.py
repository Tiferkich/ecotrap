from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from conftest import CONFIG_DIR
from fastapi.testclient import TestClient
from PIL import Image

from app import db
from app.config import Settings
from app.detector import Detection
from app.main import create_app


class FakeDetector:
    """Заглушка вместо YOLO: тесты API не должны ждать инференс."""

    ready = True
    model_path = Path("models/yolov8n.pt")

    def __init__(self, detections: list[Detection]):
        self.detections = detections

    def predict(self, path: Path) -> list[Detection]:
        return list(self.detections)


@pytest.fixture()
def app(tmp_path: Path):
    data = tmp_path / "data"
    rules_copy = tmp_path / "rules.yaml"
    shutil.copy2(CONFIG_DIR / "rules.yaml", rules_copy)
    settings = Settings(
        data_dir=data,
        db_path=data / "test.db",
        cameras_path=CONFIG_DIR / "cameras.yaml",
        rules_path=rules_copy,
    )
    return create_app(settings)


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def jpeg_bytes(size=(320, 240)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 90, 50)).save(buffer, "JPEG")
    return buffer.getvalue()


def upload(client, payload: bytes, name: str = "bear.jpg"):
    return client.post(
        "/upload",
        data={"camera_id": "CAM-1"},
        files=[("files", (name, payload, "image/jpeg"))],
    )


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["model"] == "yolov8n.pt"


def test_pages_render(client):
    for url in ["/", "/detections", "/alerts", "/cameras", "/settings", "/upload"]:
        response = client.get(url)
        assert response.status_code == 200, url


def test_dashboard_hint_when_empty(client):
    response = client.get("/")
    assert "База пока пуста" in response.text


def test_upload_creates_detection_and_alert(app, client):
    app.state.detector = FakeDetector([Detection("bear", 0.91, (10, 10, 200, 200))])
    response = upload(client, jpeg_bytes())
    assert response.status_code == 200
    assert "Обработка завершена" in response.text

    summary = client.get("/api/summary").json()
    assert summary["images"] == 1
    assert summary["animals"] == 1

    alerts = client.get("/alerts?status=all")
    assert "медведь" in alerts.text


def test_upload_skips_duplicates(app, client):
    app.state.detector = FakeDetector([Detection("bear", 0.91, (10, 10, 200, 200))])
    payload = jpeg_bytes()
    upload(client, payload)
    upload(client, payload)
    assert client.get("/api/summary").json()["images"] == 1


def test_upload_rejects_non_image(client):
    response = client.post(
        "/upload",
        data={"camera_id": "CAM-1"},
        files=[("files", ("notes.txt", b"hello", "text/plain"))],
    )
    assert response.status_code == 200
    assert "не картинка" in response.text
    assert client.get("/api/summary").json()["images"] == 0


def test_ack_alert(app, client):
    with db.open_db(app.state.settings.db_path) as conn:
        alert_id = db.insert_alert(
            conn,
            rule="test",
            severity="low",
            camera_id="CAM-1",
            image_id=None,
            message="проверка вручную",
            fingerprint="test:1",
            created_at="2026-12-13T09:00:00+00:00",
        )

    assert "проверка вручную" in client.get("/alerts").text
    response = client.post(
        f"/alerts/{alert_id}/ack", data={"status": "all"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "проверка вручную" not in client.get("/alerts").text
    assert "проверка вручную" in client.get("/alerts?status=all").text


def test_media_rejects_unknown_names(client):
    assert client.get("/media/processed/deadbeefdeadbeef.jpg").status_code == 404
    assert client.get("/media/thumbs/not-a-hash.jpg").status_code == 404
    assert client.get("/media/other/anything.jpg").status_code == 404
    assert client.get("/media/thumbs/%2e%2e%2fapp%2fmain.py").status_code == 404


def test_settings_rejects_broken_yaml(app, client):
    rules_path: Path = app.state.settings.rules_path
    before = rules_path.read_text(encoding="utf-8")
    response = client.post("/settings", data={"rules_text": "cooldown_minutes: [1, 2\n"})
    assert response.status_code == 200
    assert "не сохранено" in response.text
    assert rules_path.read_text(encoding="utf-8") == before


def test_settings_saves_valid_yaml(app, client):
    rules_path: Path = app.state.settings.rules_path
    text = rules_path.read_text(encoding="utf-8").replace("days: 30", "days: 45")
    response = client.post("/settings", data={"rules_text": text}, follow_redirects=False)
    assert response.status_code == 303
    assert "days: 45" in rules_path.read_text(encoding="utf-8")
    backups = list((app.state.settings.data_dir / "backups").glob("rules-*.yaml"))
    assert backups, "старая версия правил должна уходить в бэкап"


def test_charts_render(client):
    activity = client.get("/chart/activity.png?days=90")
    species = client.get("/chart/species.png?days=90")
    assert activity.status_code == 200
    assert activity.headers["content-type"] == "image/png"
    assert species.status_code == 200
    assert species.headers["content-type"] == "image/png"


def test_check_rules_endpoint(client):
    response = client.post("/settings/check", follow_redirects=False)
    assert response.status_code == 303


def test_export_csv(client):
    response = client.get("/export/detections.csv")
    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]
    text = response.content.decode("utf-8-sig")
    assert text.startswith("кадр;камера")


def test_api_detections_empty(client):
    payload = client.get("/api/detections").json()
    assert payload["total"] == 0
    assert payload["items"] == []


def test_detection_not_found(client):
    assert client.get("/detections/999").status_code == 404
