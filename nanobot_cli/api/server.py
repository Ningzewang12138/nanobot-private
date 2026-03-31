"""FastAPI server exposing the nanobot-cli agent via REST API."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel, Field

from nanobot_cli import __version__


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None
    channel: str = "api"
    chat_id: str = "default"


class ChatResponse(BaseModel):
    response: str
    session_id: str
    usage: dict[str, int] = Field(default_factory=dict)


class SessionInfo(BaseModel):
    session_id: str
    messages: int
    updated_at: str


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = __version__


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app(agent_loop, session_manager) -> FastAPI:
    """Create a FastAPI app wired to the given AgentLoop.

    Args:
        agent_loop: An initialised ``AgentLoop`` instance.
        session_manager: The ``SessionManager`` used by *agent_loop*.
    """

    app = FastAPI(
        title="nanobot-cli API",
        version=__version__,
        description="REST API for the nanobot-cli agent",
    )

    # Serialise concurrent requests so the agent loop is not re-entered.
    _lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve_session_id(req: ChatRequest) -> str:
        return req.session_id or str(uuid.uuid4())[:12]

    def _session_key(session_id: str, channel: str) -> str:
        return f"{channel}:{session_id}"

    # ------------------------------------------------------------------
    # POST /chat  (synchronous)
    # ------------------------------------------------------------------

    @app.post("/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest):
        sid = _resolve_session_id(req)
        key = _session_key(sid, req.channel)

        async with _lock:
            response = await agent_loop.process_direct(
                content=req.message,
                session_key=key,
                channel=req.channel,
                chat_id=req.chat_id,
            )

        content = response.content if response else ""
        usage = response.metadata.get("usage", {}) if response else {}

        return ChatResponse(response=content, session_id=sid, usage=usage)

    # ------------------------------------------------------------------
    # POST /chat/stream  (SSE)
    # ------------------------------------------------------------------

    @app.post("/chat/stream")
    async def chat_stream(req: ChatRequest):
        sid = _resolve_session_id(req)
        key = _session_key(sid, req.channel)

        async def event_generator():
            queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

            async def on_progress(content: str, **kwargs) -> None:
                await queue.put({"type": "progress", "content": content})

            async def on_stream(delta: str) -> None:
                await queue.put({"type": "delta", "content": delta})

            async def on_stream_end(**kwargs) -> None:
                resuming = kwargs.get("resuming", False)
                if not resuming:
                    await queue.put({"type": "stream_end"})

            async def run_agent():
                try:
                    async with _lock:
                        response = await agent_loop.process_direct(
                            content=req.message,
                            session_key=key,
                            channel=req.channel,
                            chat_id=req.chat_id,
                            on_progress=on_progress,
                            on_stream=on_stream,
                            on_stream_end=on_stream_end,
                        )
                    content = response.content if response else ""
                    usage = response.metadata.get("usage", {}) if response else {}
                    await queue.put({
                        "type": "done",
                        "response": content,
                        "session_id": sid,
                        "usage": usage,
                    })
                except Exception as exc:
                    logger.exception("Agent error during streaming")
                    await queue.put({"type": "error", "error": str(exc)})

            task = asyncio.create_task(run_agent())

            try:
                while True:
                    event = await queue.get()
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                    if event["type"] in ("done", "error"):
                        break
            finally:
                if not task.done():
                    task.cancel()

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------
    # GET /health
    # ------------------------------------------------------------------

    @app.get("/health", response_model=HealthResponse)
    async def health():
        return HealthResponse()

    # ------------------------------------------------------------------
    # GET /sessions
    # ------------------------------------------------------------------

    @app.get("/sessions", response_model=list[SessionInfo])
    async def list_sessions():
        items = session_manager.list_sessions()
        result = []
        for item in items:
            key = item.get("key", "")
            session = session_manager.get_or_create(key)
            # Derive display session_id from key (strip "api:" prefix)
            display_id = key.split(":", 1)[1] if ":" in key else key
            result.append(SessionInfo(
                session_id=display_id,
                messages=len(session.messages),
                updated_at=session.updated_at.isoformat(),
            ))
        return result

    # ------------------------------------------------------------------
    # DELETE /sessions/{session_id}
    # ------------------------------------------------------------------

    @app.delete("/sessions/{session_id}")
    async def delete_session(session_id: str, channel: str = "api"):
        key = _session_key(session_id, channel)
        session = session_manager.get_or_create(key)
        if not session.messages:
            raise HTTPException(status_code=404, detail="Session not found or already empty")
        session.clear()
        session_manager.save(session)
        return {"status": "cleared", "session_id": session_id}

    # ------------------------------------------------------------------
    # CORS (allow browser-based clients on any origin)
    # ------------------------------------------------------------------

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------
    # Static files — Web UI at /ui
    # ------------------------------------------------------------------

    _static_dir = Path(__file__).resolve().parent.parent / "static"
    if _static_dir.is_dir():
        app.mount("/ui", StaticFiles(directory=str(_static_dir), html=True), name="ui")

    return app
