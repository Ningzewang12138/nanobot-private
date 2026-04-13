"""Shared fixtures for nanobot-cli serve mode tests."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from nanobot_cli.api.server import create_app
from nanobot_cli.bus.events import OutboundMessage
from nanobot_cli.session.manager import Session


# ---------------------------------------------------------------------------
# In-memory SessionManager (replaces real disk-backed manager)
# ---------------------------------------------------------------------------

class InMemorySessionManager:
    """Minimal session manager backed by a dict instead of JSONL files."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self.save_calls: list[Session] = []

    def get_or_create(self, key: str) -> Session:
        if key not in self._sessions:
            self._sessions[key] = Session(key=key)
        return self._sessions[key]

    def list_sessions(self) -> list[dict[str, Any]]:
        items = [
            {
                "key": s.key,
                "created_at": s.created_at.isoformat(),
                "updated_at": s.updated_at.isoformat(),
                "path": f"/fake/{s.key}.jsonl",
            }
            for s in self._sessions.values()
        ]
        return sorted(items, key=lambda x: x.get("updated_at", ""), reverse=True)

    def save(self, session: Session) -> None:
        self._sessions[session.key] = session
        self.save_calls.append(session)

    def delete(self, key: str) -> bool:
        if key in self._sessions:
            del self._sessions[key]
            return True
        return False

    def session_exists(self, key: str) -> bool:
        return key in self._sessions

    def invalidate(self, key: str) -> None:
        pass  # no-op for in-memory store


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _default_outbound(**overrides: Any) -> OutboundMessage:
    """Build an OutboundMessage with sensible defaults."""
    defaults: dict[str, Any] = {
        "channel": "api",
        "chat_id": "default",
        "content": "Hello from agent",
        "metadata": {"usage": {"input_tokens": 10, "output_tokens": 5}},
    }
    defaults.update(overrides)
    return OutboundMessage(**defaults)


@pytest.fixture()
def mock_agent_loop() -> AsyncMock:
    from nanobot_cli.bus.queue import MessageBus
    loop = AsyncMock()
    loop.process_direct = AsyncMock(return_value=_default_outbound())
    # Use a real MessageBus so the WS bridge task can properly await messages
    # instead of spinning on an AsyncMock coroutine.
    loop.bus = MessageBus()
    return loop


@pytest.fixture()
def mock_session_manager() -> InMemorySessionManager:
    return InMemorySessionManager()


@pytest.fixture()
def app(mock_agent_loop: AsyncMock, mock_session_manager: InMemorySessionManager):
    return create_app(mock_agent_loop, mock_session_manager)


@pytest.fixture()
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
