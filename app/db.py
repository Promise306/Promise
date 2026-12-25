import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher
from sqlalchemy import (
    Column,
    Date,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    func,
    select,
    text,
)
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.models import GAMES, Analytics, Game

metadata = MetaData()
users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(32), nullable=False, unique=True),
    Column("display_name", String(64), nullable=False),
    Column("role", String(12), nullable=False),
    Column("password_hash", String(255), nullable=False),
)
companions = Table(
    "companions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("alias", String(64), nullable=False),
    Column("game", String(16), nullable=False),
    Column("rank", String(32), nullable=False),
    Column("price_yuan", Integer, nullable=False),
    Column("rating_x100", Integer, nullable=False),
    Column("style", String(100), nullable=False),
)
orders = Table(
    "orders",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("code", String(12), nullable=False, unique=True),
    Column("user_id", ForeignKey("users.id"), nullable=False, index=True),
    Column("companion_id", ForeignKey("companions.id"), nullable=False),
    Column("game", String(16), nullable=False),
    Column("state", String(16), nullable=False),
    Column("total_cents", Integer, nullable=False),
    Column("created_on", Date, nullable=False, index=True),
)
# This definition is kept outside metadata so create_all never creates a table for the view.
daily_metrics = Table(
    "daily_order_metrics",
    MetaData(),
    Column("order_day", Date),
    Column("game", String(16)),
    Column("order_count", Integer),
    Column("completed_amount_cents", Integer),
)
password_hasher = PasswordHasher()


def today_utc() -> date:
    return datetime.now(UTC).date()


def engine_for(url: str) -> AsyncEngine:
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in (None, "", ":memory:"):
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True)


async def initialize_demo(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
        view_body = """
            SELECT created_on AS order_day, game, COUNT(*) AS order_count,
                   SUM(CASE WHEN state = 'completed' THEN total_cents ELSE 0 END)
                       AS completed_amount_cents
            FROM orders
            GROUP BY created_on, game
        """
        prefix = (
            "CREATE OR REPLACE SQL SECURITY DEFINER VIEW"
            if conn.dialect.name == "mysql"
            else "CREATE VIEW IF NOT EXISTS"
        )
        await conn.execute(text(f"{prefix} daily_order_metrics AS {view_body}"))
        if await conn.scalar(select(func.count()).select_from(users)) == 0:
            await seed(conn)


async def seed(conn: AsyncConnection) -> None:
    identities = [
        (1, "player", "小队玩家", "player"),
        (2, "rival", "另一位玩家", "player"),
        (3, "admin", "运营管理员", "admin"),
    ]
    await conn.execute(
        users.insert(),
        [
            {
                "id": user_id,
                "username": username,
                "display_name": name,
                "role": role,
                "password_hash": await asyncio.to_thread(password_hasher.hash, "duoqueue-demo"),
            }
            for user_id, username, name, role in identities
        ],
    )
    roster = [
        (1, "小满", "valorant", "超凡 2", 39, 498, "控场｜上分复盘"),
        (2, "Echo", "valorant", "神话 1", 58, 496, "决斗｜枪法训练"),
        (3, "阿洛", "valorant", "钻石 3", 29, 491, "烟位｜轻松开黑"),
        (4, "Rookie芽", "lol", "超凡大师", 42, 497, "中单｜双排复盘"),
        (5, "小鲸", "lol", "翡翠 1", 26, 488, "辅助｜新手友好"),
        (6, "Zeta", "apex", "大师", 45, 493, "排位｜报点指挥"),
        (7, "蓝羽", "apex", "钻石", 32, 489, "三排｜轻松匹配"),
        (8, "小柚", "hok", "荣耀王者", 35, 496, "打野｜沟通积极"),
        (9, "十六", "hok", "最强王者", 25, 487, "辅助｜欢乐五排"),
        (10, "North", "valorant", "超凡 1", 35, 494, "先锋｜战术沟通"),
    ]
    fields = ("id", "alias", "game", "rank", "price_yuan", "rating_x100", "style")
    await conn.execute(companions.insert(), [dict(zip(fields, row, strict=True)) for row in roster])
    entries = [
        (1001, 1, 1, "valorant", "confirmed", 3900, 0),
        (1002, 1, 4, "lol", "completed", 8400, 3),
        (1003, 1, 6, "apex", "cancelled", 4500, 11),
        (2001, 2, 2, "valorant", "completed", 5800, 1),
        (2002, 2, 3, "valorant", "completed", 5800, 6),
        (2003, 2, 8, "hok", "completed", 3500, 8),
        (2004, 2, 7, "apex", "completed", 6400, 22),
        (2005, 2, 9, "hok", "completed", 2500, 33),
    ]
    today = today_utc()
    await conn.execute(
        orders.insert(),
        [
            {
                "id": number,
                "code": f"DQ-{number}",
                "user_id": user,
                "companion_id": companion,
                "game": game,
                "state": state,
                "total_cents": cents,
                "created_on": today - timedelta(days=age),
            }
            for number, user, companion, game, state, cents, age in entries
        ],
    )


async def recommend(engine: AsyncEngine, game: Game, budget: int) -> list[dict]:
    statement = (
        select(
            companions.c.alias,
            companions.c.rank,
            companions.c.price_yuan,
            companions.c.rating_x100,
            companions.c.style,
        )
        .where(companions.c.game == game, companions.c.price_yuan <= budget)
        .order_by(companions.c.rating_x100.desc(), companions.c.price_yuan, companions.c.id)
        .limit(3)
    )
    async with engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(statement)).mappings()]


async def find_owned_order(engine: AsyncEngine, owner_id: int, order_code: str) -> dict | None:
    statement = (
        select(
            orders.c.code,
            orders.c.game,
            orders.c.state,
            orders.c.total_cents,
            orders.c.created_on,
            companions.c.alias,
        )
        .join(companions, companions.c.id == orders.c.companion_id)
        .where(
            orders.c.user_id == owner_id,
            orders.c.code == order_code,
        )
    )
    async with engine.connect() as conn:
        order = (await conn.execute(statement)).mappings().one_or_none()
    if order is None:
        return None
    return {
        **order,
        "game": GAMES[order.game],
        "created_on": order.created_on.isoformat(),
    }


async def query_analytics(engine: AsyncEngine, plan: Analytics, today: date) -> dict:
    assert plan.days is not None and plan.metric is not None
    start = today - timedelta(days=plan.days - 1)
    allowed_columns = {
        "order_count": daily_metrics.c.order_count,
        "completed_amount": daily_metrics.c.completed_amount_cents,
    }
    requested = tuple(allowed_columns) if plan.metric == "both" else (plan.metric,)
    statement = select(
        *(func.coalesce(func.sum(allowed_columns[key]), 0).label(key) for key in requested)
    ).where(daily_metrics.c.order_day.between(start, today))
    if plan.game is not None:
        statement = statement.where(daily_metrics.c.game == plan.game)
    async with engine.connect() as conn:
        row = (await conn.execute(statement)).mappings().one()
    return {
        "days": plan.days,
        "start": start.isoformat(),
        "end": today.isoformat(),
        "game": GAMES[plan.game] if plan.game else "全部游戏",
        **{
            ("completed_amount_cents" if key == "completed_amount" else key): int(value)
            for key, value in row.items()
        },
    }


async def companion_detail(engine: AsyncEngine, alias: str) -> dict | None:
    statement = select(companions).where(func.lower(companions.c.alias) == alias.lower())
    async with engine.connect() as conn:
        row = (await conn.execute(statement)).mappings().one_or_none()
    return {**row, "game": GAMES[row.game]} if row else None


async def spending_history(engine: AsyncEngine, owner: int, days: int | None) -> dict:
    today = today_utc()
    statement = select(
        func.count().label("count"), func.coalesce(func.sum(orders.c.total_cents), 0).label("total")
    ).where(orders.c.user_id == owner, orders.c.state == "completed", orders.c.created_on <= today)
    if days:
        statement = statement.where(orders.c.created_on >= today - timedelta(days=days - 1))
    async with engine.connect() as conn:
        row = (await conn.execute(statement)).one()
    return {"days": days, "completed_count": int(row[0]), "total_cents": int(row[1])}
