import json

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

from hub.guard import Guard

LIMIT = 16


class Item(BaseModel):
    name: str


@pytest.fixture
def stored():
    return []


@pytest.fixture
def client(stored):
    app = FastAPI()

    @app.post("/api/raw")
    async def raw(request: Request):
        body = await request.body()
        stored.append(body)
        return {"n": len(body)}

    @app.post("/api/model")
    async def model(item: Item):
        stored.append(item)
        return {"ok": True}

    with TestClient(Guard(app, token="", max_body_bytes=LIMIT)) as c:
        yield c


def chunks(parts):
    def gen():
        yield from parts
    return gen()


def test_chunked_oversize_is_413_and_not_stored(client, stored):
    resp = client.post("/api/raw", content=chunks([b"x" * 10] * 5))
    assert resp.status_code == 413
    assert resp.json() == {"detail": "request body too large"}
    assert stored == []


def test_declared_oversize_is_413_and_not_stored(client, stored):
    resp = client.post("/api/raw", content=b"x" * (LIMIT + 1))
    assert resp.status_code == 413
    assert resp.json() == {"detail": "request body too large"}
    assert stored == []


def test_under_limit_stored_in_full(client, stored):
    payload = b"hello world"
    resp = client.post("/api/raw", content=payload)
    assert resp.status_code == 200
    assert stored == [payload]


def test_exactly_at_limit_accepted(client, stored):
    payload = b"y" * LIMIT
    resp = client.post("/api/raw", content=payload)
    assert resp.status_code == 200
    assert stored == [payload]


def test_exactly_at_limit_chunked_accepted(client, stored):
    resp = client.post("/api/raw", content=chunks([b"z" * 8, b"z" * 8]))
    assert resp.status_code == 200
    assert stored == [b"z" * 16]


def test_json_model_chunked_oversize_is_413(client, stored):
    body = json.dumps({"name": "a" * 40}).encode()
    parts = [body[i:i + 8] for i in range(0, len(body), 8)]
    resp = client.post("/api/model", content=chunks(parts),
                       headers={"content-type": "application/json"})
    assert resp.status_code == 413
    assert resp.json() == {"detail": "request body too large"}
    assert stored == []


@pytest.mark.anyio
async def test_app_never_completes_reading_truncated_body():
    completed = []
    sent = []

    async def inner(scope, receive, send):
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body", False):
                break
        completed.append(body)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    messages = [
        {"type": "http.request", "body": b"a" * 10, "more_body": True},
        {"type": "http.request", "body": b"b" * 10, "more_body": True},
        {"type": "http.request", "body": b"c" * 10, "more_body": True},
        {"type": "http.request", "body": b"", "more_body": False},
    ]

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": "/api/raw", "headers": []}
    await Guard(inner, token="", max_body_bytes=LIMIT)(scope, receive, send)

    assert completed == []
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {"detail": "request body too large"}
    assert len(sent) == 2
