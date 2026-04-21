"""Comprehensive tests for the nanobot-cli REST API serve mode.

Covers all five endpoints exposed by ``nanobot_cli.api.server.create_app``:
    GET  /health
    POST /chat
    POST /chat/stream
    GET  /sessions
    DELETE /sessions/{session_id}
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

import nanobot_cli
from nanobot_cli.bus.events import OutboundMessage
from tests.conftest import InMemorySessionManager, _default_outbound


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_sse_events(body: bytes) -> list[dict[str, Any]]:
    """Parse ``data: {json}\\n\\n`` SSE lines into a list of dicts."""
    events: list[dict[str, Any]] = []
    for line in body.decode().splitlines():
        line = line.strip()
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: "):]))
    return events


# ===================================================================
# A. GET /health
# ===================================================================

class TestHealth:

    async def test_health_returns_ok(self, client: httpx.AsyncClient):
        r = await client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ok"
        assert data["version"] == nanobot_cli.__version__

    async def test_health_version_matches_package(self, client: httpx.AsyncClient):
        r = await client.get("/health")
        assert r.json()["version"] == nanobot_cli.__version__


# ===================================================================
# B. POST /chat  (synchronous)
# ===================================================================

class TestChat:

    async def test_chat_basic_response(self, client: httpx.AsyncClient):
        r = await client.post("/chat", json={"message": "Hi"})
        assert r.status_code == 200
        data = r.json()
        assert data["response"] == "Hello from agent"
        assert data["session_id"]  # non-empty
        assert data["usage"] == {"input_tokens": 10, "output_tokens": 5}

    async def test_chat_auto_generates_session_id(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        r = await client.post("/chat", json={"message": "Hi"})
        sid = r.json()["session_id"]
        assert len(sid) == 12  # uuid4()[:12]

        call_kwargs = mock_agent_loop.process_direct.call_args
        assert call_kwargs.kwargs["session_key"] == f"api:{sid}"

    async def test_chat_custom_session_id(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        r = await client.post("/chat", json={"message": "Hi", "session_id": "my-session"})
        assert r.json()["session_id"] == "my-session"

        call_kwargs = mock_agent_loop.process_direct.call_args
        assert call_kwargs.kwargs["session_key"] == "api:my-session"

    async def test_chat_custom_channel(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        r = await client.post(
            "/chat",
            json={"message": "Hi", "session_id": "s1", "channel": "telegram"},
        )
        assert r.status_code == 200
        call_kwargs = mock_agent_loop.process_direct.call_args
        assert call_kwargs.kwargs["session_key"] == "telegram:s1"
        assert call_kwargs.kwargs["channel"] == "telegram"

    async def test_chat_uses_session_id_as_chat_id(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        # chat_id is always the resolved session_id so that subagent results
        # can route back to the correct session via the bus.
        await client.post(
            "/chat",
            json={"message": "Hi", "session_id": "s1", "chat_id": "room42"},
        )
        call_kwargs = mock_agent_loop.process_direct.call_args
        assert call_kwargs.kwargs["chat_id"] == "s1"

    async def test_chat_agent_returns_none(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        mock_agent_loop.process_direct.return_value = None
        r = await client.post("/chat", json={"message": "Hi"})
        assert r.status_code == 200
        data = r.json()
        assert data["response"] == ""
        assert data["usage"] == {}

    async def test_chat_agent_returns_no_usage(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        mock_agent_loop.process_direct.return_value = _default_outbound(metadata={})
        r = await client.post("/chat", json={"message": "Hi"})
        assert r.json()["usage"] == {}

    async def test_chat_missing_message_field(self, client: httpx.AsyncClient):
        r = await client.post("/chat", json={})
        assert r.status_code == 422

    async def test_chat_passes_correct_kwargs(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        await client.post(
            "/chat",
            json={
                "message": "Say hello",
                "session_id": "s1",
                "channel": "web",
                "chat_id": "room1",
            },
        )
        call_kwargs = mock_agent_loop.process_direct.call_args.kwargs
        assert call_kwargs["content"] == "Say hello"
        assert call_kwargs["session_key"] == "web:s1"
        assert call_kwargs["channel"] == "web"
        assert call_kwargs["chat_id"] == "s1"  # always session_id for subagent routing
        # Sync endpoint should NOT pass streaming callbacks
        assert "on_progress" not in call_kwargs
        assert "on_stream" not in call_kwargs
        assert "on_stream_end" not in call_kwargs


# ===================================================================
# C. POST /chat/stream  (SSE)
# ===================================================================

class TestChatStream:

    async def test_stream_basic_sse_format(self, client: httpx.AsyncClient):
        r = await client.post("/chat/stream", json={"message": "Hi"})
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers.get("cache-control") == "no-cache"
        assert r.headers.get("x-accel-buffering") == "no"

    async def test_stream_done_event_content(self, client: httpx.AsyncClient):
        r = await client.post(
            "/chat/stream", json={"message": "Hi", "session_id": "s1"},
        )
        events = parse_sse_events(r.content)
        done = [e for e in events if e["type"] == "done"]
        assert len(done) == 1
        assert done[0]["response"] == "Hello from agent"
        assert done[0]["session_id"] == "s1"
        assert done[0]["usage"] == {"input_tokens": 10, "output_tokens": 5}

    async def test_stream_delta_events(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        async def fake_process(content, session_key, channel, chat_id, **kw):
            if kw.get("on_stream"):
                await kw["on_stream"]("chunk1")
                await kw["on_stream"]("chunk2")
            if kw.get("on_stream_end"):
                await kw["on_stream_end"]()
            return _default_outbound(content="chunk1chunk2")

        mock_agent_loop.process_direct.side_effect = fake_process
        r = await client.post("/chat/stream", json={"message": "Hi"})
        events = parse_sse_events(r.content)

        types = [e["type"] for e in events]
        assert types == ["delta", "delta", "stream_end", "done"]
        assert events[0]["content"] == "chunk1"
        assert events[1]["content"] == "chunk2"

    async def test_stream_progress_event(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        async def fake_process(content, session_key, channel, chat_id, **kw):
            if kw.get("on_progress"):
                await kw["on_progress"]("Thinking...")
            return _default_outbound()

        mock_agent_loop.process_direct.side_effect = fake_process
        r = await client.post("/chat/stream", json={"message": "Hi"})
        events = parse_sse_events(r.content)

        progress = [e for e in events if e["type"] == "progress"]
        assert len(progress) == 1
        assert progress[0]["content"] == "Thinking..."

    async def test_stream_on_stream_end_resuming_suppressed(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        """on_stream_end(resuming=True) should NOT emit a stream_end event."""
        async def fake_process(content, session_key, channel, chat_id, **kw):
            if kw.get("on_stream"):
                await kw["on_stream"]("a")
            if kw.get("on_stream_end"):
                await kw["on_stream_end"](resuming=True)  # suppressed
                await kw["on_stream_end"]()                # emitted
            return _default_outbound(content="a")

        mock_agent_loop.process_direct.side_effect = fake_process
        r = await client.post("/chat/stream", json={"message": "Hi"})
        events = parse_sse_events(r.content)

        stream_ends = [e for e in events if e["type"] == "stream_end"]
        assert len(stream_ends) == 1

    async def test_stream_agent_returns_none(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        mock_agent_loop.process_direct.return_value = None
        r = await client.post("/chat/stream", json={"message": "Hi"})
        events = parse_sse_events(r.content)
        done = [e for e in events if e["type"] == "done"]
        assert len(done) == 1
        assert done[0]["response"] == ""
        assert done[0]["usage"] == {}

    async def test_stream_agent_raises_exception(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        mock_agent_loop.process_direct.side_effect = RuntimeError("LLM failed")
        r = await client.post("/chat/stream", json={"message": "Hi"})
        events = parse_sse_events(r.content)

        error = [e for e in events if e["type"] == "error"]
        assert len(error) == 1
        assert "Internal server error" in error[0]["error"]
        assert not any(e["type"] == "done" for e in events)

    async def test_stream_session_id_in_done(self, client: httpx.AsyncClient):
        r = await client.post(
            "/chat/stream", json={"message": "Hi", "session_id": "custom-id"},
        )
        events = parse_sse_events(r.content)
        done = [e for e in events if e["type"] == "done"][0]
        assert done["session_id"] == "custom-id"

    async def test_stream_auto_session_id_in_done(self, client: httpx.AsyncClient):
        r = await client.post("/chat/stream", json={"message": "Hi"})
        events = parse_sse_events(r.content)
        done = [e for e in events if e["type"] == "done"][0]
        assert len(done["session_id"]) == 12

    async def test_stream_callbacks_are_passed(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        captured: dict[str, Any] = {}

        async def fake_process(content, session_key, channel, chat_id, **kw):
            captured.update(kw)
            return _default_outbound()

        mock_agent_loop.process_direct.side_effect = fake_process
        await client.post("/chat/stream", json={"message": "Hi"})

        assert callable(captured.get("on_progress"))
        assert callable(captured.get("on_stream"))
        assert callable(captured.get("on_stream_end"))

    async def test_stream_empty_message_is_valid(self, client: httpx.AsyncClient):
        r = await client.post("/chat/stream", json={"message": ""})
        assert r.status_code == 200


# ===================================================================
# D. GET /sessions
# ===================================================================

class TestSessionsList:

    async def test_sessions_empty(self, client: httpx.AsyncClient):
        r = await client.get("/sessions")
        assert r.status_code == 200
        assert r.json() == []

    async def test_sessions_with_data(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:sess1")
        session.add_message("user", "Hello")
        session.add_message("assistant", "Hi there")

        r = await client.get("/sessions")
        data = r.json()
        assert len(data) == 1
        assert data[0]["session_id"] == "sess1"
        assert data[0]["channel"] == "api"
        assert data[0]["messages"] == 2
        # updated_at should be a valid ISO timestamp
        datetime.fromisoformat(data[0]["updated_at"])

    async def test_sessions_display_id_strips_channel_prefix(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        mock_session_manager.get_or_create("telegram:abc123")
        r = await client.get("/sessions")
        assert r.json()[0]["session_id"] == "abc123"
        assert r.json()[0]["channel"] == "telegram"

    async def test_sessions_multiple(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        s1 = mock_session_manager.get_or_create("api:one")
        s1.add_message("user", "msg1")
        s2 = mock_session_manager.get_or_create("api:two")
        s2.add_message("user", "msg2")
        s2.add_message("assistant", "reply")

        r = await client.get("/sessions")
        data = r.json()
        assert len(data) == 2
        ids = {d["session_id"] for d in data}
        assert ids == {"one", "two"}



# ===================================================================
# E. DELETE /sessions/{session_id}
# ===================================================================

class TestDeleteSession:

    async def test_delete_session_success(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:sess1")
        session.add_message("user", "Hello")

        r = await client.delete("/sessions/sess1")
        assert r.status_code == 200
        assert r.json() == {"status": "deleted", "session_id": "sess1"}
        # Session should be removed from manager entirely
        assert "api:sess1" not in mock_session_manager._sessions

    async def test_delete_session_not_found(self, client: httpx.AsyncClient):
        r = await client.delete("/sessions/nonexistent")
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    async def test_delete_session_empty_still_deleted(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        mock_session_manager.get_or_create("api:empty-sess")  # no messages but exists
        r = await client.delete("/sessions/empty-sess")
        assert r.status_code == 200  # empty sessions can be deleted too
        assert "api:empty-sess" not in mock_session_manager._sessions

    async def test_delete_session_custom_channel(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("telegram:s1")
        session.add_message("user", "Hello")

        r = await client.delete("/sessions/s1", params={"channel": "telegram"})
        assert r.status_code == 200
        assert "telegram:s1" not in mock_session_manager._sessions

    async def test_delete_session_removed_from_list(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        s1 = mock_session_manager.get_or_create("api:s1")
        s1.add_message("user", "Hello")
        s2 = mock_session_manager.get_or_create("api:s2")
        s2.add_message("user", "World")

        await client.delete("/sessions/s1")

        r = await client.get("/sessions")
        ids = {s["session_id"] for s in r.json()}
        assert "s1" not in ids
        assert "s2" in ids


# ===================================================================
# F. GET /sessions/{session_id}/messages
# ===================================================================

class TestSessionMessages:

    async def test_messages_returns_history(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:chat1")
        session.add_message("user", "Hello")
        session.add_message("assistant", "Hi there!")

        r = await client.get("/sessions/chat1/messages")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 2
        assert data[0]["role"] == "user"
        assert data[0]["content"] == "Hello"
        assert data[1]["role"] == "assistant"
        assert data[1]["content"] == "Hi there!"

    async def test_messages_not_found(self, client: httpx.AsyncClient):
        r = await client.get("/sessions/nonexistent/messages")
        assert r.status_code == 404

    async def test_messages_custom_channel(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("cli:direct")
        session.add_message("user", "from CLI")
        session.add_message("assistant", "response")

        r = await client.get("/sessions/direct/messages", params={"channel": "cli"})
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 2
        assert data[0]["content"] == "from CLI"

    async def test_messages_skips_tool_messages(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:tools")
        session.add_message("user", "search something")
        session.add_message("tool", "tool result data")  # should be skipped
        session.add_message("assistant", "Here are the results")

        r = await client.get("/sessions/tools/messages")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 2
        roles = [m["role"] for m in data]
        assert "tool" not in roles

    async def test_messages_empty_session(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        mock_session_manager.get_or_create("api:empty")
        r = await client.get("/sessions/empty/messages")
        assert r.status_code == 200
        assert r.json() == []

    async def test_messages_extracts_list_content(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:listcontent")
        session.messages.append({
            "role": "user",
            "content": [{"type": "text", "text": "Hello from list"}],
            "timestamp": "2026-01-01T00:00:00",
        })
        r = await client.get("/sessions/listcontent/messages")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 1
        assert data[0]["content"] == "Hello from list"

    async def test_messages_includes_reasoning_content(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:thinking")
        session.messages.append({
            "role": "user",
            "content": "What is 2+2?",
            "timestamp": "2026-01-01T00:00:00",
        })
        session.messages.append({
            "role": "assistant",
            "content": "It is 4.",
            "reasoning_content": "2 plus 2 equals 4, clearly.",
            "timestamp": "2026-01-01T00:00:01",
        })
        r = await client.get("/sessions/thinking/messages")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 2
        assert data[1]["thinking"] == "2 plus 2 equals 4, clearly."
        assert data[1]["content"] == "It is 4."

    async def test_messages_includes_tool_actions(
        self,
        client: httpx.AsyncClient,
        mock_session_manager: InMemorySessionManager,
    ):
        session = mock_session_manager.get_or_create("api:toolactions")
        session.messages.append({"role": "user", "content": "search for python"})
        session.messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "tc1", "type": "function",
                "function": {"name": "web_search", "arguments": '{"query": "python async"}'},
            }],
        })
        session.messages.append({"role": "assistant", "content": "Here are the results."})

        r = await client.get("/sessions/toolactions/messages")
        assert r.status_code == 200
        data = r.json()

        types = [m["type"] for m in data]
        assert "action" in types

        action = next(m for m in data if m["type"] == "action")
        assert "web_search" in action["content"]
        assert action["role"] == "assistant"

        # Final assistant message is still present
        messages = [m for m in data if m["type"] == "message"]
        assert any(m["content"] == "Here are the results." for m in messages)


# ===================================================================
# G. Edge Cases
# ===================================================================

class TestEdgeCases:

    async def test_chat_same_session_requests_serialized(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        """Two concurrent /chat POSTs for the SAME session should be serialized."""
        timestamps: list[tuple[float, float]] = []

        async def slow_process(content, session_key, channel, chat_id, **kw):
            start = time.monotonic()
            await asyncio.sleep(0.05)
            end = time.monotonic()
            timestamps.append((start, end))
            return _default_outbound()

        mock_agent_loop.process_direct.side_effect = slow_process

        # Both requests share the same session_id → same lock → must serialize.
        await asyncio.gather(
            client.post("/chat", json={"message": "A", "session_id": "shared"}),
            client.post("/chat", json={"message": "B", "session_id": "shared"}),
        )

        assert len(timestamps) == 2
        first, second = sorted(timestamps, key=lambda t: t[0])
        assert second[0] >= first[1] - 0.01  # second starts after first ends

    async def test_chat_different_sessions_run_in_parallel(
        self, client: httpx.AsyncClient, mock_agent_loop: AsyncMock,
    ):
        """Two concurrent /chat POSTs for DIFFERENT sessions should run in parallel."""
        timestamps: list[tuple[float, float]] = []

        async def slow_process(content, session_key, channel, chat_id, **kw):
            start = time.monotonic()
            await asyncio.sleep(0.05)
            end = time.monotonic()
            timestamps.append((start, end))
            return _default_outbound()

        mock_agent_loop.process_direct.side_effect = slow_process

        await asyncio.gather(
            client.post("/chat", json={"message": "A", "session_id": "sess-a"}),
            client.post("/chat", json={"message": "B", "session_id": "sess-b"}),
        )

        assert len(timestamps) == 2
        first, second = sorted(timestamps, key=lambda t: t[0])
        # Parallel: second should start before first ends (overlap).
        assert second[0] < first[1]

    async def test_unknown_endpoint_returns_404(self, client: httpx.AsyncClient):
        r = await client.get("/nonexistent")
        assert r.status_code == 404

    async def test_chat_extra_fields_ignored(self, client: httpx.AsyncClient):
        r = await client.post(
            "/chat",
            json={"message": "Hi", "extra_field": "should be ignored"},
        )
        assert r.status_code == 200
        assert r.json()["response"] == "Hello from agent"


# ---------------------------------------------------------------------------
# save_config provider-stub tests
# ---------------------------------------------------------------------------

class TestSaveConfigProviderStub:
    """save_config should always leave a visible providers entry in the file."""

    def test_fresh_config_keeps_anthropic_stub(self, tmp_path):
        """Default model is anthropic/* → stub should be anthropic."""
        from nanobot_cli.config.loader import save_config
        from nanobot_cli.config.schema import Config

        cfg = Config()
        dest = tmp_path / "config.json"
        save_config(cfg, dest)

        data = json.loads(dest.read_text())
        assert "providers" in data, "providers node must be present"
        assert "anthropic" in data["providers"]
        assert data["providers"]["anthropic"]["apiKey"] == ""

    def test_fresh_config_deepseek_model_keeps_deepseek_stub(self, tmp_path):
        """Model prefix 'deepseek/' → stub should be deepseek."""
        from nanobot_cli.config.loader import save_config
        from nanobot_cli.config.schema import Config

        cfg = Config()
        cfg.agents.defaults.model = "deepseek/deepseek-chat"
        dest = tmp_path / "config.json"
        save_config(cfg, dest)

        data = json.loads(dest.read_text())
        assert "providers" in data
        assert "deepseek" in data["providers"]
        assert data["providers"]["deepseek"]["apiKey"] == ""

    def test_configured_provider_kept_empty_ones_stripped(self, tmp_path):
        """Configured provider survives; empty siblings are still stripped."""
        from nanobot_cli.config.loader import save_config
        from nanobot_cli.config.schema import Config

        cfg = Config()
        cfg.providers.openrouter.api_key = "sk-or-abc"
        dest = tmp_path / "config.json"
        save_config(cfg, dest)

        data = json.loads(dest.read_text())
        assert "providers" in data
        assert "openrouter" in data["providers"]
        assert data["providers"]["openrouter"]["apiKey"] == "sk-or-abc"
        # Stub must NOT be injected when real providers exist
        assert len(data["providers"]) == 1

    def test_unknown_model_prefix_falls_back_to_anthropic(self, tmp_path):
        """Unrecognised model prefix → fall back to anthropic stub."""
        from nanobot_cli.config.loader import save_config
        from nanobot_cli.config.schema import Config

        cfg = Config()
        cfg.agents.defaults.model = "unknown-vendor/some-model"
        dest = tmp_path / "config.json"
        save_config(cfg, dest)

        data = json.loads(dest.read_text())
        assert "providers" in data
        assert "anthropic" in data["providers"]


# ---------------------------------------------------------------------------
# AgentRunner LLM-error recovery tests
# ---------------------------------------------------------------------------

class TestAgentRunnerErrorRecovery:
    """AgentRunner should recover from LLM errors instead of terminating."""

    def _make_registry(self):
        from nanobot_cli.agent.tools.registry import ToolRegistry
        return ToolRegistry()

    def _make_spec(self, responses, *, max_llm_errors=3, max_iterations=10):
        from unittest.mock import AsyncMock
        from nanobot_cli.agent.runner import AgentRunSpec, AgentRunner
        from nanobot_cli.providers.base import LLMProvider, LLMResponse

        class MockProvider(LLMProvider):
            def __init__(self, resps):
                super().__init__()
                self._resps = list(resps)
                self._idx = 0

            async def chat(self, **kw):
                r = self._resps[self._idx]
                self._idx = min(self._idx + 1, len(self._resps) - 1)
                return r

            def get_default_model(self): return "mock"

            async def chat_with_retry(self, **kw):
                return await self.chat(**kw)

            async def chat_stream_with_retry(self, **kw):
                return await self.chat(**kw)

        provider = MockProvider(responses)
        runner = AgentRunner(provider)
        spec = AgentRunSpec(
            initial_messages=[{"role": "user", "content": "Hi"}],
            tools=self._make_registry(),
            model="mock",
            max_iterations=max_iterations,
            max_llm_errors=max_llm_errors,
        )
        return runner, spec

    @pytest.mark.asyncio
    async def test_single_error_then_success_continues(self):
        """One LLM error followed by a good response → task completes."""
        from nanobot_cli.providers.base import LLMResponse

        error_resp = LLMResponse(content="Error: overloaded", finish_reason="error")
        ok_resp = LLMResponse(content="Done!", finish_reason="stop")

        runner, spec = self._make_spec([error_resp, ok_resp])
        result = await runner.run(spec)

        assert result.stop_reason == "completed"
        assert result.final_content == "Done!"
        assert result.error is not None  # error was recorded

    @pytest.mark.asyncio
    async def test_errors_up_to_limit_then_terminates(self):
        """max_llm_errors consecutive errors → stop_reason='error'."""
        from nanobot_cli.providers.base import LLMResponse

        error_resp = LLMResponse(content="Error: 503", finish_reason="error")

        runner, spec = self._make_spec([error_resp] * 5, max_llm_errors=3)
        result = await runner.run(spec)

        assert result.stop_reason == "error"

    @pytest.mark.asyncio
    async def test_error_counter_resets_after_success(self):
        """Error counter resets on a successful call; a later error gets a fresh budget."""
        from nanobot_cli.providers.base import LLMResponse, ToolCallRequest

        # error → ok (with tool) → error → ok (final)
        tc = ToolCallRequest(id="1", name="nonexistent_tool", arguments={})
        error1 = LLMResponse(content="Error: timeout", finish_reason="error")
        with_tool = LLMResponse(content=None, tool_calls=[tc], finish_reason="tool_calls")
        error2 = LLMResponse(content="Error: timeout", finish_reason="error")
        final_ok = LLMResponse(content="All done", finish_reason="stop")

        runner, spec = self._make_spec(
            [error1, with_tool, error2, final_ok],
            max_llm_errors=2,
            max_iterations=20,
        )
        result = await runner.run(spec)

        assert result.stop_reason == "completed"
        assert result.final_content == "All done"

    @pytest.mark.asyncio
    async def test_recovery_message_injected_into_messages(self):
        """After an LLM error the messages list must contain a recovery user message."""
        from nanobot_cli.providers.base import LLMResponse

        error_resp = LLMResponse(content="Error: rate limit", finish_reason="error")
        ok_resp = LLMResponse(content="Recovered!", finish_reason="stop")

        runner, spec = self._make_spec([error_resp, ok_resp])
        result = await runner.run(spec)

        # Find the recovery injection in messages
        recovery_msgs = [
            m for m in result.messages
            if m.get("role") == "user" and "[System:" in (m.get("content") or "")
        ]
        assert recovery_msgs, "Recovery message should be injected into message history"

    def test_transient_error_markers_include_network_errors(self):
        """Extended _TRANSIENT_ERROR_MARKERS should cover common network errors."""
        from nanobot_cli.providers.base import LLMProvider

        # Use realistic error strings that match tightened markers
        realistic_errors = (
            "getaddrinfo failed",
            "connection reset by peer",
            "ssl error: certificate verify failed",
            "dns resolution failed",
            "quota exceeded for model",
            "eof occurred in violation of protocol",
        )
        for err in realistic_errors:
            assert LLMProvider._is_transient_error(f"Error calling LLM: {err}"), \
                f"'{err}' should be recognised as transient"

        # Verify that bare words that previously caused false positives
        # are no longer misclassified
        false_positive_strings = (
            "maximum allowed length is 4500",
            "invalid use thereof",
            "you have 500 credits remaining",
        )
        for err in false_positive_strings:
            assert not LLMProvider._is_transient_error(err), \
                f"'{err}' should NOT be classified as transient"


# ===========================================================================
# H. WebSocket /ws/{session_id}
# ===========================================================================

class TestWebSocket:
    """WebSocket endpoint — connection, auth, and bridge tests.

    These tests use starlette.testclient.TestClient (sync) because httpx
    does not support the WebSocket protocol.
    """

    def test_ws_connects_successfully(self, app):
        """WebSocket endpoint accepts connections when no API key is required."""
        from starlette.testclient import TestClient

        with TestClient(app) as client:
            with client.websocket_connect("/ws/my-session"):
                pass  # clean connect/disconnect is sufficient

    def test_ws_rejects_wrong_api_key(self, mock_agent_loop, mock_session_manager):
        """Connection is closed with code 4001 when an incorrect API key is given."""
        from starlette.testclient import TestClient
        from nanobot_cli.api.server import create_app
        from nanobot_cli.config.schema import ApiConfig

        auth_app = create_app(
            mock_agent_loop,
            mock_session_manager,
            api_config=ApiConfig(api_key="secret"),
        )
        with TestClient(auth_app) as client:
            with pytest.raises(Exception):
                with client.websocket_connect("/ws/my-session?api_key=wrong") as ws:
                    ws.receive_text()

    def test_ws_accepts_correct_api_key(self, mock_agent_loop, mock_session_manager):
        """Connection succeeds when the correct API key is provided."""
        from starlette.testclient import TestClient
        from nanobot_cli.api.server import create_app
        from nanobot_cli.config.schema import ApiConfig

        auth_app = create_app(
            mock_agent_loop,
            mock_session_manager,
            api_config=ApiConfig(api_key="secret"),
        )
        with TestClient(auth_app) as client:
            with client.websocket_connect("/ws/my-session?api_key=secret"):
                pass  # clean connect/disconnect confirms acceptance

    def test_ws_no_auth_when_key_empty(self, app):
        """No API key needed when server api_key is empty (default)."""
        from starlette.testclient import TestClient

        with TestClient(app) as client:
            with client.websocket_connect("/ws/open-session?channel=api"):
                pass

    def test_ws_bridge_delivers_subagent_result(self, mock_agent_loop, mock_session_manager):
        """Outbound bus messages are broadcast as subagent_result events over WebSocket."""
        from starlette.testclient import TestClient
        from nanobot_cli.api.server import create_app
        from nanobot_cli.bus.events import OutboundMessage

        bus = mock_agent_loop.bus
        bridge_app = create_app(mock_agent_loop, mock_session_manager, bus=bus)

        with TestClient(bridge_app) as client:
            with client.websocket_connect("/ws/sess1?channel=api") as ws:
                # Publish into the bus inside the app's event loop via the portal.
                client.portal.call(
                    bus.publish_outbound,
                    OutboundMessage(
                        channel="api",
                        chat_id="sess1",
                        content="Result from subagent",
                    ),
                )
                data = ws.receive_json()
                assert data["type"] == "subagent_result"
                assert data["session_id"] == "sess1"
                assert data["content"] == "Result from subagent"


# ===========================================================================
# I. AgentRunner — length-truncation recovery and in-loop compaction
# ===========================================================================

class TestAgentRunnerLengthRecovery:
    """AgentRunner should recover from finish_reason='length' truncations."""

    def _make_spec(self, responses, *, max_length_recoveries=3, max_iterations=20,
                   context_window_tokens=0):
        from nanobot_cli.agent.runner import AgentRunSpec, AgentRunner
        from nanobot_cli.agent.tools.registry import ToolRegistry
        from nanobot_cli.providers.base import LLMProvider

        class MockProvider(LLMProvider):
            def __init__(self, resps):
                super().__init__()
                self._resps = list(resps)
                self._idx = 0

            async def chat(self, **kw):
                r = self._resps[self._idx]
                self._idx = min(self._idx + 1, len(self._resps) - 1)
                return r

            def get_default_model(self): return "mock"

            async def chat_with_retry(self, **kw):
                return await self.chat(**kw)

            async def chat_stream_with_retry(self, **kw):
                return await self.chat(**kw)

        provider = MockProvider(responses)
        runner = AgentRunner(provider)
        spec = AgentRunSpec(
            initial_messages=[{"role": "user", "content": "Write a long essay"}],
            tools=ToolRegistry(),
            model="mock",
            max_iterations=max_iterations,
            max_length_recoveries=max_length_recoveries,
            context_window_tokens=context_window_tokens,
        )
        return runner, spec

    @pytest.mark.asyncio
    async def test_length_truncation_continues_to_completion(self):
        """One 'length' truncation followed by a normal stop → task completes."""
        from nanobot_cli.providers.base import LLMResponse

        truncated = LLMResponse(content="Here is part one...", finish_reason="length")
        final = LLMResponse(content="...and here is the end.", finish_reason="stop")

        runner, spec = self._make_spec([truncated, final])
        result = await runner.run(spec)

        assert result.stop_reason == "completed"
        # The continuation injection must appear in the message history.
        user_msgs = [m for m in result.messages if m.get("role") == "user"]
        assert any("cut off" in (m.get("content") or "") for m in user_msgs), (
            "Expected a length-recovery injection in messages"
        )

    @pytest.mark.asyncio
    async def test_length_truncation_repeated_to_limit(self):
        """max_length_recoveries+1 'length' responses → stop_reason='length'."""
        from nanobot_cli.providers.base import LLMResponse

        truncated = LLMResponse(content="partial...", finish_reason="length")

        runner, spec = self._make_spec([truncated] * 10, max_length_recoveries=3)
        result = await runner.run(spec)

        assert result.stop_reason == "length"

    @pytest.mark.asyncio
    async def test_length_counter_resets_on_normal_stop(self):
        """A normal stop resets the length counter; subsequent truncation gets a fresh budget."""
        from nanobot_cli.providers.base import LLMResponse, ToolCallRequest

        tc = ToolCallRequest(id="t1", name="nonexistent_tool", arguments={})
        # Tool call round (resets counters), then truncation, then final stop.
        tool_resp = LLMResponse(content=None, tool_calls=[tc], finish_reason="tool_calls")
        truncated = LLMResponse(content="cut...", finish_reason="length")
        final = LLMResponse(content="done", finish_reason="stop")

        runner, spec = self._make_spec([tool_resp, truncated, final], max_length_recoveries=1)
        result = await runner.run(spec)

        assert result.stop_reason == "completed"
        assert result.final_content == "done"

    @pytest.mark.asyncio
    async def test_maybe_compact_messages_truncates_old_tool_results(self):
        """_maybe_compact_messages replaces old tool results with placeholders."""
        from nanobot_cli.agent.runner import AgentRunner
        from nanobot_cli.providers.base import LLMProvider

        class _P(LLMProvider):
            async def chat(self, **kw): ...
            def get_default_model(self): return "mock"

        runner = AgentRunner(_P())

        long_content = "x" * 500
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            # Round 1 (old)
            {"role": "assistant", "tool_calls": [{"id": "1"}], "content": ""},
            {"role": "tool", "tool_call_id": "1", "name": "t", "content": long_content},
            # Round 2 (old)
            {"role": "assistant", "tool_calls": [{"id": "2"}], "content": ""},
            {"role": "tool", "tool_call_id": "2", "name": "t", "content": long_content},
            # Round 3 (old)
            {"role": "assistant", "tool_calls": [{"id": "3"}], "content": ""},
            {"role": "tool", "tool_call_id": "3", "name": "t", "content": long_content},
            # Round 4 (recent — kept intact)
            {"role": "assistant", "tool_calls": [{"id": "4"}], "content": ""},
            {"role": "tool", "tool_call_id": "4", "name": "t", "content": long_content},
            # Round 5 (recent — kept intact)
            {"role": "assistant", "tool_calls": [{"id": "5"}], "content": ""},
            {"role": "tool", "tool_call_id": "5", "name": "t", "content": long_content},
            # Round 6 (recent — kept intact)
            {"role": "assistant", "tool_calls": [{"id": "6"}], "content": ""},
            {"role": "tool", "tool_call_id": "6", "name": "t", "content": long_content},
        ]
        # Use a tiny context window to force compaction.
        compacted = runner._maybe_compact_messages(msgs, context_window_tokens=100)

        # Old rounds (1-3) should be compacted.
        tool_msgs = [m for m in compacted if m.get("role") == "tool"]
        old_tool_msgs = tool_msgs[:3]
        recent_tool_msgs = tool_msgs[3:]

        assert all("compacted" in (m.get("content") or "") for m in old_tool_msgs), (
            "Old tool results should be replaced with compaction placeholders"
        )
        assert all(m.get("content") == long_content for m in recent_tool_msgs), (
            "Recent tool results must be preserved intact"
        )

    @pytest.mark.asyncio
    async def test_maybe_compact_messages_skips_when_below_threshold(self):
        """No compaction when token count is below the threshold."""
        from nanobot_cli.agent.runner import AgentRunner
        from nanobot_cli.providers.base import LLMProvider

        class _P(LLMProvider):
            async def chat(self, **kw): ...
            def get_default_model(self): return "mock"

        runner = AgentRunner(_P())
        msgs = [
            {"role": "user", "content": "short message"},
            {"role": "assistant", "tool_calls": [{"id": "1"}], "content": ""},
            {"role": "tool", "tool_call_id": "1", "name": "t", "content": "tiny result"},
        ]
        # Huge context window — threshold should never be hit.
        result = runner._maybe_compact_messages(msgs, context_window_tokens=10_000_000)
        assert result is msgs, "Should return the same list object when no compaction needed"


# ===========================================================================
# J. MCP priority dispatch and session prompt
# ===========================================================================


class TestMcpPriorityDispatch:
    """/mcp and /mcp reload should both be priority commands."""

    def test_mcp_list_is_priority(self):
        from nanobot_cli.command import CommandRouter, register_builtin_commands
        router = CommandRouter()
        register_builtin_commands(router)
        assert router.is_priority("/mcp"), "/mcp should be a priority command"

    def test_mcp_reload_is_priority(self):
        from nanobot_cli.command import CommandRouter, register_builtin_commands
        router = CommandRouter()
        register_builtin_commands(router)
        assert router.is_priority("/mcp reload"), "/mcp reload should be a priority command"

    def test_mcp_unknown_subcommand_is_priority(self):
        from nanobot_cli.command import CommandRouter, register_builtin_commands
        router = CommandRouter()
        register_builtin_commands(router)
        assert router.is_priority("/mcp status"), "Any /mcp subcommand should be priority"

    @pytest.mark.asyncio
    async def test_mcp_reload_dispatches_via_priority(self):
        """dispatch_priority should handle /mcp reload and return immediately."""
        from nanobot_cli.command import CommandRouter, CommandContext, register_builtin_commands
        from nanobot_cli.bus.events import InboundMessage
        from unittest.mock import AsyncMock, MagicMock

        router = CommandRouter()
        register_builtin_commands(router)

        mock_loop = AsyncMock()
        mock_loop.get_mcp_status.return_value = []
        mock_loop.schedule_background = MagicMock()
        msg = InboundMessage(
            channel="cli", sender_id="user", chat_id="direct",
            content="/mcp reload",
        )
        ctx = CommandContext(
            msg=msg, session=None, key="cli:direct",
            raw="/mcp reload", loop=mock_loop,
        )
        result = await router.dispatch_priority(ctx)
        assert result is not None, "Priority dispatch should handle /mcp reload"
        # Reload is now non-blocking: returns immediate ack, actual reload in background
        assert "Reloading" in result.content
        mock_loop.schedule_background.assert_called_once()


class TestSessionPrompt:
    """Session selection prompt logic tests."""

    def test_no_prompt_for_no_sessions(self):
        """When no session exists, returns default key without prompt."""
        from nanobot_cli.cli.commands import _prompt_session_choice
        sm = InMemorySessionManager()
        key = _prompt_session_choice(sm, "cli:direct")
        assert key == "cli:direct"

    def test_no_prompt_when_all_sessions_empty(self):
        """When all sessions have 0 messages, returns default key."""
        from nanobot_cli.cli.commands import _prompt_session_choice
        sm = InMemorySessionManager()
        sm.get_or_create("cli:direct")  # empty
        sm.get_or_create("cli:other")   # empty
        key = _prompt_session_choice(sm, "cli:direct")
        assert key == "cli:direct"

    def test_resume_most_recent_on_default(self, monkeypatch):
        """When user hits Enter (default=1), most recent session is resumed."""
        from nanobot_cli.cli.commands import _prompt_session_choice
        sm = InMemorySessionManager()
        s = sm.get_or_create("cli:direct")
        s.add_message("user", "Hello")
        s.add_message("assistant", "Hi!")

        monkeypatch.setattr("builtins.input", lambda _prompt: "")
        key = _prompt_session_choice(sm, "cli:direct")
        assert key == "cli:direct"
        assert len(sm.get_or_create("cli:direct").messages) == 2

    def test_new_session_choice(self, monkeypatch):
        """Choosing the 'new session' option clears the default session."""
        from nanobot_cli.cli.commands import _prompt_session_choice
        sm = InMemorySessionManager()
        s = sm.get_or_create("cli:direct")
        s.add_message("user", "Old message")
        s.add_message("assistant", "Old reply")

        # With 1 non-empty session, "new" is option 2
        monkeypatch.setattr("builtins.input", lambda _prompt: "2")
        key = _prompt_session_choice(sm, "cli:direct")
        assert key == "cli:direct"
        assert len(sm.get_or_create("cli:direct").messages) == 0

    def test_select_from_multiple_sessions(self, monkeypatch):
        """User can pick a specific session from a multi-session list."""
        import time
        from nanobot_cli.cli.commands import _prompt_session_choice
        sm = InMemorySessionManager()

        s1 = sm.get_or_create("cli:project-a")
        s1.add_message("user", "Working on project A")

        s2 = sm.get_or_create("cli:project-b")
        s2.add_message("user", "Working on project B")
        s2.add_message("assistant", "Got it")
        # Make s2 more recent so it sorts first
        from datetime import datetime, timedelta
        s2.updated_at = datetime.now()
        s1.updated_at = datetime.now() - timedelta(hours=1)

        # list_sessions returns sorted by updated_at desc → s2 first, s1 second
        # Choose "2" → second session (s1 = "cli:project-a")
        monkeypatch.setattr("builtins.input", lambda _prompt: "2")
        key = _prompt_session_choice(sm, "cli:direct")
        assert key == "cli:project-a"

    def test_new_session_from_multiple(self, monkeypatch):
        """'New session' is always the last numbered option."""
        from nanobot_cli.cli.commands import _prompt_session_choice
        sm = InMemorySessionManager()

        s1 = sm.get_or_create("cli:sess1")
        s1.add_message("user", "msg1")
        s2 = sm.get_or_create("cli:sess2")
        s2.add_message("user", "msg2")

        # 2 non-empty sessions → "new" is option 3
        monkeypatch.setattr("builtins.input", lambda _prompt: "3")
        key = _prompt_session_choice(sm, "cli:direct")
        assert key == "cli:direct"


# ===========================================================================
# K. Slash command completer
# ===========================================================================


class TestSlashCompleter:
    """_SlashCompleter should suggest commands when input starts with '/'."""

    def _complete(self, text: str) -> list[str]:
        from prompt_toolkit.document import Document
        from nanobot_cli.cli.commands import _SlashCompleter
        completer = _SlashCompleter()
        doc = Document(text, cursor_position=len(text))
        return [c.text for c in completer.get_completions(doc, None)]

    def test_slash_shows_all_commands(self):
        results = self._complete("/")
        assert "/new" in results
        assert "/stop" in results
        assert "/mcp" in results
        assert "/mcp reload" in results
        assert "/help" in results
        assert "/status" in results
        # /restart was removed — it should no longer appear in completions.
        assert "/restart" not in results

    def test_prefix_filters(self):
        results = self._complete("/mc")
        assert "/mcp" in results
        assert "/mcp reload" in results
        assert "/new" not in results

    def test_full_command_still_matches(self):
        results = self._complete("/new")
        assert results == ["/new"]

    def test_no_completions_without_slash(self):
        assert self._complete("hello") == []
        assert self._complete("") == []

    def test_case_insensitive(self):
        results = self._complete("/MC")
        assert "/mcp" in results

    def test_completions_have_descriptions(self):
        from prompt_toolkit.document import Document
        from nanobot_cli.cli.commands import _SlashCompleter
        completer = _SlashCompleter()
        doc = Document("/new", cursor_position=4)
        completions = list(completer.get_completions(doc, None))
        assert len(completions) == 1
        assert completions[0].display_meta is not None
