"""Offline SDK simulator. No labels or expected answers are used."""

import json

import httpx
from openai import AsyncOpenAI

from app.rules import rule_calls, rule_route


def completion(content=None, calls=None):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return httpx.Response(
        200,
        json={
            "id": "offline",
            "created": 1,
            "model": "mock",
            "object": "chat.completion",
            "choices": [
                {"index": 0, "finish_reason": "tool_calls" if calls else "stop", "message": message}
            ],
        },
    )


def transport(request):
    payload = json.loads(request.content)
    messages = payload["messages"]
    text = messages[1]["content"]
    agent = rule_route(text)
    if "tools" not in payload:
        return completion(json.dumps({"route": agent}))
    if messages[-1]["role"] == "tool":
        return completion(json.loads(messages[-1]["content"])["replies"][0])
    calls = rule_calls(agent, text)
    if not calls:
        return completion('{"clarify":true}')
    return completion(
        calls=[
            {
                "id": f"mock-{i}",
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.args)},
            }
            for i, call in enumerate(calls)
        ]
    )


def offline_client(handler=transport):
    return AsyncOpenAI(
        api_key="offline",
        base_url="https://offline.invalid",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
