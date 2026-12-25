import asyncio
import json
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from openai import OpenAIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.intent import Classifier
from app.models import Identity, Route
from app.rules import AMOUNT, COUNT, is_mixed, rule_calls, rule_route, validate_grounding
from app.tools import TOOLS, Call, execute, replies

Emit = Callable[[str, dict], Awaitable[None]]


class RequestLimit:
    def __init__(self, limit: int):
        self.limit = limit
        self.requests: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int) -> bool:
        now = monotonic()
        history = self.requests[user_id]
        while history and history[0] <= now - 60:
            history.popleft()
        if len(history) >= self.limit:
            return False
        history.append(now)
        return True


@dataclass(frozen=True)
class RunContext:
    identity: Identity
    database: AsyncEngine
    analytics_database: AsyncEngine
    classifier: Classifier | None
    model_timeout: float
    limit: RequestLimit
    emit: Emit
    trace_args: bool = False


class ChatState(TypedDict, total=False):
    message: str
    agent: str
    mode: str
    messages: list[dict]
    pending: list[Call]
    used: list[Call]
    result: dict
    reply: str


def answer(kind, reply):
    return {"result": {"kind": kind}, "reply": reply}


def clarify(agent):
    return answer(
        "clarification",
        {
            "order": "请提供一个订单号（例如 DQ-1001），或单独查询本人历史消费。",
            "recommendation": "请提供一个游戏和每小时预算，或指明要看资料的陪玩昵称。",
            "analytics": "请指定近 7 天或 30 天，查询订单量或已完成订单金额。",
        }.get(agent, "请一次选择一项需求，比如找陪玩、查订单、查个人消费或看运营统计。"),
    )


async def route(state: ChatState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    message = state["message"]
    await ctx.emit("status", {"stage": "routing"})
    mode = "rules"
    if ctx.classifier:
        try:
            async with asyncio.timeout(ctx.model_timeout):
                agent = Route.model_validate(await ctx.classifier.classify(message)).route
            mode = "deepseek"
        except (OpenAIError, TimeoutError, ValueError, TypeError, AttributeError):
            mode = "fallback"
    if mode != "deepseek":
        agent = rule_route(message)
    original = agent
    if is_mixed(message):
        agent = "clarify"
    await ctx.emit(
        "status", {"stage": "routed", "agent": agent, "mode": mode, "classification": original}
    )
    return {
        "agent": agent,
        "mode": mode,
        "messages": [{"role": "user", "content": message}],
        "used": [],
    }


def fallback_plan(state, agent):
    calls = rule_calls(agent, state["message"])
    used = state["used"]
    if used:
        # Never retry a query already executed, or change the scope of an aggregate.
        if (
            agent == "analytics"
            and calls
            and all(c.validate(agent) == used[0].validate(agent) for c in calls)
        ):
            missing = [c for c in calls if c.name not in {x.name for x in used}]
            if missing and len(used) + len(missing) <= 3:
                return {"pending": missing}
        return {"reply": replies(state["result"])[0]}
    return {"pending": calls} if calls else clarify(agent)


def validate_batch(state, calls):
    agent = state["agent"]
    if not calls or len(calls) + len(state["used"]) > 3:
        raise ValueError("tool budget")
    history = state["used"] + calls
    if len({c.id for c in history}) != len(history):
        raise ValueError("duplicate call id")
    for call in calls:
        args = call.validate(agent)
        validate_grounding(agent, state["message"], Call(call.name, args.model_dump(), call.id))
        if agent == "analytics" and args != history[0].validate(agent):
            raise ValueError("different scopes")
    if agent != "analytics" and len(calls) > 1:
        raise ValueError("one task at a time")


async def decide(state: ChatState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    agent = state["agent"]
    if agent == "help":
        return answer(
            "help", "我可以推荐陪玩、查陪玩资料、查本人订单和消费，管理员还能查运营统计。"
        )
    if agent == "clarify":
        return clarify(agent)
    if agent == "analytics" and ctx.identity.role != "admin":
        return answer("forbidden", "运营统计需要管理员权限。")
    if state["mode"] != "deepseek":
        return fallback_plan(state, agent)
    await ctx.emit("status", {"stage": "deciding", "agent": agent})
    try:
        async with asyncio.timeout(ctx.model_timeout):
            decision = await ctx.classifier.decide(agent, state["messages"], 3 - len(state["used"]))
        if isinstance(decision, str):
            if not state["used"] and json.loads(decision) == {"clarify": True}:
                return clarify(agent)
            if state["used"] and decision in replies(state["result"]):
                if (
                    agent == "analytics"
                    and COUNT.search(state["message"])
                    and AMOUNT.search(state["message"])
                    and len({c.name for c in state["used"]}) < 2
                ):
                    raise ValueError("incomplete metrics")
                return {"reply": decision}
            raise ValueError("ungrounded answer")
        validate_batch(state, decision)
        return {"pending": decision}
    except (OpenAIError, TimeoutError, ValueError, TypeError, AttributeError):
        await ctx.emit("status", {"stage": "degraded", "mode": "fallback", "agent": agent})
        return {"mode": "fallback", **fallback_plan(state, agent)}


async def run_tools(state: ChatState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    agent = state["agent"]
    calls = state["pending"]
    used = state["used"].copy()
    if agent == "analytics":
        if ctx.identity.role != "admin":
            return answer("forbidden", "运营统计需要管理员权限。")
        if not used and not ctx.limit.allow(ctx.identity.id):
            return answer("rate_limited", "运营查询次数已达上限，请稍后再试。")
    messages = state["messages"].copy()
    if state["mode"] == "deepseek":
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {
                            "name": c.name,
                            "arguments": json.dumps(c.args, ensure_ascii=False),
                        },
                    }
                    for c in calls
                ],
            }
        )
    card = state.get("result", {})
    for call in calls:
        if len(used) >= 3:
            break
        params = call.validate(agent).model_dump()
        await ctx.emit(
            "status",
            {
                "stage": "querying",
                "agent": agent,
                "tool": call.name,
                **({"args": params} if ctx.trace_args else {}),
            },
        )
        result = await execute(ctx, agent, call)
        used.append(call)
        card = {**card, **result} if agent == "analytics" else result
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call.id,
                "content": json.dumps(
                    {"result": result, "replies": replies(card)}, ensure_ascii=False
                ),
            }
        )
    update = {"used": used, "messages": messages, "result": card, "pending": []}
    if state["mode"] != "deepseek":
        update["reply"] = replies(card)[0]
    return update


def dispatch(state):
    return END if state.get("reply") else state["agent"]


builder = StateGraph(ChatState, context_schema=RunContext)
builder.add_node("router", route)
builder.add_edge(START, "router")
builder.add_node("tools", run_tools)
for name in (*TOOLS, "help", "clarify"):
    builder.add_node(name, decide)
    builder.add_conditional_edges(name, lambda s: END if s.get("reply") else "tools")
destinations = {name: name for name in (*TOOLS, "help", "clarify", END)}
builder.add_conditional_edges("router", dispatch, destinations)
builder.add_conditional_edges("tools", dispatch, destinations)
chat_graph = builder.compile()
