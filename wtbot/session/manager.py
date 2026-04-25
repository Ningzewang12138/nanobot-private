"""Session management for conversation history."""

import asyncio
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from loguru import logger

from wtbot.config.paths import get_legacy_sessions_dir
from wtbot.utils.helpers import ensure_dir, safe_filename


@dataclass
class Session:
    """
    A conversation session.

    Stores messages in JSONL format for easy reading and persistence.

    Important: Messages are append-only for LLM cache efficiency.
    The consolidation process writes summaries to MEMORY.md/HISTORY.md
    but does NOT modify the messages list or get_history() output.
    """

    key: str  # channel:chat_id
    messages: list[dict[str, Any]] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    metadata: dict[str, Any] = field(default_factory=dict)
    last_consolidated: int = 0  # Number of messages already consolidated to files

    # Cached output of get_history(max_messages=0).  Invalidated when the
    # message list grows or the consolidation cursor moves.  Avoids the
    # O(n) slice + _find_legal_start scan on every turn (significant for
    # long sessions where get_history runs at least twice per request:
    # once for the memory consolidation token estimate, once for the
    # context build).  Cache key: (len(messages), last_consolidated).
    _history_cache: list[dict[str, Any]] | None = field(default=None, repr=False, compare=False)
    _history_cache_key: tuple = field(default=(0, 0), repr=False, compare=False)

    def add_message(self, role: str, content: str, **kwargs: Any) -> None:
        """Add a message to the session."""
        msg = {
            "role": role,
            "content": content,
            "timestamp": datetime.now().isoformat(),
            **kwargs
        }
        self.messages.append(msg)
        self.updated_at = datetime.now()
        self._history_cache = None

    @staticmethod
    def _find_legal_start(messages: list[dict[str, Any]]) -> int:
        """Find first index where every tool result has a matching assistant tool_call."""
        declared: set[str] = set()
        start = 0
        for i, msg in enumerate(messages):
            role = msg.get("role")
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        declared.add(str(tc["id"]))
            elif role == "tool":
                tid = msg.get("tool_call_id")
                if tid and str(tid) not in declared:
                    start = i + 1
                    # Rebuild declared set from assistant messages after new start
                    # so subsequent tool results can match their tool_calls.
                    declared.clear()
                    for prev in messages[start:]:
                        if prev.get("role") == "assistant":
                            for tc in prev.get("tool_calls") or []:
                                if isinstance(tc, dict) and tc.get("id"):
                                    declared.add(str(tc["id"]))
        return start

    def get_history(self, max_messages: int = 500) -> list[dict[str, Any]]:
        """Return unconsolidated messages for LLM input, aligned to a legal tool-call boundary.

        Result for ``max_messages=0`` (full history) is cached on the
        Session and reused until messages are appended or the consolidation
        cursor moves.  Other slice sizes are not cached because the call
        sites we care about all use 0.
        """
        if max_messages == 0:
            cache_key = (len(self.messages), self.last_consolidated)
            if self._history_cache is not None and self._history_cache_key == cache_key:
                return self._history_cache

        unconsolidated = self.messages[self.last_consolidated:]
        sliced = unconsolidated if max_messages == 0 else unconsolidated[-max_messages:]

        # Drop leading non-user messages to avoid starting mid-turn when possible.
        for i, message in enumerate(sliced):
            if message.get("role") == "user":
                sliced = sliced[i:]
                break

        # Some providers reject orphan tool results if the matching assistant
        # tool_calls message fell outside the fixed-size history window.
        start = self._find_legal_start(sliced)
        if start:
            sliced = sliced[start:]

        out: list[dict[str, Any]] = []
        for message in sliced:
            entry: dict[str, Any] = {"role": message["role"], "content": message.get("content", "")}
            for key in ("tool_calls", "tool_call_id", "name"):
                if key in message:
                    entry[key] = message[key]
            out.append(entry)

        if max_messages == 0:
            self._history_cache = out
            self._history_cache_key = (len(self.messages), self.last_consolidated)
        return out

    def clear(self) -> None:
        """Clear all messages and reset session to initial state."""
        self.messages = []
        self.last_consolidated = 0
        self.updated_at = datetime.now()
        self._history_cache = None
        self._history_cache_key = (0, 0)

@runtime_checkable
class SessionManagerProtocol(Protocol):
    """Protocol for session management -- allows test doubles to verify the contract."""

    def get_or_create(self, key: str) -> Session: ...
    def save(self, session: Session) -> None: ...
    def delete(self, key: str) -> bool: ...
    def invalidate(self, key: str) -> None: ...
    def list_sessions(self) -> list[dict[str, Any]]: ...
    def session_exists(self, key: str) -> bool: ...


class SessionManager:
    """
    Manages conversation sessions.

    Sessions are stored as JSONL files in the sessions directory.
    """

    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.sessions_dir = ensure_dir(self.workspace / "sessions")
        self.legacy_sessions_dir = get_legacy_sessions_dir()
        self._cache: dict[str, Session] = {}
        self._metadata_cache: dict[str, dict[str, Any]] = {}
        self._metadata_cache_valid = False

    def _get_session_path(self, key: str) -> Path:
        """Get the file path for a session."""
        safe_key = safe_filename(key.replace(":", "_"))
        return self.sessions_dir / f"{safe_key}.jsonl"

    def _get_legacy_session_path(self, key: str) -> Path:
        """Legacy global session path (~/.wtbot/sessions/)."""
        safe_key = safe_filename(key.replace(":", "_"))
        return self.legacy_sessions_dir / f"{safe_key}.jsonl"

    def session_exists(self, key: str) -> bool:
        """Check if a session exists on disk (O(1) file stat, no I/O scan)."""
        return self._get_session_path(key).exists()

    def get_or_create(self, key: str) -> Session:
        """
        Get an existing session or create a new one.

        Args:
            key: Session key (usually channel:chat_id).

        Returns:
            The session.
        """
        if key in self._cache:
            return self._cache[key]

        session = self._load(key)
        if session is None:
            session = Session(key=key)

        self._cache[key] = session
        return session

    def _load(self, key: str) -> Session | None:
        """Load a session from disk."""
        path = self._get_session_path(key)
        if not path.exists():
            legacy_path = self._get_legacy_session_path(key)
            if legacy_path.exists():
                try:
                    shutil.move(str(legacy_path), str(path))
                    logger.info("Migrated session {} from legacy path", key)
                except Exception:
                    logger.exception("Failed to migrate session {}", key)

        if not path.exists():
            return None

        try:
            return self._load_from_path(path, key)
        except Exception as e:
            logger.warning("Failed to load session {}: {}", key, e)
            return None

    @staticmethod
    def _load_from_path(path: Path, key: str) -> Session:
        """Parse a JSONL session file (blocking I/O)."""
        messages: list[dict[str, Any]] = []
        metadata: dict[str, Any] = {}
        created_at = None
        last_consolidated = 0

        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                if data.get("_type") == "metadata":
                    metadata = data.get("metadata", {})
                    created_at = datetime.fromisoformat(data["created_at"]) if data.get("created_at") else None
                    last_consolidated = data.get("last_consolidated", 0)
                else:
                    messages.append(data)

        return Session(
            key=key,
            messages=messages,
            created_at=created_at or datetime.now(),
            metadata=metadata,
            last_consolidated=last_consolidated,
        )

    async def async_load(self, key: str) -> Session | None:
        """Load a session from disk without blocking the event loop."""
        path = self._get_session_path(key)
        if not path.exists():
            return None
        try:
            return await asyncio.to_thread(self._load_from_path, path, key)
        except Exception as e:
            logger.warning("Failed to async-load session {}: {}", key, e)
            return None

    def save(self, session: Session) -> None:
        """Save a session to disk using atomic write (write-to-tmp + rename)."""
        path = self._get_session_path(session.key)
        self._write_session_atomic(path, session)
        self._cache[session.key] = session
        self._metadata_cache_valid = False

    async def async_save(self, session: Session) -> None:
        """Save a session without blocking the event loop."""
        path = self._get_session_path(session.key)
        await asyncio.to_thread(self._write_session_atomic, path, session)
        self._cache[session.key] = session
        self._metadata_cache_valid = False

    @staticmethod
    def _write_session_atomic(path: Path, session: Session) -> None:
        """Write session to a temp file then atomically rename (F4: crash-safe)."""
        metadata_line = {
            "_type": "metadata",
            "key": session.key,
            "created_at": session.created_at.isoformat(),
            "updated_at": session.updated_at.isoformat(),
            "metadata": session.metadata,
            "last_consolidated": session.last_consolidated,
        }
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(metadata_line, ensure_ascii=False) + "\n")
                for msg in session.messages:
                    f.write(json.dumps(msg, ensure_ascii=False) + "\n")
            os.replace(tmp, str(path))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def delete(self, key: str) -> bool:
        """Delete a session from disk and cache.

        Returns:
            True if a file was removed, False if nothing existed.
        """
        self._cache.pop(key, None)
        self._metadata_cache_valid = False
        path = self._get_session_path(key)
        if path.exists():
            path.unlink()
            return True
        return False

    def invalidate(self, key: str) -> None:
        """Remove a session from the in-memory cache."""
        self._cache.pop(key, None)
        self._metadata_cache_valid = False

    def list_sessions(self) -> list[dict[str, Any]]:
        """
        List all sessions (uses metadata cache to avoid re-reading files).

        Returns:
            List of session info dicts.
        """
        if self._metadata_cache_valid and self._metadata_cache:
            return sorted(
                self._metadata_cache.values(),
                key=lambda x: x.get("updated_at", ""),
                reverse=True,
            )

        sessions: dict[str, dict[str, Any]] = {}
        for path in self.sessions_dir.glob("*.jsonl"):
            try:
                with open(path, encoding="utf-8") as f:
                    first_line = f.readline().strip()
                    if first_line:
                        data = json.loads(first_line)
                        if data.get("_type") == "metadata":
                            key = data.get("key") or path.stem.replace("_", ":", 1)
                            sessions[key] = {
                                "key": key,
                                "created_at": data.get("created_at"),
                                "updated_at": data.get("updated_at"),
                                "path": str(path),
                            }
            except Exception as exc:
                logger.warning("Skipped corrupted session file {}: {}", path.name, exc)
                continue

        self._metadata_cache = sessions
        self._metadata_cache_valid = True
        return sorted(sessions.values(), key=lambda x: x.get("updated_at", ""), reverse=True)
