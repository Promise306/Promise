from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from app import db
from app.models import GAMES, Analytics, OrderLookup, Profile, Search, Spending, Window

TOOLS = {
    "recommendation": {
        "search_companions": (Search, "按游戏和每小时最高预算搜索评分前三名"),
        "companion_detail": (Profile, "按昵称精确查陪玩资料"),
    },
    "order": {
        "order_detail": (OrderLookup, "按订单号查本人订单"),
        "spending_history": (Spending, "本人已完成消费合计及笔数，days 省略表示全部历史"),
    },
    "analytics": {
        "order_count": (Window, "平台下单笔数，含所有状态"),
        "completed_amount": (Window, "已完成订单金额"),
    },
}


def schemas(agent: str) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": desc,
                "parameters": model.model_json_schema(),
            },
        }
        for name, (model, desc) in TOOLS[agent].items()
    ]


@dataclass(frozen=True)
class Call:
    name: str
    args: dict[str, Any]
    id: str = ""

    def validate(self, agent: str) -> BaseModel:
        if self.name not in TOOLS[agent]:
            raise ValueError("tool not allowed")
        return TOOLS[agent][self.name][0].model_validate(self.args, strict=True)


async def execute(ctx, agent: str, call: Call) -> dict:
    args = call.validate(agent)
    if isinstance(args, Search):
        rows = await db.recommend(ctx.database, args.game, args.budget_yuan)
        return {
            "kind": "recommendation",
            "items": rows,
            "game": GAMES[args.game],
            "budget_yuan": args.budget_yuan,
        }
    if isinstance(args, Profile):
        row = await db.companion_detail(ctx.database, args.alias)
        return {"kind": "profile", "profile": row} if row else {"kind": "profile_unavailable"}
    if isinstance(args, OrderLookup):
        row = await db.find_owned_order(ctx.database, ctx.identity.id, args.order_code)
        return {"kind": "order", "order": row} if row else {"kind": "order_unavailable"}
    if isinstance(args, Spending):
        return {
            "kind": "spending",
            **await db.spending_history(ctx.database, ctx.identity.id, args.days),
        }
    if ctx.identity.role != "admin":
        return {"kind": "forbidden"}
    plan = Analytics(metric=call.name, **args.model_dump())
    return {
        "kind": "analytics",
        **await db.query_analytics(ctx.analytics_database, plan, db.today_utc()),
    }


def replies(card: dict) -> list[str]:
    """Only these statements, grounded in the returned rows, may reach the client."""
    match card["kind"]:
        case "recommendation":
            items = card["items"]
            if not items:
                return ["暂时没有符合该游戏和预算的陪玩，可以试试提高预算。"]
            top = items[0]
            return [
                f"找到 {len(items)} 位{card['game']}陪玩，评分最高的是{top['alias']}，每小时 {top['price_yuan']} 元。",
                f"预算内有 {len(items)} 位陪玩，已按评分从高到低排列。",
            ]
        case "profile":
            p = card["profile"]
            return [
                f"{p['alias']}的{p['game']}段位是{p['rank']}，每小时 {p['price_yuan']} 元。",
                f"{p['alias']}的评分为 {p['rating_x100'] / 100:.2f}，擅长{p['style']}。",
            ]
        case "order":
            o = card["order"]
            status = {"confirmed": "已确认", "completed": "已完成", "cancelled": "已取消"}[
                o["state"]
            ]
            return [
                f"订单 {o['code']} {status}，金额 {o['total_cents'] / 100:.2f} 元。",
                f"你的{o['game']}订单 {o['code']} {status}，陪玩是{o['alias']}。",
            ]
        case "spending":
            period = f"近 {card['days']} 天" if card["days"] else "历史"
            return [
                f"你的{period}已完成订单共 {card['completed_count']} 笔，合计 {card['total_cents'] / 100:.2f} 元。"
            ]
        case "analytics":
            parts = []
            if "order_count" in card:
                parts.append(f"订单量 {card['order_count']} 笔")
            if "completed_amount_cents" in card:
                parts.append(f"已完成订单金额 {card['completed_amount_cents'] / 100:.2f} 元")
            facts = "，".join(parts)
            return [
                f"{card['game']}近 {card['days']} 天{facts}。",
                f"{card['start']} 至 {card['end']}，{card['game']}{facts}。",
            ]
        case "profile_unavailable":
            return ["未找到这位陪玩，请核对昵称。"]
        case "order_unavailable":
            return ["未找到该订单，请核对订单号。"]
        case _:
            raise ValueError("unexpected card")
