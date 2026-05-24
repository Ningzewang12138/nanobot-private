"""Regression tests for F36 / F37 / F38 — MCP offline must not block AgentLoop.run().

F36 (startup connect)
---------------------
Before F36, ``AgentLoop.run()`` awaited ``_connect_mcp()`` synchronously before
entering its inbound-message consumption loop.  When MCP servers were offline
or unreachable, this blocked the loop for up to 10 seconds (the MCP connect
timeout), during which every user input silently sat in the inbound queue.
On Windows with stdio transports, anyio cancel-scope teardown could extend the
block well past 10 seconds.

The fix spawns ``_connect_mcp`` as a tracked background task
(``_mcp_connect_task``) rather than awaiting it.  ``close_mcp()`` now cancels
this task so shutdown is prompt when the user exits before MCP finishes
connecting.

F37 (idle-tick auto-reload)
---------------------------
After F36, the run() idle tick still awaited ``_maybe_auto_reload_mcp()``
inline every ~5 s.  That routine calls ``reload_mcp()`` when the config mtime
changes — and ``reload_mcp()`` takes ``_mcp_lock`` and performs another 10-
second connect.  In the worst case — config changed while ``/mcp reload``'s
``_bg_reload`` was still holding the lock and timing out — the inline call
stacked two 10 s waits, freezing the inbound loop for ~20 s.  Users reported
this as "after /mcp reload, any input hangs in thinking forever".

F37 spawns the auto-reload as a tracked background task
(``_auto_reload_task``) instead of awaiting inline, and extends
``close_mcp()`` to cancel a stuck reload with a bounded drain.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from wtbot.agent.loop import AgentLoop
from wtbot.bus.events import InboundMessage
from wtbot.bus.queue import MessageBus
from wtbot.providers.base import LLMProvider, LLMResponse


class _StubProvider(LLMProvider):
    """Minimal LLM provider — never invoked in these tests."""

    def __init__(self) -> None:
        super().__init__()

    def get_default_model(self) -> str:
        return "stub-model"

    async def chat(self, **_kw) -> LLMResponse:  # pragma: no cover — not exercised
        return LLMResponse(content="unused", finish_reason="stop")

    async def chat_with_retry(self, **kw) -> LLMResponse:  # pragma: no cover
        return await self.chat(**kw)

    async def chat_stream_with_retry(self, **kw) -> LLMResponse:  # pragma: no cover
        return await self.chat(**kw)


def _make_loop(workspace: Path) -> AgentLoop:
    """Build an AgentLoop configured with one (fake) MCP server entry."""
    bus = MessageBus()
    provider = _StubProvider()
    # mcp_servers just needs to be non-empty so run() decides to spawn
    # _connect_mcp.  The stub installed in each test replaces the real
    # connect coroutine.
    mcp_servers = {
        "offline-server": type(
            "S", (), {"enabled": True, "url": "http://localhost:1/mcp", "type": "http"},
        )(),
    }
    return AgentLoop(
        bus=bus,
        provider=provider,
        workspace=workspace,
        mcp_servers=mcp_servers,
    )


@pytest.mark.asyncio
async def test_run_does_not_block_on_hanging_mcp_connect(tmp_path: Path) -> None:
    """run() must continue past the MCP connect spawn without awaiting it.

    Pre-F36, ``run()`` awaited ``self._connect_mcp(...)`` inline — so a
    hanging connect (unreachable MCP server) would freeze the inbound-message
    loop for the full 10-second connect timeout, during which every user
    input sat unconsumed in the bus queue.

    The fix spawns ``_connect_mcp`` as a tracked asyncio task
    (``_mcp_connect_task``).  This test verifies that ``run()`` reaches
    the ``_running = True`` state and the task-creation site within a tight
    budget, even while the connect coroutine is still pending.
    """
    loop = _make_loop(tmp_path)

    connect_started = asyncio.Event()
    release_connect = asyncio.Event()

    async def _hanging_connect(called_from_run: bool = False) -> None:
        connect_started.set()
        await release_connect.wait()

    loop._connect_mcp = _hanging_connect  # type: ignore[assignment]

    run_task = asyncio.create_task(loop.run())
    try:
        # If run() had awaited _connect_mcp inline, neither of these would
        # ever resolve (the connect hangs forever).  With the fix, run()
        # spawns a task and falls through to the inbound loop, so:
        #   * _connect_mcp is invoked (connect_started becomes set),
        #   * loop._running is flipped to True,
        #   * loop._mcp_connect_task is a live asyncio.Task.
        await asyncio.wait_for(connect_started.wait(), timeout=2.0)
        assert loop._running, "run() must flip _running=True before awaiting anything"
        assert isinstance(loop._mcp_connect_task, asyncio.Task), (
            "_connect_mcp must be spawned as a tracked task, not awaited inline"
        )
        assert not loop._mcp_connect_task.done(), (
            "The hanging connect task should still be pending"
        )
    finally:
        # Release the hanging connect so its task finishes, then stop the
        # run loop.  We cancel run_task directly — avoiding the sentinel-
        # message path keeps us off the _dispatch/_process_message code
        # path and reduces Windows IOCP teardown noise.
        release_connect.set()
        if loop._mcp_connect_task and not loop._mcp_connect_task.done():
            try:
                await asyncio.wait_for(loop._mcp_connect_task, timeout=1.0)
            except BaseException:
                pass
        loop.stop()
        run_task.cancel()
        try:
            await run_task
        except BaseException:
            pass


@pytest.mark.asyncio
async def test_close_mcp_cancels_hanging_connect(tmp_path: Path) -> None:
    """close_mcp() must cancel the in-flight MCP connect so shutdown is prompt.

    On shutdown, ``close_mcp()`` is called.  If an MCP connect task is still
    pending (e.g., the user hit Ctrl-C during the 10-second connect timeout),
    it must be cancelled — otherwise shutdown waits out the full timeout.
    """
    loop = _make_loop(tmp_path)

    connect_started = asyncio.Event()
    release_connect = asyncio.Event()
    cancelled = asyncio.Event()

    async def _hanging_connect(called_from_run: bool = False) -> None:
        connect_started.set()
        try:
            await release_connect.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    loop._connect_mcp = _hanging_connect  # type: ignore[assignment]

    run_task = asyncio.create_task(loop.run())
    try:
        await asyncio.wait_for(connect_started.wait(), timeout=2.0)
        assert loop._mcp_connect_task is not None

        # close_mcp() must resolve quickly (≤ ~2s): it cancels the connect
        # task with a 1-second wait_for budget.  If it instead awaited the
        # hanging connect, this would time out.
        await asyncio.wait_for(loop.close_mcp(), timeout=3.0)

        assert cancelled.is_set(), "close_mcp() did not cancel the hanging MCP connect"
        assert loop._mcp_connect_task is None, (
            "close_mcp() must clear _mcp_connect_task to allow a clean re-connect"
        )
    finally:
        release_connect.set()
        loop.stop()
        run_task.cancel()
        try:
            await run_task
        except BaseException:
            pass


# ---------------------------------------------------------------------------
# F37 — idle-tick auto-reload must not block run()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_stays_responsive_when_auto_reload_hangs(tmp_path: Path) -> None:
    """run() must keep draining the inbound queue while auto-reload is stuck.

    Pre-F37, the idle tick awaited ``self._maybe_auto_reload_mcp()`` inline.
    If the reload needed to reconnect to an offline MCP server, run() was
    frozen for up to 10 s (the connect timeout).  After ``/mcp reload`` while
    the config had changed, the stacked waits pushed the hang to ~20 s —
    during which every user input sat unconsumed in the inbound queue.

    This test monkey-patches ``_maybe_auto_reload_mcp`` to hang, primes the
    idle-tick counter so the next timeout schedules it, then publishes a
    ``/mcp`` (priority list) command and asserts the outbound response
    arrives promptly — proving the run() loop kept consuming messages.
    """
    loop = _make_loop(tmp_path)

    # Startup MCP connect is irrelevant to this test — make it a no-op so
    # run() starts cleanly and we're only exercising the idle-tick path.
    async def _noop_connect(called_from_run: bool = False) -> None:
        return

    loop._connect_mcp = _noop_connect  # type: ignore[assignment]

    reload_started = asyncio.Event()
    release_reload = asyncio.Event()

    async def _hanging_auto_reload() -> None:
        reload_started.set()
        await release_reload.wait()

    loop._maybe_auto_reload_mcp = _hanging_auto_reload  # type: ignore[assignment]

    # Prime the counter: with counter=4, the very next idle-tick timeout
    # (1 s) bumps it to 5 and schedules the auto-reload task.
    loop._mcp_check_counter = 4

    run_task = asyncio.create_task(loop.run())
    try:
        # Wait for run() to schedule the auto-reload as a background task.
        await asyncio.wait_for(reload_started.wait(), timeout=3.0)

        # Background-task bookkeeping: tracked on _auto_reload_task and in
        # the _background_tasks set, pending (still hanging on the event).
        assert loop._auto_reload_task is not None, (
            "run() must spawn auto-reload as a tracked task, not await inline"
        )
        assert not loop._auto_reload_task.done(), (
            "The hanging auto-reload should still be pending"
        )
        assert loop._auto_reload_task in loop._background_tasks

        # Now publish a priority command.  /stop is dispatched inline on
        # the run() loop via commands.dispatch_priority and has no coupling
        # to the MCP server shape — so if run() is blocked by the auto-
        # reload (pre-F37 behavior), no outbound ever arrives.  Post-F37,
        # run() keeps consuming and the outbound lands well within the
        # timeout.
        await loop.bus.publish_inbound(InboundMessage(
            channel="test", sender_id="t", chat_id="t1", content="/stop",
        ))

        out = await asyncio.wait_for(loop.bus.consume_outbound(), timeout=3.0)
        assert out.channel == "test" and out.chat_id == "t1"
        # No active tasks / subagents for this fresh loop, so /stop
        # reports zero work cancelled — the specific reply text matters
        # less than the fact that one arrived at all.
        assert "No active task" in out.content or "Stopped" in out.content
    finally:
        release_reload.set()
        if loop._auto_reload_task and not loop._auto_reload_task.done():
            try:
                await asyncio.wait_for(loop._auto_reload_task, timeout=1.0)
            except BaseException:
                pass
        loop.stop()
        run_task.cancel()
        try:
            await run_task
        except BaseException:
            pass


@pytest.mark.asyncio
async def test_close_mcp_cancels_hanging_auto_reload(tmp_path: Path) -> None:
    """close_mcp() must cancel a stuck auto-reload task within its budget.

    If the user shuts down while ``_maybe_auto_reload_mcp`` is blocked on a
    reconnect attempt, ``close_mcp()`` must cancel the background task
    rather than waiting it out — otherwise shutdown drags for ~10 s per
    stuck task.  F37 gives this a 1-second cancel budget plus a 5-second
    overall drain on the background-task set.
    """
    loop = _make_loop(tmp_path)

    async def _noop_connect(called_from_run: bool = False) -> None:
        return

    loop._connect_mcp = _noop_connect  # type: ignore[assignment]

    reload_started = asyncio.Event()
    release_reload = asyncio.Event()
    cancelled = asyncio.Event()

    async def _hanging_auto_reload() -> None:
        reload_started.set()
        try:
            await release_reload.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    loop._maybe_auto_reload_mcp = _hanging_auto_reload  # type: ignore[assignment]
    loop._mcp_check_counter = 4

    run_task = asyncio.create_task(loop.run())
    try:
        await asyncio.wait_for(reload_started.wait(), timeout=3.0)
        assert loop._auto_reload_task is not None
        assert not loop._auto_reload_task.done()

        # close_mcp() must resolve well under the 5-second background-task
        # drain budget.  If it instead awaited the hanging reload, this
        # timeout would fire.
        await asyncio.wait_for(loop.close_mcp(), timeout=3.0)

        assert cancelled.is_set(), (
            "close_mcp() did not cancel the hanging auto-reload task"
        )
        assert loop._auto_reload_task is None, (
            "close_mcp() must clear _auto_reload_task to allow clean restart"
        )
    finally:
        release_reload.set()
        loop.stop()
        run_task.cancel()
        try:
            await run_task
        except BaseException:
            pass


# ---------------------------------------------------------------------------
# F38 — Circuit breaker and auto-reconnect
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_circuit_breaker_trips_after_consecutive_failures() -> None:
    """MCPToolWrapper must trip after _TRIP_THRESHOLD consecutive failures.

    Once tripped, execute() returns an instant error without calling the
    session, and invokes the on_trip callback.
    """
    from wtbot.agent.tools.mcp import MCPToolWrapper

    # Fake session that always raises
    class _FailSession:
        async def call_tool(self, name, arguments=None):
            raise ConnectionError("pipe broken")

    # Fake tool_def
    tool_def = type("TD", (), {"name": "search", "description": "test", "inputSchema": None})()

    wrapper = MCPToolWrapper(_FailSession(), "test_server", tool_def, tool_timeout=2)

    tripped_servers: list[str] = []
    wrapper.on_trip = lambda name: tripped_servers.append(name)

    # First two failures — not tripped yet
    r1 = await wrapper.execute(query="hello")
    assert r1.startswith("Error:")
    assert not wrapper.tripped

    r2 = await wrapper.execute(query="hello")
    assert r2.startswith("Error:")
    assert not wrapper.tripped

    # Third failure — trips the breaker
    r3 = await wrapper.execute(query="hello")
    assert r3.startswith("Error:")
    assert wrapper.tripped
    assert tripped_servers == ["test_server"]

    # Fourth call — instant error, no session call
    r4 = await wrapper.execute(query="hello")
    assert "circuit breaker tripped" in r4
    assert "unreachable" in r4


@pytest.mark.asyncio
async def test_circuit_breaker_resets_on_explicit_reset() -> None:
    """MCPToolWrapper.reset() must clear the tripped state."""
    from wtbot.agent.tools.mcp import MCPToolWrapper

    class _FailSession:
        async def call_tool(self, name, arguments=None):
            raise ConnectionError("gone")

    tool_def = type("TD", (), {"name": "t", "description": "t", "inputSchema": None})()
    wrapper = MCPToolWrapper(_FailSession(), "srv", tool_def, tool_timeout=2)

    # Trip it
    for _ in range(3):
        await wrapper.execute()
    assert wrapper.tripped

    # Reset
    wrapper.reset()
    assert not wrapper.tripped
    assert wrapper._consecutive_failures == 0


@pytest.mark.asyncio
async def test_circuit_breaker_success_resets_failure_count() -> None:
    """A successful call must reset the consecutive failure counter."""
    from wtbot.agent.tools.mcp import MCPToolWrapper

    # Session that succeeds
    class _OkSession:
        async def call_tool(self, name, arguments=None):
            from mcp import types
            return type("R", (), {"content": [types.TextContent(type="text", text="ok")]})()

    # Session that fails
    class _FailSession:
        async def call_tool(self, name, arguments=None):
            raise ConnectionError("broken")

    tool_def = type("TD", (), {"name": "t", "description": "t", "inputSchema": None})()

    # Fail twice (below threshold)
    wrapper = MCPToolWrapper(_FailSession(), "srv", tool_def, tool_timeout=2)
    await wrapper.execute()
    await wrapper.execute()
    assert wrapper._consecutive_failures == 2

    # Now swap to a good session and succeed
    wrapper._session = _OkSession()
    result = await wrapper.execute()
    assert "ok" in result
    assert wrapper._consecutive_failures == 0
    assert not wrapper.tripped


@pytest.mark.asyncio
async def test_trip_callback_marks_loop_disconnected(tmp_path: Path) -> None:
    """_on_mcp_tool_trip must remove server from connected set and clear backoff."""
    loop = _make_loop(tmp_path)
    loop._mcp_connected_servers.add("offline-server")
    loop._mcp_retry_after = 9999999.0

    loop._on_mcp_tool_trip("offline-server")

    assert "offline-server" not in loop._mcp_connected_servers
    assert loop._mcp_connected is False
    assert loop._mcp_retry_after == 0.0


@pytest.mark.asyncio
async def test_idle_tick_schedules_reconnect_when_disconnected(tmp_path: Path) -> None:
    """run() idle tick must schedule _safe_reconnect_mcp when MCP is disconnected.

    This verifies the F38 fix: in the bus-based path, a disconnected MCP
    must auto-retry instead of staying broken forever.
    """
    loop = _make_loop(tmp_path)

    # Make connect a no-op so run() starts cleanly
    async def _noop_connect(called_from_run: bool = False) -> None:
        return

    loop._connect_mcp = _noop_connect  # type: ignore[assignment]

    reconnect_called = asyncio.Event()

    async def _mock_reconnect() -> None:
        reconnect_called.set()

    loop._safe_reconnect_mcp = _mock_reconnect  # type: ignore[assignment]

    # Simulate: MCP failed at startup (no servers connected)
    loop._mcp_connected_servers.clear()
    loop._mcp_retry_after = 0.0  # expired backoff
    # Prime counter so idle tick fires immediately
    loop._mcp_check_counter = 4

    run_task = asyncio.create_task(loop.run())
    try:
        # Wait for the reconnect to be scheduled by the idle tick
        await asyncio.wait_for(reconnect_called.wait(), timeout=3.0)
        assert loop._mcp_reconnect_task is not None
    finally:
        loop.stop()
        run_task.cancel()
        try:
            await run_task
        except BaseException:
            pass
