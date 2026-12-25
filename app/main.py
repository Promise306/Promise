from asyncio import to_thread
from contextlib import asynccontextmanager
from secrets import token_urlsafe
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.auth import authenticate, load_identity, sign_token
from app.config import Settings
from app.graph import RequestLimit, RunContext
from app.intent import Classifier, DeepSeekClassifier
from app.models import ChatInput, Identity, Login
from app.stream import EventStreamResponse, events

bearer = HTTPBearer(auto_error=False)


def create_app(
    settings: Settings | None = None,
    classifier: Classifier | None = None,
    *,
    trace_args: bool = False,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = settings or Settings()
        primary = db.engine_for(config.database_url)
        analytics = primary
        provider = None
        try:
            if primary.dialect.name == "sqlite":
                await db.initialize_demo(primary)
            elif not config.analytics_database_url:
                raise RuntimeError("ANALYTICS_DATABASE_URL is required with MySQL")
            if config.analytics_database_url:
                analytics = db.engine_for(config.analytics_database_url)
            if classifier is None and config.deepseek_api_key.get_secret_value():
                provider = DeepSeekClassifier(config)
            app.state.database = primary
            app.state.analytics = analytics
            app.state.classifier = classifier or provider
            app.state.config = config
            app.state.limit = RequestLimit(config.analytics_limit)
            app.state.secret = config.jwt_secret.get_secret_value() or token_urlsafe(48)
            app.state.dummy_hash = await to_thread(db.password_hasher.hash, token_urlsafe(24))
            yield
        finally:
            if provider:
                await provider.close()
            if analytics is not primary:
                await analytics.dispose()
            await primary.dispose()

    api = FastAPI(title="DuoQueue API", lifespan=lifespan)

    @api.exception_handler(SQLAlchemyError)
    async def database_unavailable(request: Request, exc: SQLAlchemyError):
        return JSONResponse(status_code=503, content={"detail": "数据库暂时不可用。"})

    @api.get("/api/health")
    async def health(request: Request):
        state = request.app.state
        for engine in {state.database, state.analytics}:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        return {
            "status": "ok",
            "mode": "deepseek" if state.classifier else "rules",
            "database": state.database.dialect.name,
        }

    @api.post("/api/auth/login")
    async def login(credentials: Login, request: Request):
        state = request.app.state
        identity = await authenticate(state.database, credentials, state.dummy_hash)
        if identity is None:
            raise HTTPException(status_code=401, detail="用户名或密码错误。")
        return {"access_token": sign_token(identity, state.secret), "identity": identity}

    async def current_user(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Identity:
        state = request.app.state
        identity = (
            await load_identity(state.database, credentials.credentials, state.secret)
            if credentials
            else None
        )
        if identity is None:
            raise HTTPException(
                status_code=401,
                detail="请重新登录。",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return identity

    @api.post("/api/chat/stream", response_class=EventStreamResponse)
    async def chat(
        payload: ChatInput,
        request: Request,
        identity: Annotated[Identity, Depends(current_user)],
    ):
        state = request.app.state
        config = state.config

        def context_factory(emit):
            return RunContext(
                identity,
                state.database,
                state.analytics,
                state.classifier,
                config.deepseek_timeout,
                state.limit,
                emit,
                trace_args,
            )

        return EventStreamResponse(
            events(
                payload.message, context_factory, config.heartbeat_seconds, config.stream_timeout
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    return api


app = create_app()
