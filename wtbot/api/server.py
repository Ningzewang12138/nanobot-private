"""FastAPI server exposing the wtbot agent via REST API."""

from __future__ import annotations

import asyncio
import hmac
import json
import time
import uuid
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Response,
    Security,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel, Field

from wtbot import __version__

_WS_SKIP_META_KEYS = frozenset(("_progress", "_stream_delta", "_stream_end", "_streamed"))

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
    elapsed_ms: int = 0


class SessionInfo(BaseModel):
    session_id: str
    channel: str = "api"
    messages: int
    updated_at: str


class MessageInfo(BaseModel):
    role: str
    type: str = "message"   # "message" | "action"
    content: str
    thinking: str | None = None
    timestamp: str | None = None


# ---------------------------------------------------------------------------
# Message helpers
# ---------------------------------------------------------------------------

def _extract_text_content(content) -> str:
    """Extract plain text from a string or list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") in ("text", "input_text", "output_text"):
                    text = block.get("text", "")
                    if text:
                        parts.append(text)
        return "\n".join(parts)
    return ""


def _extract_thinking(msg: dict) -> str | None:
    """Return reasoning/thinking text stored alongside an assistant message."""
    reasoning = msg.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning.strip()
    thinking_blocks = msg.get("thinking_blocks")
    if isinstance(thinking_blocks, list):
        parts = []
        for block in thinking_blocks:
            if isinstance(block, dict) and block.get("type") == "thinking":
                text = block.get("thinking") or block.get("text", "")
                if text:
                    parts.append(text)
        return "\n\n".join(parts) if parts else None
    return None


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = __version__


# ---------------------------------------------------------------------------
# WebSocket connection manager
# ---------------------------------------------------------------------------

class WsManager:
    """Tracks active WebSocket connections per session key."""

    def __init__(self) -> None:
        self._conns: dict[str, set[WebSocket]] = {}

    def connect(self, session_key: str, ws: WebSocket) -> None:
        self._conns.setdefault(session_key, set()).add(ws)

    def disconnect(self, session_key: str, ws: WebSocket) -> None:
        conns = self._conns.get(session_key)
        if conns:
            conns.discard(ws)
            if not conns:
                del self._conns[session_key]

    async def broadcast(self, session_key: str, event: dict[str, Any]) -> None:
        conns = self._conns.get(session_key, set())
        if not conns:
            return
        data = json.dumps(event, ensure_ascii=False)
        dead: set[WebSocket] = set()
        for ws in list(conns):
            try:
                await ws.send_text(data)
            except Exception:
                dead.add(ws)
        for ws in dead:
            self.disconnect(session_key, ws)

    def session_count(self) -> int:
        return sum(len(v) for v in self._conns.values())


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app(agent_loop, session_manager, api_config=None, bus=None) -> FastAPI:
    """Create a FastAPI app wired to the given AgentLoop.

    Args:
        agent_loop: An initialised ``AgentLoop`` instance.
        session_manager: The ``SessionManager`` used by *agent_loop*.
        api_config: Optional ``ApiConfig`` for auth and CORS settings.
        bus: Optional ``MessageBus``; when provided, outbound messages are
             fanned out to connected WebSocket clients.
    """
    from wtbot.config.schema import ApiConfig

    cfg = api_config or ApiConfig()
    ws_manager = WsManager()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Start the agent bus loop so that subagent system messages are
        # consumed and processed (session history updated) even after the
        # original SSE connection has closed.
        loop_task = asyncio.create_task(agent_loop.run())

        # Fan out outbound bus messages to connected WebSocket clients.
        ws_task: asyncio.Task | None = None
        if bus is not None:
            async def _ws_outbound_loop() -> None:
                while True:
                    try:
                        msg = await asyncio.wait_for(bus.consume_outbound(), timeout=1.0)
                        meta = msg.metadata or {}
                        if any(meta.get(k) for k in _WS_SKIP_META_KEYS):
                            continue
                        if not msg.content:
                            continue
                        session_key = f"{msg.channel}:{msg.chat_id}"
                        event = {
                            "type": "subagent_result",
                            "content": msg.content,
                            "session_id": msg.chat_id,
                            "channel": msg.channel,
                        }
                        await ws_manager.broadcast(session_key, event)
                    except asyncio.TimeoutError:
                        continue
                    except asyncio.CancelledError:
                        break
                    except Exception as exc:
                        logger.warning("WS outbound consumer error: {}", exc)

            ws_task = asyncio.create_task(_ws_outbound_loop())

        try:
            yield
        finally:
            agent_loop.stop()
            loop_task.cancel()
            if ws_task is not None:
                ws_task.cancel()
            for t in ([loop_task] + ([ws_task] if ws_task else [])):
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass

    app = FastAPI(
        title="wtbot API",
        version=__version__,
        description="REST API for the wtbot agent",
        lifespan=lifespan,
    )

    # CORS — must be added before routes for consistent handling.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-API-Key", "Authorization"],
        # Expose the response-time header so browser JS can read it from CORS responses.
        expose_headers=["X-Response-Time-MS"],
    )

    # Note: a per-request response-time middleware would be the natural fit,
    # but FastAPI's `@app.middleware("http")` decorator wraps the response in
    # BaseHTTPMiddleware which has known crash issues on Windows + asyncio
    # under streaming responses.  Instead, individual route handlers stamp
    # the X-Response-Time-MS header themselves and log via _log_request().

    # ------------------------------------------------------------------
    # Auth — X-API-Key header, skipped when api_key is empty.
    # ------------------------------------------------------------------

    _key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

    if not cfg.api_key:
        logger.warning(
            "API server starting WITHOUT authentication. "
            "Set 'api.api_key' in config or WTBOT_API__API_KEY env var to secure the server."
        )

    async def _require_auth(key: str | None = Security(_key_header)) -> None:
        if not cfg.api_key:
            return  # auth disabled — warn was emitted at startup
        if not key or not hmac.compare_digest(key, cfg.api_key):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

    # ------------------------------------------------------------------
    # Per-session locks — serialise only within a session, not globally.
    # ------------------------------------------------------------------

    _session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()  # F6

    def _get_lock(session_key: str) -> asyncio.Lock:
        lock = _session_locks.get(session_key)
        if lock is None:
            lock = asyncio.Lock()
            _session_locks[session_key] = lock
        return lock

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve_session_id(req: ChatRequest) -> str:
        return req.session_id or str(uuid.uuid4())[:12]

    def _session_key(session_id: str, channel: str) -> str:
        return f"{channel}:{session_id}"

    def _log_elapsed(method: str, path: str, status: int, elapsed_ms: int) -> None:
        """Emit a one-line latency log for operator observability."""
        logger.info("{} {} -> {} elapsed={}ms", method, path, status, elapsed_ms)

    # ------------------------------------------------------------------
    # POST /chat  (synchronous)
    # ------------------------------------------------------------------

    @app.post("/chat", response_model=ChatResponse, dependencies=[Depends(_require_auth)])
    async def chat(req: ChatRequest, response: Response):
        sid = _resolve_session_id(req)
        key = _session_key(sid, req.channel)
        request_start = time.perf_counter()

        try:
            async with _get_lock(key):
                agent_response = await agent_loop.process_direct(
                    content=req.message,
                    session_key=key,
                    channel=req.channel,
                    # Use session_id as chat_id so subagents can route their
                    # results back to the correct session.
                    chat_id=sid,
                )
        except BaseException as exc:
            logger.exception("Sync /chat failed")
            elapsed_ms = int((time.perf_counter() - request_start) * 1000)
            _log_elapsed("POST", "/chat", 500, elapsed_ms)
            raise HTTPException(status_code=500, detail="Internal server error") from exc

        content = agent_response.content if agent_response else ""
        meta = agent_response.metadata if agent_response else {}
        usage = meta.get("usage", {})
        # Prefer the agent's measured elapsed (excludes FastAPI overhead) but
        # fall back to the wall-clock request time if the agent didn't set it.
        elapsed_ms = meta.get("_elapsed_ms") or int((time.perf_counter() - request_start) * 1000)

        response.headers["X-Response-Time-MS"] = str(elapsed_ms)
        _log_elapsed("POST", "/chat", 200, elapsed_ms)

        return ChatResponse(response=content, session_id=sid, usage=usage, elapsed_ms=elapsed_ms)

    # ------------------------------------------------------------------
    # POST /chat/stream  (SSE)
    # ------------------------------------------------------------------

    @app.post("/chat/stream", dependencies=[Depends(_require_auth)])
    async def chat_stream(req: ChatRequest):
        sid = _resolve_session_id(req)
        key = _session_key(sid, req.channel)
        request_start = time.perf_counter()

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
                    async with _get_lock(key):
                        response = await agent_loop.process_direct(
                            content=req.message,
                            session_key=key,
                            channel=req.channel,
                            # Use session_id as chat_id so subagents can route
                            # their results back to the correct session.
                            chat_id=sid,
                            on_progress=on_progress,
                            on_stream=on_stream,
                            on_stream_end=on_stream_end,
                        )
                    content = response.content if response else ""
                    meta = response.metadata if response else {}
                    usage = meta.get("usage", {})
                    # Wall-clock elapsed since the SSE request landed —
                    # includes streaming wait time, so it's the true
                    # user-perceived latency.
                    elapsed_ms = int((time.perf_counter() - request_start) * 1000)
                    _log_elapsed("POST", "/chat/stream", 200, elapsed_ms)
                    await queue.put({
                        "type": "done",
                        "response": content,
                        "session_id": sid,
                        "usage": usage,
                        "elapsed_ms": elapsed_ms,
                    })
                except BaseException as exc:
                    # Must catch BaseException (not just Exception) because
                    # anyio cancel-scope cleanup can raise BaseExceptionGroup.
                    # Without this the queue never receives an event and the
                    # SSE connection hangs indefinitely.
                    logger.exception("Agent error during streaming")
                    try:
                        await queue.put({"type": "error", "error": "Internal server error"})
                    except Exception:
                        pass  # queue itself broken — nothing we can do
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise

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
    # MCP server management
    # ------------------------------------------------------------------

    @app.get("/mcp/servers", dependencies=[Depends(_require_auth)])
    async def mcp_servers():
        """List connected MCP servers and their tools.

        Proactively checks config.json for changes before returning
        so the response always reflects the latest on-disk state.
        """
        await agent_loop.check_mcp_config()
        return agent_loop.get_mcp_status()

    @app.post("/mcp/reload", dependencies=[Depends(_require_auth)])
    async def mcp_reload():
        """Reload MCP servers from config file."""
        from wtbot.config.loader import load_config

        config = load_config()
        result = await agent_loop.reload_mcp(config.tools.mcp_servers)
        return result

    # ------------------------------------------------------------------
    # GET /sessions
    # ------------------------------------------------------------------

    @app.get("/sessions", response_model=list[SessionInfo], dependencies=[Depends(_require_auth)])
    async def list_sessions():
        items = session_manager.list_sessions()
        result = []
        for item in items:
            key = item.get("key", "")
            session = session_manager.get_or_create(key)
            # Split key into channel:session_id
            if ":" in key:
                channel, display_id = key.split(":", 1)
            else:
                channel, display_id = "api", key
            result.append(SessionInfo(
                session_id=display_id,
                channel=channel,
                messages=len(session.messages),
                updated_at=session.updated_at.isoformat(),
            ))
        return result

    # ------------------------------------------------------------------
    # GET /sessions/{session_id}/messages
    # ------------------------------------------------------------------

    @app.get("/sessions/{session_id}/messages", response_model=list[MessageInfo], dependencies=[Depends(_require_auth)])
    async def get_session_messages(session_id: str, channel: str = "api"):
        key = _session_key(session_id, channel)
        if not session_manager.session_exists(key):  # F16: O(1) check
            raise HTTPException(status_code=404, detail="Session not found")
        session = session_manager.get_or_create(key)
        result = []
        for msg in session.messages:
            role = msg.get("role", "")
            if role not in ("user", "assistant"):
                continue

            content = _extract_text_content(msg.get("content") or "")
            thinking = _extract_thinking(msg)
            timestamp = msg.get("timestamp")

            # Emit one action entry per tool call so the UI can show what the agent did.
            if role == "assistant":
                for tc in (msg.get("tool_calls") or []):
                    fn = tc.get("function", {})
                    name = fn.get("name", "unknown")
                    try:
                        args = json.loads(fn.get("arguments", "{}"))
                        first_str = next((v for v in args.values() if isinstance(v, str)), None)
                        label = f'{name}("{first_str[:50]}")' if first_str else name
                    except Exception:
                        label = name
                    result.append(MessageInfo(
                        role="assistant", type="action", content=label, timestamp=timestamp
                    ))

            if content.strip() or thinking:
                result.append(MessageInfo(
                    role=role,
                    type="message",
                    content=content,
                    thinking=thinking,
                    timestamp=timestamp,
                ))
        return result

    # ------------------------------------------------------------------
    # DELETE /sessions/{session_id}
    # ------------------------------------------------------------------

    @app.delete("/sessions/{session_id}", dependencies=[Depends(_require_auth)])
    async def delete_session(session_id: str, channel: str = "api"):
        key = _session_key(session_id, channel)
        deleted = session_manager.delete(key)
        if not deleted:
            raise HTTPException(status_code=404, detail="Session not found")
        return {"status": "deleted", "session_id": session_id}

    # ------------------------------------------------------------------
    # WebSocket /ws/{session_id}
    # Push async events (subagent results, background tasks) to the client.
    # ------------------------------------------------------------------

    @app.websocket("/ws/{session_id}")
    async def ws_endpoint(
        websocket: WebSocket,
        session_id: str,
        channel: str = "api",
        api_key: str | None = Query(default=None, alias="api_key"),
    ):
        # Auth: check query-param api_key when a server key is configured.
        if cfg.api_key and (not api_key or not hmac.compare_digest(api_key, cfg.api_key)):
            await websocket.close(code=4001, reason="Unauthorized")
            return

        await websocket.accept()
        session_key = _session_key(session_id, channel)
        ws_manager.connect(session_key, websocket)
        logger.info("WS connected: {} ({})", session_id, session_key)

        try:
            while True:
                # Wait for a client message or ping timeout.
                try:
                    await asyncio.wait_for(websocket.receive_text(), timeout=25.0)
                    # Ignore client-sent text (could be a keep-alive ping).
                except asyncio.TimeoutError:
                    # Send a server-side ping to detect dead connections.
                    await websocket.send_text(json.dumps({"type": "ping"}))
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            ws_manager.disconnect(session_key, websocket)
            logger.info("WS disconnected: {}", session_id)

    # ------------------------------------------------------------------
    # Static files — Web UI at /ui
    # ------------------------------------------------------------------

    _static_dir = Path(__file__).resolve().parent.parent / "static"
    if _static_dir.is_dir():
        app.mount("/ui", StaticFiles(directory=str(_static_dir), html=True), name="ui")

    return app
