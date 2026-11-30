import base64
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import hub.portal as portal
from hub.main import create_app as create_public_app
from hub.portal import create_portal_app

MAX_BYTES = 1000
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class FakeStore:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.rows: list[tuple] = []

    def ping(self) -> bool:
        return self.healthy

    def insert(self, probe_id, category, collected_at, data, content=None):
        self.rows.append((probe_id, category, collected_at, data, content))
        return len(self.rows), datetime(2026, 11, 11, tzinfo=timezone.utc)


@pytest.fixture
def store():
    return FakeStore()


@pytest.fixture
def client(store):
    with TestClient(create_portal_app(store=store, max_body_bytes=MAX_BYTES)) as c:
        yield c


def test_paste_text_stored_in_content(client, store):
    text = "hello portal"
    resp = client.post("/api/v1/paste", content=text.encode(), headers={"Content-Type": "text/plain"})
    assert resp.status_code == 201
    assert resp.json()["id"] == 1
    probe_id, category, collected_at, payload, content = store.rows[0]
    assert category == "paste.text"
    assert content == text
    assert text not in json.dumps(payload, default=str)


def test_paste_json_stored_as_text_content(client, store):
    text = '{"a": 1, "b": [2, 3]}'
    resp = client.post("/api/v1/paste", content=text.encode(), headers={"Content-Type": "application/json"})
    assert resp.status_code == 201
    _, category, _, payload, content = store.rows[0]
    assert category == "paste.json"
    assert content == text
    assert text not in json.dumps(payload, default=str)


def test_paste_png_stored_as_image(client, store):
    resp = client.post("/api/v1/paste", content=PNG, headers={"Content-Type": "image/png"})
    assert resp.status_code == 201
    _, category, _, payload, content = store.rows[0]
    assert category == "paste.image"
    assert content == base64.b64encode(PNG).decode()
    assert base64.b64encode(PNG).decode() not in json.dumps(payload)


def test_paste_metadata_and_timestamp(client, store):
    client.post("/api/v1/paste", content=b"x", headers={"Content-Type": "text/plain"})
    probe_id, _, collected_at, _, _ = store.rows[0]
    assert probe_id == "web-ui"
    assert collected_at.tzinfo is not None


def test_filename_header_is_url_decoded(store, monkeypatch):
    seen = {}

    def spy(body, mime, filename):
        seen["filename"] = filename
        return ("paste.file", {"kind": "file", "mime": mime, "bytes": len(body),
                               "filename": filename, "encoding": "base64"},
                base64.b64encode(body).decode())

    monkeypatch.setattr(portal, "classify", spy)
    with TestClient(create_portal_app(store=store, max_body_bytes=MAX_BYTES)) as c:
        resp = c.post(
            "/api/v1/paste",
            content=b"\x00\x01binary",
            headers={"Content-Type": "application/octet-stream", "X-Filename": "my%20file%C3%A9.bin"},
        )
    assert resp.status_code == 201
    assert seen["filename"] == "my fileé.bin"


def test_empty_body_rejected_and_nothing_stored(client, store):
    resp = client.post("/api/v1/paste", content=b"", headers={"Content-Type": "text/plain"})
    assert resp.status_code == 422
    assert store.rows == []


def test_over_limit_rejected_and_nothing_stored(client, store):
    resp = client.post("/api/v1/paste", content=b"x" * (MAX_BYTES + 1), headers={"Content-Type": "text/plain"})
    assert resp.status_code == 413
    assert store.rows == []


def test_index_serves_page_with_limit_substituted(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["cache-control"] == "no-store"
    assert "__MAX_BYTES__" not in resp.text
    assert str(MAX_BYTES) in resp.text


def test_health_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok"}


def test_health_db_down():
    with TestClient(create_portal_app(store=FakeStore(healthy=False), max_body_bytes=MAX_BYTES)) as c:
        assert c.get("/health").status_code == 503


def test_public_app_does_not_expose_portal_routes(store):
    with TestClient(create_public_app(store=store, token="", max_body_bytes=1000)) as c:
        assert c.post("/api/v1/paste", content=b"hi", headers={"Content-Type": "text/plain"}).status_code == 404
        assert c.get("/").status_code == 404
        assert store.rows == []
