import asyncio
import os

from sqlalchemy import text

from app.db import engine_for, initialize_demo


async def main() -> None:
    engine = engine_for(os.environ["BOOTSTRAP_DATABASE_URL"])
    accounts = (
        ("duoquery", "QUERY_PASSWORD", ("users", "companions", "orders")),
        ("duostats", "ANALYTICS_PASSWORD", ("daily_order_metrics",)),
    )
    try:
        await initialize_demo(engine)
        async with engine.begin() as conn:
            for username, env_name, tables in accounts:
                account = f"'{username}'@'%'"
                parameters = {"password": os.environ[env_name]}
                await conn.execute(
                    text(f"CREATE USER IF NOT EXISTS {account} IDENTIFIED BY :password"),
                    parameters,
                )
                await conn.execute(
                    text(f"ALTER USER {account} IDENTIFIED BY :password"),
                    parameters,
                )
                for table in tables:
                    await conn.execute(text(f"GRANT SELECT ON duoqueue.{table} TO {account}"))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
