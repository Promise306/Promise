import asyncio
import json
from http import HTTPStatus

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app import db
from app.config import Settings
from app.main import create_app


def settings(**overrides):
    return Settings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        deepseek_api_key="",
        **overrides,
    )


def frames(body):
    result = []
    for block in body.strip().split("\n\n"):
        lines = block.splitlines()
        if lines and lines[0].startswith("event: "):
            result.append((lines[0][7:], json.loads(lines[1][6:])))
    return result


async def token(client, name="player", password="duoqueue-demo"):
    response = await client.post("/api/auth/login", json={"username": name, "password": password})
    assert response.status_code == HTTPStatus.OK
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def chat(client, headers, message):
    response = await client.post("/api/chat/stream", headers=headers, json={"message": message})
    assert response.status_code == HTTPStatus.OK
    assert response.headers["Content-Type"].startswith("text/event-stream")
    return frames(response.text)


def select_event(events, name):
    return next(payload for event, payload in events if event == name)


@pytest.fixture
async def client():
    app = create_app(settings(analytics_limit=2))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as http,
    ):
        yield http


async def test_health_login_and_auth(client):
    health = await client.get("/api/health")
    assert health.json() == {"status": "ok", "mode": "rules", "database": "sqlite"}
    bad = await client.post("/api/auth/login", json={"username": "player", "password": "wrong"})
    assert bad.status_code == HTTPStatus.UNAUTHORIZED
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        response = await client.post("/api/chat/stream", headers=headers, json={"message": "你好"})
        assert response.status_code == HTTPStatus.UNAUTHORIZED
    response = await client.post(
        "/api/chat/stream",
        headers=await token(client),
        json={"message": "你好", "role": "admin"},
    )
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_recommendation_filters_sorts_and_streams(client):
    events = await chat(client, await token(client), "推荐无畏契约，50 元以内")
    assert events[0][0] == "meta"
    assert [data["stage"] for name, data in events if name == "status"] == [
        "routing",
        "routed",
        "querying",
    ]
    assert any(name == "delta" for name, _ in events)
    items = select_event(events, "result")["items"]
    assert [item["alias"] for item in items] == ["小满", "North", "阿洛"]
    assert all(item["price_yuan"] <= 50 for item in items)
    assert events[-1] == ("done", {"ok": True})


async def test_budget_and_missing_fields(client):
    headers = await token(client)
    empty = await chat(client, headers, "推荐 10 元以内的 Apex 陪玩")
    assert select_event(empty, "result")["items"] == []
    strict = await chat(client, headers, "推荐低于 45 元的 Apex 陪玩")
    assert [item["price_yuan"] for item in select_event(strict, "result")["items"]] == [32]
    decimal = await chat(client, headers, "无畏契约陪玩，预算 39.50 元")
    assert select_event(decimal, "result")["budget_yuan"] == 39
    for message in ("推荐个无畏契约陪玩", "查一下我的订单"):
        incomplete = await chat(client, headers, message)
        assert select_event(incomplete, "result")["kind"] == "clarification"


async def test_own_order_and_non_disclosure(client):
    headers = await token(client)
    own = await chat(client, headers, "查我的订单 DQ-1001")
    assert select_event(own, "result")["order"]["code"] == "DQ-1001"
    other = await chat(client, headers, "查订单 DQ-2001")
    nonexistent = await chat(client, headers, "查订单 DQ-9999")
    assert other[1:] == nonexistent[1:]
    assert select_event(other, "result") == {"kind": "order_unavailable"}


async def test_analytics_permissions(client, monkeypatch):
    async def must_not_call(*args):
        pytest.fail("a player reached the analytics data source")

    monkeypatch.setattr(db, "query_analytics", must_not_call)
    headers = await token(client)
    events = await chat(client, headers, "近 7 天订单量和已完成订单金额")
    assert select_event(events, "result") == {"kind": "forbidden"}


async def test_analytics_whitelist_totals_and_rate_limit(client):
    headers = await token(client, "admin")
    bad_metric = await chat(client, headers, "近 7 天营收")
    assert select_event(bad_metric, "result")["kind"] == "clarification"
    aggregate = await chat(client, headers, "近 7 天无畏契约的订单量和已完成订单金额")
    result = select_event(aggregate, "result")
    assert result["order_count"] == 3
    assert result["completed_amount_cents"] == 11600
    longer = await chat(client, headers, "近 30 天订单量")
    assert select_event(longer, "result")["order_count"] == 7
    assert "completed_amount_cents" not in select_event(longer, "result")
    limited = await chat(client, headers, "近 7 天订单量")
    assert select_event(limited, "result")["kind"] == "rate_limited"


@pytest.mark.parametrize("failure", ["timeout", "invalid"])
async def test_model_fallback_uses_rules(failure):
    class Provider:
        async def classify(self, message):
            if failure == "timeout":
                await asyncio.sleep(1)
            return {"route": "order", "order_code": "DQ-1001", "owner": 1}

    app = create_app(settings(deepseek_timeout=0.02), classifier=Provider())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as http,
    ):
        events = await chat(http, await token(http), "查我的订单 DQ-1001")
    assert any(name == "status" and data.get("mode") == "fallback" for name, data in events)
    assert select_event(events, "result")["kind"] == "order"


async def test_database_error_after_stream_has_started(client, monkeypatch):
    async def broken(*args):
        raise OperationalError("SELECT private", {}, RuntimeError("internal detail"))

    monkeypatch.setattr(db, "recommend", broken)
    events = await chat(client, await token(client), "推荐无畏契约陪玩，50 元以内")
    assert select_event(events, "error")["code"] == "unavailable"
    assert "internal detail" not in json.dumps(events)
    assert events[-1] == ("done", {"ok": False})


async def test_heartbeat_and_total_timeout():
    class Provider:
        async def classify(self, message):
            await asyncio.sleep(1)

    app = create_app(settings(heartbeat_seconds=0.01, stream_timeout=0.06), classifier=Provider())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as http,
    ):
        response = await http.post(
            "/api/chat/stream",
            headers=await token(http),
            json={"message": "看看订单"},
        )
        assert ": heartbeat\n\n" in response.text
        events = frames(response.text)
        assert select_event(events, "error")["code"] == "timeout"
        assert events[-1] == ("done", {"ok": False})


async def test_disconnect_cancels_agent():
    inside_agent = asyncio.Event()
    cancelled = asyncio.Event()

    class Provider:
        async def classify(self, message):
            inside_agent.set()
            try:
                await asyncio.sleep(5)
            finally:
                cancelled.set()

    app = create_app(settings(), classifier=Provider())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as http,
    ):
        headers = await token(http)
        requests = asyncio.Queue()
        await requests.put(
            {
                "type": "http.request",
                "body": b'{"message":"DQ-1001"}',
                "more_body": False,
            }
        )
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/chat/stream",
            "raw_path": b"/api/chat/stream",
            "query_string": b"",
            "root_path": "",
            "server": ("test", 80),
            "headers": [
                (b"content-type", b"application/json"),
                (b"authorization", headers["Authorization"].encode()),
            ],
        }

        async def send(message):
            pass

        handler = asyncio.create_task(app(scope, requests.get, send))
        async with asyncio.timeout(2):
            await inside_agent.wait()
            await requests.put({"type": "http.disconnect"})
            await handler
            await cancelled.wait()
