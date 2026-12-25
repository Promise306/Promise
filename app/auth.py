from asyncio import to_thread
from datetime import UTC, datetime, timedelta

import jwt
from argon2.exceptions import VerificationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import password_hasher, users
from app.models import Identity, Login

ISSUER = "duoqueue"
AUDIENCE = "duoqueue-api"
PROFILE = (users.c.id, users.c.username, users.c.display_name, users.c.role)


async def authenticate(engine: AsyncEngine, credentials: Login, dummy_hash: str) -> Identity | None:
    async with engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    select(*PROFILE, users.c.password_hash).where(
                        users.c.username == credentials.username
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
    try:
        await to_thread(
            password_hasher.verify,
            row.password_hash if row else dummy_hash,
            credentials.password,
        )
    except VerificationError:
        return None
    return (
        Identity.model_validate({field.name: row[field.name] for field in PROFILE}) if row else None
    )


def sign_token(identity: Identity, secret: str) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(identity.id),
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + timedelta(hours=1),
        },
        secret,
        algorithm="HS256",
    )


async def load_identity(engine: AsyncEngine, token: str, secret: str) -> Identity | None:
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer=ISSUER,
            audience=AUDIENCE,
            options={"require": ["sub", "iss", "aud", "iat", "exp"]},
        )
        user_id = int(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None
    if not 0 < user_id < 2**31:
        return None
    async with engine.connect() as conn:
        row = (
            (await conn.execute(select(*PROFILE).where(users.c.id == user_id)))
            .mappings()
            .one_or_none()
        )
    return Identity.model_validate(dict(row)) if row else None
