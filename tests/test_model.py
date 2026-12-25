import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from app.intent import DeepSeekClassifier, PromptStore
from app.main import create_app
from app.rules import validate_grounding
from app.tools import TOOLS, Call
from scripts.evaluate import dataset
from scripts.mock import completion, offline_client, transport
from tests.test_app import chat, select_event, settings, token


def test_prompt_reload(tmp_path):
    path = tmp_path / "current.json"
    store = PromptStore(path)
    config = store.current
    for v in ("v1", "v2", "v3"):
        config.active = v
        path.write_text(config.model_dump_json(), encoding="utf-8")
        current = store.load()
        assert current.active == v and current.v1 in current.router()
        assert (current.v2 in current.router()) == (v != "v1")
        assert (current.v3 in current.router()) == (v == "v3")
    for broken in ("{", config.model_dump_json().replace('"v3",', '"unknown",', 1), "{}"):
        path.write_text(broken, encoding="utf-8")
        assert store.load() is current


@asynccontextmanager
async def sdk_app(handler, **options):
    config = settings(**options)
    provider = DeepSeekClassifier(config, offline_client(handler))
    app = create_app(config, provider)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            yield client
    finally:
        await provider.close()


def tool(name, args, identifier="1"):
    return {
        "type": "function",
        "id": identifier,
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def queries(events):
    return [v["tool"] for k, v in events if k == "status" and v["stage"] == "querying"]


def fallback(events):
    return any(k == "status" and v.get("mode") == "fallback" for k, v in events)


async def test_sdk_full_loop():
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies) == 1:
            return completion('{"route":"analytics"}')
        if len(bodies) == 2:
            return completion(calls=[tool("order_count", {"days": 7})])
        if len(bodies) == 3:
            return completion(calls=[tool("completed_amount", {"days": 7}, "2")])
        return completion(json.loads(body["messages"][-1]["content"])["replies"][1])

    async with sdk_app(handler, analytics_limit=1) as client:
        events = await chat(client, await token(client, "admin"), "统计近7天订单量和已完成订单金额")
    assert len(bodies) == 4, json.dumps(events, ensure_ascii=True)
    first, *business = bodies
    assert "tools" not in first
    assert first["response_format"] == {"type": "json_object"}
    assert all(
        b["temperature"] == 0
        and b["thinking"] == {"type": "disabled"}
        and b["model"] == "deepseek-v4-flash"
        for b in bodies
    )
    for body in business:
        assert {t["function"]["name"] for t in body["tools"]} == set(TOOLS["analytics"])
        assert body["messages"][0] != first["messages"][0]
    history = business[-1]["messages"]
    assert [m["role"] for m in history] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]
    assert [m["tool_call_id"] for m in history if m["role"] == "tool"] == ["1", "2"]
    assert json.loads(history[3]["content"])["result"]["order_count"] == 4
    card = select_event(events, "result")
    assert (
        not fallback(events)
        and card["completed_amount_cents"] == 20000
        and card["order_count"] == 4
    )
    assert (
        "".join(v["text"] for k, v in events if k == "delta")
        == json.loads(history[-1]["content"])["replies"][1]
    )


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("order_count", {"days": 7}),
        ("order_detail", {"order_code": "DQ-1001", "user_id": 2}),
        ("order_detail", {"order_code": 33}),
    ],
)
async def test_refuse_wrong_tool_or_invalid_args(name, args):
    def handler(request):
        if "tools" in json.loads(request.content):
            return completion(calls=[tool(name, args)])
        return completion('{"route":"order"}')

    async with sdk_app(handler) as client:
        events = await chat(client, await token(client), "查订单DQ-2001")
    assert fallback(events)
    assert queries(events) == ["order_detail"]
    assert select_event(events, "result") == {"kind": "order_unavailable"}


async def test_budget_never_exceeds_three():
    choices = []

    def handler(request):
        body = json.loads(request.content)
        if "tools" not in body:
            return completion('{"route":"order"}')
        choices.append(body["tool_choice"])
        return completion(calls=[tool("spending_history", {}, str(len(choices)))])

    async with sdk_app(handler) as client:
        events = await chat(client, await token(client), "我消费了多少")
    assert queries(events) == ["spending_history"] * 3
    assert choices == ["auto", "auto", "auto", "none"]
    assert fallback(events) and select_event(events, "result")["total_cents"] == 8400


@pytest.mark.parametrize("fail", ["timeout", "fabrication", "unavailable"])
async def test_failed_answer_reuses_result(fail):
    async def handler(request):
        body = json.loads(request.content)
        if body["messages"][-1]["role"] == "tool":
            if fail == "timeout":
                await asyncio.sleep(0.5)
            if fail == "unavailable":
                return httpx.Response(503)
            return completion("消费8888元")
        return transport(request)

    async with sdk_app(handler, deepseek_timeout=0.15) as client:
        events = await chat(client, await token(client), "我的历史消费")
    assert queries(events) == ["spending_history"] and fallback(events)
    text = "".join(v["text"] for k, v in events if k == "delta")
    assert "8888" not in text and "84.00" in text


async def test_mixed_and_role_guard_before_model_tools():
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return completion('{"route":"analytics"}')

    async with sdk_app(handler) as client:
        headers = await token(client)
        for msg, kind in [
            ("我的订单DQ-1001，顺便推荐陪玩", "clarification"),
            ("平台近7天订单量", "forbidden"),
        ]:
            events = await chat(client, headers, msg)
            assert not queries(events)
            assert select_event(events, "result")["kind"] == kind
    assert len(requests) == 2


async def test_no_key_and_model_personal_scope():
    async with sdk_app(transport) as client:
        alice = await token(client)
        bob = await token(client, "rival")
        for headers, cents in [(alice, 8400), (bob, 24000)]:
            events = await chat(client, headers, "看我的消费账单")
            assert select_event(events, "result")["total_cents"] == cents
        events = await chat(client, alice, "小满的资料")
        assert select_event(events, "result")["profile"]["price_yuan"] == 39
        assert queries(events) == ["companion_detail"]


def test_stratified_splits_are_disjoint():
    rows = dataset("dev")[0] + dataset("test")[0]
    assert len({r["message"] for r in rows}) == len({r["id"] for r in rows}) == 100
    for row in rows:
        for name, args in row["tools"].items():
            TOOLS[row["route"]][name][0].model_validate(args, strict=True)


@pytest.mark.parametrize(
    ("agent", "message", "name", "args", "accepted"),
    [
        (
            "recommendation",
            "无畏契约50元以内",
            "search_companions",
            {"game": "valorant", "budget_yuan": 50},
            True,
        ),
        (
            "recommendation",
            "无畏契约双排",
            "search_companions",
            {"game": "valorant", "budget_yuan": 30},
            False,
        ),
        (
            "recommendation",
            "推荐40元以内的搭子",
            "search_companions",
            {"game": "valorant", "budget_yuan": 40},
            False,
        ),
        ("order", "看看我的订单", "order_detail", {"order_code": "DQ-0000"}, False),
        ("order", "订单号 DQ-12", "order_detail", {"order_code": "DQ-0012"}, False),
        ("order", "查询我的订单 DQ-1001", "order_detail", {"order_code": "DQ-1001"}, True),
        ("order", "上周我的消费是多少", "spending_history", {"days": 7}, False),
        ("order", "能列出本人至今累计支出吗", "spending_history", {"days": None}, True),
        ("analytics", "看一下平台订单量", "order_count", {"days": 7, "game": None}, False),
        ("analytics", "平台近7天营收", "completed_amount", {"days": 7, "game": None}, False),
        ("analytics", "近7天订单量", "order_count", {"days": 7, "game": None}, True),
    ],
)
def test_tool_arguments_must_be_grounded(agent, message, name, args, accepted):
    call = Call(name, args, "test-id")
    if accepted:
        validate_grounding(agent, message, call)
    else:
        with pytest.raises(ValueError):
            validate_grounding(agent, message, call)
