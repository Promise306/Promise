import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from uuid import uuid4

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.graph import Emit, RunContext, chat_graph

logger = logging.getLogger(__name__)


def sse(event: str, data: dict) -> str:
    return (
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )


async def events(
    message: str,
    context_factory: Callable[[Emit], RunContext],
    heartbeat_seconds: float,
    stream_timeout: float,
) -> AsyncIterator[str]:
    queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue(maxsize=16)
    request_id = uuid4().hex

    async def emit(event: str, data: dict) -> None:
        await queue.put((event, data))

    async def run(emit: Emit) -> None:
        success = False
        try:
            async with asyncio.timeout(stream_timeout):
                ctx: RunContext = context_factory(emit)
                final = await chat_graph.ainvoke({"message": message}, context=ctx)
                text = final["reply"]
                for offset in range(0, len(text), 12):
                    await emit("delta", {"text": text[offset : offset + 12]})
                await emit("result", final["result"])
                success = True
        except TimeoutError:
            await emit("error", {"code": "timeout", "message": "处理超时，请稍后重试。"})
        except Exception:  # noqa: BLE001
            logger.error("Chat request failed (%s)", request_id)
            await emit("error", {"code": "unavailable", "message": "服务暂时不可用，请稍后重试。"})
        await emit("done", {"ok": success})

    task = asyncio.create_task(run(emit), name=f"chat-{request_id}")
    try:
        yield sse("meta", {"request_id": request_id})
        while True:
            try:
                event, data = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                yield ": heartbeat\n\n"
                continue
            yield sse(event, data)
            if event == "done":
                break
    finally:
        with anyio.CancelScope(shield=True):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


class EventStreamResponse(StreamingResponse):
    # Monitor receive even on ASGI 2.4, where a disconnected client may otherwise
    # leave a producer running until the next attempted send.
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def write() -> None:
            try:
                await self.stream_response(send)
            except OSError:
                pass
            finally:
                group.cancel_scope.cancel()

        try:
            async with anyio.create_task_group() as group:
                group.start_soon(write)
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()
        finally:
            await self.body_iterator.aclose()
