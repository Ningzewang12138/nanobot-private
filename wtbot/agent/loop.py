"""Agent loop: the core processing engine."""

from __future__ import annotations

import asyncio
import json
import os
import time
import weakref
from contextlib import AsyncExitStack, nullcontext
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Protocol

from loguru import logger

from wtbot.agent.context import ContextBuilder
from wtbot.agent.hook import AgentHook, AgentHookContext
from wtbot.agent.memory import MemoryConsolidator
from wtbot.agent.runner import AgentRunner, AgentRunResult, AgentRunSpec
from wtbot.agent.subagent import SubagentManager
from wtbot.agent.tools.cron import CronTool
from wtbot.agent.tools.message import MessageTool
from wtbot.agent.tools.registry import ToolRegistry
from wtbot.agent.tools.spawn import SpawnTool
from wtbot.bus.events import InboundMessage, OutboundMessage
from wtbot.bus.queue import MessageBus
from wtbot.command import CommandContext, CommandRouter, register_builtin_commands
from wtbot.providers.base import LLMProvider
from wtbot.session.manager import Session, SessionManager
from wtbot.utils.helpers import strip_think

if TYPE_CHECKING:
    from wtbot.config.schema import ExecToolConfig, WebSearchConfig
    from wtbot.cron.service import CronService


class AgentLoopFacade(Protocol):
    """Public interface for command handlers (F11: avoid exposing internals)."""

    model: str
    context_window_tokens: int
    sessions: SessionManager
    subagents: SubagentManager
    memory_consolidator: MemoryConsolidator
    bus: MessageBus

    @property
    def start_time(self) -> float: ...
    @property
    def last_usage(self) -> dict[str, int]: ...
    def cancel_session_tasks(self, session_key: str) -> list[asyncio.Task]: ...
    def schedule_background(self, coro) -> None: ...
    async def reload_mcp(self, mcp_servers: dict | None = None) -> dict: ...
    def get_mcp_status(self) -> list[dict]: ...
    async def check_mcp_config(self) -> bool: ...


def create_base_tools(
    workspace: Path,
    restrict_to_workspace: bool,
    exec_config: "ExecToolConfig",
    web_search_config: "WebSearchConfig",
    web_proxy: str | None,
) -> ToolRegistry:
    """Create the shared tool set used by both AgentLoop and SubagentManager (F12)."""
    from wtbot.agent.skills import BUILTIN_SKILLS_DIR
    from wtbot.agent.tools.filesystem import EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
    from wtbot.agent.tools.shell import ExecTool
    from wtbot.agent.tools.web import WebFetchTool, WebSearchTool

    tools = ToolRegistry()
    allowed_dir = workspace if restrict_to_workspace else None
    extra_read = [BUILTIN_SKILLS_DIR] if allowed_dir else None
    tools.register(ReadFileTool(workspace=workspace, allowed_dir=allowed_dir, extra_allowed_dirs=extra_read))
    for cls in (WriteFileTool, EditFileTool, ListDirTool):
        tools.register(cls(workspace=workspace, allowed_dir=allowed_dir))
    if exec_config.enable:
        tools.register(ExecTool(
            working_dir=str(workspace),
            timeout=exec_config.timeout,
            restrict_to_workspace=restrict_to_workspace,
            path_append=exec_config.path_append,
        ))
    tools.register(WebSearchTool(config=web_search_config, proxy=web_proxy))
    tools.register(WebFetchTool(proxy=web_proxy))
    return tools


class AgentLoop:
    """
    The agent loop is the core processing engine.

    It:
    1. Receives messages from the bus
    2. Builds context with history, memory, skills
    3. Calls the LLM
    4. Executes tool calls
    5. Sends responses back
    """

    _TOOL_RESULT_MAX_CHARS = 16_000

    def __init__(
        self,
        bus: MessageBus,
        provider: LLMProvider,
        workspace: Path,
        model: str | None = None,
        max_iterations: int = 40,
        max_auto_continuations: int = 0,
        auto_continuation_timeout: int = 600,
        context_window_tokens: int = 65_536,
        context_compact_threshold: float = 0.75,
        web_search_config: WebSearchConfig | None = None,
        web_proxy: str | None = None,
        exec_config: ExecToolConfig | None = None,
        cron_service: CronService | None = None,
        restrict_to_workspace: bool = False,
        session_manager: SessionManager | None = None,
        mcp_servers: dict | None = None,
        timezone: str | None = None,
    ):
        from wtbot.config.schema import ExecToolConfig, WebSearchConfig

        self.bus = bus
        self.provider = provider
        self.workspace = workspace
        self.model = model or provider.get_default_model()
        self.max_iterations = max_iterations
        self._max_auto_continuations = max_auto_continuations
        self._auto_continuation_timeout = auto_continuation_timeout
        self.context_window_tokens = context_window_tokens
        self._context_compact_threshold = context_compact_threshold
        self.web_search_config = web_search_config or WebSearchConfig()
        self.web_proxy = web_proxy
        self.exec_config = exec_config or ExecToolConfig()
        self.cron_service = cron_service
        self.restrict_to_workspace = restrict_to_workspace
        self._start_time = time.time()
        self._last_usage: dict[str, int] = {}

        self.context = ContextBuilder(workspace, timezone=timezone)
        self.sessions = session_manager or SessionManager(workspace)
        self.tools = ToolRegistry()
        self.runner = AgentRunner(provider)
        self.subagents = SubagentManager(
            provider=provider,
            workspace=workspace,
            bus=bus,
            model=self.model,
            web_search_config=self.web_search_config,
            web_proxy=web_proxy,
            exec_config=self.exec_config,
            restrict_to_workspace=restrict_to_workspace,
        )

        self._running = False
        self._mcp_servers = mcp_servers or {}
        # Per-server stacks: each server gets its own AsyncExitStack so one
        # server's failure/cleanup doesn't affect others.
        self._mcp_stacks: dict[str, AsyncExitStack] = {}
        self._mcp_connected_servers: set[str] = set()
        self._mcp_lock = asyncio.Lock()  # F7: replace boolean flag with proper lock
        self._mcp_retry_after: float = 0.0  # earliest monotonic time to retry MCP connection
        self._mcp_config_mtime: float = 0.0  # last-seen config mtime for auto-reload
        self._mcp_check_counter: int = 0  # throttle config checks in run() loop
        # F38: tracked background reconnect task so the idle tick doesn't stack
        # multiple reconnect attempts.
        self._mcp_reconnect_task: asyncio.Task | None = None
        self._active_tasks: dict[str, list[asyncio.Task]] = {}  # session_key -> tasks
        self._background_tasks: set[asyncio.Task] = set()  # F8: set for safe discard
        # F36: tracked separately so run() can fire MCP connect in background
        # and close_mcp() can cancel it on shutdown without waiting for the
        # 10-second connect timeout when MCP servers are unreachable.
        self._mcp_connect_task: asyncio.Task | None = None
        # F37: auto-reload (triggered by config.json mtime change) also runs
        # as a background task so the run() idle tick never blocks on
        # reload_mcp.  Tracked so we don't stack multiple auto-reloads.
        self._auto_reload_task: asyncio.Task | None = None
        self._session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()  # F5
        # WTBOT_MAX_CONCURRENT_REQUESTS: <=0 means unlimited; default 3.
        _max = int(os.environ.get("WTBOT_MAX_CONCURRENT_REQUESTS", "3"))
        self._concurrency_gate: asyncio.Semaphore | None = (
            asyncio.Semaphore(_max) if _max > 0 else None
        )
        self.memory_consolidator = MemoryConsolidator(
            workspace=workspace,
            provider=provider,
            model=self.model,
            sessions=self.sessions,
            context_window_tokens=context_window_tokens,
            build_messages=self.context.build_messages,
            get_tool_definitions=self.tools.get_definitions,
            max_completion_tokens=provider.generation.max_tokens,
        )
        self._register_default_tools()
        self.commands = CommandRouter()
        register_builtin_commands(self.commands)

    def _register_default_tools(self) -> None:
        """Register the default set of tools (F12: shared factory for base tools)."""
        base = create_base_tools(
            workspace=self.workspace,
            restrict_to_workspace=self.restrict_to_workspace,
            exec_config=self.exec_config,
            web_search_config=self.web_search_config,
            web_proxy=self.web_proxy,
        )
        for name in base.tool_names:
            tool = base.get(name)
            if tool:
                self.tools.register(tool)
        self.tools.register(MessageTool(send_callback=self.bus.publish_outbound))
        self.tools.register(SpawnTool(manager=self.subagents))
        if self.cron_service:
            self.tools.register(
                CronTool(self.cron_service, default_timezone=self.context.timezone or "UTC")
            )

    @property
    def _mcp_connected(self) -> bool:
        """True if at least one MCP server is connected."""
        return len(self._mcp_connected_servers) > 0

    def _cleanup_failed_mcp(self) -> None:
        """Remove partially-registered MCP tools and tear down all stacks."""
        for n in list(self.tools.tool_names):
            if n.startswith("mcp_"):
                self.tools.unregister(n)
        for stack in self._mcp_stacks.values():
            self._close_mcp_stack_bg(stack)
        self._mcp_stacks.clear()
        self._mcp_connected_servers.clear()

    async def _connect_mcp(self, *, called_from_run: bool = False) -> None:
        """Connect to configured MCP servers (one-time, lazy). Uses asyncio.Lock (F7).

        After a failed attempt, backs off for 30 s so that individual API
        requests are not blocked for the full connection timeout on every call.
        The ``called_from_run`` flag is True only for the initial boot attempt
        inside ``run()``; those always run without backoff.
        """
        # Skip if all configured servers are already connected.
        if self._mcp_connected_servers >= set(self._mcp_servers.keys()):
            return
        if not self._mcp_servers:
            return
        # Backoff: skip if we failed recently (unless this is the boot call).
        if not called_from_run and time.monotonic() < self._mcp_retry_after:
            return
        async with self._mcp_lock:
            if self._mcp_connected_servers >= set(self._mcp_servers.keys()):
                return
            # Re-check backoff inside the lock (another task may have failed
            # while we were waiting for the lock).
            if not called_from_run and time.monotonic() < self._mcp_retry_after:
                return
            from wtbot.agent.tools.mcp import connect_mcp_servers
            try:
                result = await connect_mcp_servers(
                    self._mcp_servers, self.tools,
                    on_tool_trip=self._on_mcp_tool_trip,
                )
                self._mcp_stacks.update(result.stacks)
                self._mcp_connected_servers.update(result.connected_servers)
                if result.connected_servers:
                    self._mcp_retry_after = 0.0
                else:
                    # All servers failed
                    self._mcp_retry_after = time.monotonic() + 30.0
            except BaseException as e:
                logger.error("Failed to connect MCP servers (will retry in 30 s): {}", e)
                self._cleanup_failed_mcp()
                self._mcp_retry_after = time.monotonic() + 30.0

    def _on_mcp_tool_trip(self, server_name: str) -> None:
        """Called when an MCP tool's circuit breaker trips (F38).

        Marks the specific server as disconnected and clears the backoff timer
        so the next idle-tick retry fires immediately instead of waiting 30 s.
        """
        logger.warning(
            "MCP server '{}' circuit breaker tripped — scheduling reconnection",
            server_name,
        )
        self._mcp_connected_servers.discard(server_name)
        self._mcp_retry_after = 0.0  # allow immediate retry on next idle tick

    def _set_tool_context(self, channel: str, chat_id: str, message_id: str | None = None) -> None:
        """Update context for all tools that need routing info (F30: typed dispatch)."""
        if (mt := self.tools.get("message")) and isinstance(mt, MessageTool):
            mt.set_context(channel, chat_id, message_id)
        if (st := self.tools.get("spawn")) and isinstance(st, SpawnTool):
            st.set_context(channel, chat_id)
        if (ct := self.tools.get("cron")) and isinstance(ct, CronTool):
            ct.set_context(channel, chat_id)

    @staticmethod
    def _strip_think(text: str | None) -> str | None:
        """Remove <think>...</think> blocks that some models embed in content."""
        if not text:
            return None
        return strip_think(text) or None

    @staticmethod
    def _tool_hint(tool_calls: list) -> str:
        """Format tool calls as concise hint, e.g. 'web_search("query")'."""
        def _fmt(tc):
            args = (tc.arguments[0] if isinstance(tc.arguments, list) else tc.arguments) or {}
            val = next(iter(args.values()), None) if isinstance(args, dict) else None
            if not isinstance(val, str):
                return tc.name
            return f'{tc.name}("{val[:40]}…")' if len(val) > 40 else f'{tc.name}("{val}")'
        return ", ".join(_fmt(tc) for tc in tool_calls)

    def _compact_for_continuation(self, messages: list[dict]) -> list[dict]:
        """Compact messages between auto-continuation rounds.

        Keeps the system prompt and the most recent tool-call rounds intact,
        replacing older tool results with compact placeholders to free token
        budget for the next continuation round.
        """
        from wtbot.agent.compaction import (
            compact_tool_results,
            drop_old_rounds,
            find_round_starts,
        )
        from wtbot.utils.helpers import estimate_prompt_tokens

        budget = self.context_window_tokens
        if budget <= 0:
            return list(messages)

        estimated = estimate_prompt_tokens(messages)
        target = int(budget * self._context_compact_threshold)

        if estimated <= target:
            return list(messages)

        # Phase 1: compact old tool results (keep last 5 rounds)
        keep_recent = 5
        round_starts = find_round_starts(messages)
        compact_before = round_starts[-keep_recent] if len(round_starts) > keep_recent else 0

        result, _ = compact_tool_results(messages, compact_before)

        # Phase 2: if still over budget, drop complete rounds from oldest.
        estimated_after_p1 = estimate_prompt_tokens(result)
        if estimated_after_p1 > target:
            result, _ = drop_old_rounds(
                result, target, min_keep=3,
                summary_template=(
                    "[Context compacted: {dropped} earlier messages were "
                    "removed to stay within the context window. "
                    "The conversation continues below.]"
                ),
            )

        final_est = estimate_prompt_tokens(result) if estimated_after_p1 > target else estimated_after_p1
        logger.info(
            "Continuation compaction: {} -> {} messages (est. {} -> {} tokens)",
            len(messages), len(result),
            estimated, final_est,
        )
        return result

    async def _run_agent_loop(
        self,
        initial_messages: list[dict],
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        *,
        channel: str = "cli",
        chat_id: str = "direct",
        message_id: str | None = None,
    ) -> tuple[str | None, list[str], list[dict], list[dict]]:
        """Run the agent iteration loop.

        *on_stream*: called with each content delta during streaming.
        *on_stream_end(resuming)*: called when a streaming session finishes.
        ``resuming=True`` means tool calls follow (spinner should restart);
        ``resuming=False`` means this is the final response.
        """
        agent = self

        class _LoopHook(AgentHook):
            def __init__(self) -> None:
                self._stream_buf = ""

            def wants_streaming(self) -> bool:
                return on_stream is not None

            async def on_stream(self, context: AgentHookContext, delta: str) -> None:
                prev_clean = strip_think(self._stream_buf)
                self._stream_buf += delta
                new_clean = strip_think(self._stream_buf)
                incremental = new_clean[len(prev_clean):]
                if incremental and on_stream:
                    await on_stream(incremental)

            async def on_stream_end(self, context: AgentHookContext, *, resuming: bool) -> None:
                if on_stream_end:
                    await on_stream_end(resuming=resuming)
                self._stream_buf = ""

            async def before_execute_tools(self, context: AgentHookContext) -> None:
                if on_progress:
                    if not on_stream:
                        thought = agent._strip_think(context.response.content if context.response else None)
                        if thought:
                            await on_progress(thought)
                    tool_hint = agent._strip_think(agent._tool_hint(context.tool_calls))
                    await on_progress(tool_hint, tool_hint=True)
                for tc in context.tool_calls:
                    args_str = json.dumps(tc.arguments, ensure_ascii=False)
                    logger.info("Tool call: {}({})", tc.name, args_str[:200])
                agent._set_tool_context(channel, chat_id, message_id)

            def finalize_content(self, context: AgentHookContext, content: str | None) -> str | None:
                return agent._strip_think(content)

        # Smart auto-continuation loop.  When max_iterations is reached we
        # compact the context and re-run.  max_auto_continuations=0 means
        # unlimited (bounded only by auto_continuation_timeout).
        all_tools_used: list[str] = []
        turn_new_messages: list[dict[str, Any]] = []  # new messages produced this turn
        accumulated_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0}
        current_messages = initial_messages
        result: AgentRunResult | None = None
        # Use monotonic clock so NTP adjustments can't skew the timeout budget.
        continuation_start = time.monotonic()

        # Upper bound for the loop: 0 means unlimited (use timeout only).
        max_rounds = (1 + self._max_auto_continuations) if self._max_auto_continuations > 0 else 999
        for continuation in range(max_rounds):
            result = await self.runner.run(AgentRunSpec(
                initial_messages=current_messages,
                tools=self.tools,
                model=self.model,
                max_iterations=self.max_iterations,
                hook=_LoopHook(),
                error_message="Sorry, I encountered an error calling the AI model.",
                concurrent_tools=True,
                context_window_tokens=self.context_window_tokens,
                context_compact_threshold=self._context_compact_threshold,
            ))
            # Track new messages from this round.  Use new_message_start
            # instead of pre-measured length because in-runner compaction
            # (context overflow recovery) can shrink the list.
            turn_new_messages.extend(result.messages[result.new_message_start:])
            all_tools_used.extend(result.tools_used)
            # Accumulate usage across continuation rounds
            for k in ("prompt_tokens", "completion_tokens"):
                accumulated_usage[k] += result.usage.get(k, 0)
            self._last_usage = accumulated_usage

            if result.stop_reason != "max_iterations":
                break

            logger.warning("Max iterations ({}) reached", self.max_iterations)

            # Check timeout safety valve
            elapsed = time.monotonic() - continuation_start
            if self._auto_continuation_timeout > 0 and elapsed >= self._auto_continuation_timeout:
                logger.warning(
                    "Auto-continuation timeout ({:.0f}s) reached after {} rounds",
                    elapsed, continuation + 1,
                )
                break

            # Check hard limit (if configured)
            if self._max_auto_continuations > 0 and continuation >= self._max_auto_continuations:
                logger.warning(
                    "Auto-continuation limit ({}) exhausted",
                    self._max_auto_continuations,
                )
                break

            # Compact context before continuing to free up token budget
            current_messages = self._compact_for_continuation(result.messages)
            tools_summary = ", ".join(set(result.tools_used[-10:])) if result.tools_used else "none"
            cont_msg: dict[str, Any] = {
                "role": "user",
                "content": (
                    f"[System: The previous execution reached its iteration limit "
                    f"({self.max_iterations} tool calls). Tools used recently: {tools_summary}. "
                    f"Elapsed: {elapsed:.0f}s. "
                    "Please continue the task from where you left off. "
                    "Do not repeat completed steps.]"
                ),
            }
            current_messages.append(cont_msg)
            turn_new_messages.append(cont_msg)

            logger.info(
                "Auto-continuing after max_iterations (round {}, {:.0f}s elapsed)",
                continuation + 1, elapsed,
            )

        if result is None:
            return "I could not process the request.", [], initial_messages, []
        if result.stop_reason == "error":
            logger.error("LLM returned error: {}", (result.final_content or "")[:200])
        return result.final_content, all_tools_used, result.messages, turn_new_messages

    async def run(self) -> None:
        """Run the agent loop, dispatching messages as tasks to stay responsive to /stop."""
        self._running = True
        # Snapshot initial config mtime so auto-reload doesn't fire immediately.
        try:
            from wtbot.config.loader import get_config_path
            self._mcp_config_mtime = get_config_path().stat().st_mtime
        except OSError:
            pass
        # F36: connect MCP in the background so the inbound message loop
        # starts immediately.  Previously run() awaited _connect_mcp() here,
        # which blocked message consumption for up to 10 seconds (the MCP
        # connect timeout) when servers were offline — causing the user's
        # first input to hang with no response.
        if self._mcp_servers and (
            self._mcp_connect_task is None or self._mcp_connect_task.done()
        ):
            self._mcp_connect_task = asyncio.create_task(
                self._connect_mcp(called_from_run=True)
            )
        # Pre-warm the provider's HTTP connection in the background so the
        # first user message doesn't pay TLS handshake + DNS resolution
        # latency (commonly 200-500ms on cold starts).  Runs concurrently
        # with MCP connect.
        self.schedule_background(self.provider.prewarm())
        logger.info("Agent loop started")

        while self._running:
            try:
                msg = await asyncio.wait_for(self.bus.consume_inbound(), timeout=1.0)
            except asyncio.TimeoutError:
                # Idle tick — check config for MCP changes every ~5 s.
                self._mcp_check_counter += 1
                if self._mcp_check_counter >= 5:
                    self._mcp_check_counter = 0
                    # F37: schedule auto-reload as a background task so run()
                    # stays responsive.  Previously this was awaited inline —
                    # if the reload needed to reconnect to an offline MCP
                    # server, run() blocked for up to 10 s (the connect
                    # timeout).  In the worst case — config changed while
                    # /mcp reload's _bg_reload was still holding the MCP
                    # lock — the inline call stacked two 10 s waits, freezing
                    # the message loop for ~20 s and making every user input
                    # after /mcp reload appear to "hang in thinking".
                    if (
                        self._auto_reload_task is None
                        or self._auto_reload_task.done()
                    ):
                        self._auto_reload_task = asyncio.create_task(
                            self._safe_maybe_auto_reload_mcp()
                        )
                        self._background_tasks.add(self._auto_reload_task)
                        self._auto_reload_task.add_done_callback(
                            self._background_tasks.discard
                        )
                    # F38: if any MCP server is disconnected (startup failure
                    # or circuit breaker trip) and backoff expired, schedule a
                    # background reconnect.  Without this, the bus-based path
                    # (Telegram/Discord) stays disconnected forever after a
                    # single startup failure.
                    if (
                        self._mcp_servers
                        and self._mcp_connected_servers < set(self._mcp_servers.keys())
                        and time.monotonic() >= self._mcp_retry_after
                        and (
                            self._mcp_reconnect_task is None
                            or self._mcp_reconnect_task.done()
                        )
                    ):
                        self._mcp_reconnect_task = asyncio.create_task(
                            self._safe_reconnect_mcp()
                        )
                        self._background_tasks.add(self._mcp_reconnect_task)
                        self._mcp_reconnect_task.add_done_callback(
                            self._background_tasks.discard
                        )
                continue
            except asyncio.CancelledError:
                # Preserve real task cancellation so shutdown can complete cleanly.
                # Only ignore non-task CancelledError signals that may leak from integrations.
                if not self._running or asyncio.current_task().cancelling():
                    raise
                continue
            except Exception as e:
                logger.warning("Error consuming inbound message: {}, continuing...", e)
                continue

            try:
                raw = msg.content.strip()
                if self.commands.is_priority(raw):
                    try:
                        ctx = CommandContext(msg=msg, session=None, key=msg.session_key, raw=raw, loop=self)
                        result = await self.commands.dispatch_priority(ctx)
                        if result:
                            await self.bus.publish_outbound(result)
                    except BaseException as exc:
                        logger.error("Priority command failed: {}", exc)
                        try:
                            await self.bus.publish_outbound(OutboundMessage(
                                channel=msg.channel, chat_id=msg.chat_id,
                                content=f"Command error: {exc}",
                            ))
                        except BaseException:
                            pass
                        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                            raise
                    continue
                task = asyncio.create_task(self._dispatch(msg))
                self._active_tasks.setdefault(msg.session_key, []).append(task)
                task.add_done_callback(lambda t, k=msg.session_key: self._remove_active_task(k, t))
            except BaseException as exc:
                # Safety net: never let any exception crash the run() loop.
                # Without this, a stray CancelledError from MCP/anyio would
                # kill the loop and hang ALL subsequent commands.
                logger.error("Unhandled error in message dispatch: {}", exc, exc_info=True)
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise

    async def _dispatch(self, msg: InboundMessage) -> None:
        """Process a message: per-session serial, cross-session concurrent."""
        lock = self._session_locks.setdefault(msg.session_key, asyncio.Lock())
        gate = self._concurrency_gate or nullcontext()
        async with lock, gate:
            try:
                on_stream = on_stream_end = None
                if msg.metadata.get("_wants_stream"):
                    # Split one answer into distinct stream segments.
                    stream_base_id = f"{msg.session_key}:{time.time_ns()}"
                    stream_segment = 0

                    def _current_stream_id() -> str:
                        return f"{stream_base_id}:{stream_segment}"

                    async def on_stream(delta: str) -> None:
                        await self.bus.publish_outbound(OutboundMessage(
                            channel=msg.channel, chat_id=msg.chat_id,
                            content=delta,
                            metadata={
                                "_stream_delta": True,
                                "_stream_id": _current_stream_id(),
                            },
                        ))

                    async def on_stream_end(*, resuming: bool = False) -> None:
                        nonlocal stream_segment
                        await self.bus.publish_outbound(OutboundMessage(
                            channel=msg.channel, chat_id=msg.chat_id,
                            content="",
                            metadata={
                                "_stream_end": True,
                                "_resuming": resuming,
                                "_stream_id": _current_stream_id(),
                            },
                        ))
                        stream_segment += 1

                t0 = time.monotonic()
                response = await self._process_message(
                    msg, on_stream=on_stream, on_stream_end=on_stream_end,
                )
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                if response is not None:
                    response.metadata["_elapsed_ms"] = elapsed_ms
                    await self.bus.publish_outbound(response)
                elif msg.channel == "cli":
                    meta = dict(msg.metadata or {})
                    meta["_elapsed_ms"] = elapsed_ms
                    await self.bus.publish_outbound(OutboundMessage(
                        channel=msg.channel, chat_id=msg.chat_id,
                        content="", metadata=meta,
                    ))
            except asyncio.CancelledError:
                logger.info("Task cancelled for session {}", msg.session_key)
                raise
            except BaseException as exc:
                # Catch BaseException (not just Exception) because MCP SDK's
                # anyio cancel-scope cleanup can raise BaseExceptionGroup.
                logger.exception("Error processing message for session {}", msg.session_key)
                try:
                    await self.bus.publish_outbound(OutboundMessage(
                        channel=msg.channel, chat_id=msg.chat_id,
                        content="Sorry, I encountered an error.",
                    ))
                except Exception:
                    pass
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise

    def _close_mcp_stack_bg(self, stack: AsyncExitStack | None) -> None:
        """Fire-and-forget close of an MCP exit stack.

        Never awaits, never cancels — the cleanup task runs in the background
        until it finishes on its own.  This avoids *all* event-loop corruption
        from anyio cancel-scope teardown on Windows.

        A 10 s timeout prevents zombie tasks when subprocess termination
        hangs (common on Windows with flaky MCP servers).
        """
        if stack is None:
            return

        async def _do_close() -> None:
            try:
                await asyncio.wait_for(stack.aclose(), timeout=10.0)
            except BaseException:
                pass

        task = asyncio.create_task(_do_close())
        # Track in _background_tasks so close_mcp() awaits/cancels it on
        # shutdown — previously untracked, which could leak subprocesses.
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def close_mcp(self) -> None:
        """Drain pending background archives, then close MCP connections."""
        # F36: cancel in-flight MCP connect so shutdown isn't delayed by
        # the 10-second connect timeout when MCP servers are unreachable.
        if self._mcp_connect_task and not self._mcp_connect_task.done():
            self._mcp_connect_task.cancel()
            try:
                await asyncio.wait_for(self._mcp_connect_task, timeout=1.0)
            except BaseException:
                pass
        self._mcp_connect_task = None
        # F37: cancel in-flight auto-reload if still pending.  It might be
        # blocked on _mcp_lock (e.g., /mcp reload's _bg_reload is still
        # holding it and timing out) — cancelling releases us from that.
        if self._auto_reload_task and not self._auto_reload_task.done():
            self._auto_reload_task.cancel()
            try:
                await asyncio.wait_for(self._auto_reload_task, timeout=1.0)
            except BaseException:
                pass
        self._auto_reload_task = None
        # F38: cancel in-flight reconnect task.
        if self._mcp_reconnect_task and not self._mcp_reconnect_task.done():
            self._mcp_reconnect_task.cancel()
            try:
                await asyncio.wait_for(self._mcp_reconnect_task, timeout=1.0)
            except BaseException:
                pass
        self._mcp_reconnect_task = None
        if self._background_tasks:
            # F37: cap the drain at 5 s so a stuck reload (e.g., anyio
            # cancel-scope teardown on Windows) never delays shutdown
            # indefinitely.  Any stragglers are cancelled outright.
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self._background_tasks, return_exceptions=True),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:
                for t in list(self._background_tasks):
                    if not t.done():
                        t.cancel()
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*self._background_tasks, return_exceptions=True),
                        timeout=2.0,
                    )
                except BaseException:
                    pass
            except BaseException:
                pass
            self._background_tasks.clear()
        for stack in self._mcp_stacks.values():
            try:
                await asyncio.wait_for(stack.aclose(), timeout=8.0)
            except BaseException:
                pass
        self._mcp_stacks.clear()

    async def reload_mcp(self, mcp_servers: dict | None = None) -> dict:
        """Disconnect current MCP servers and reconnect with updated config.

        Old stacks are closed fire-and-forget so they never block.
        Each server connects with its own 10 s timeout.  Resets the backoff
        timer so subsequent requests don't skip connection attempts.
        """
        async with self._mcp_lock:
            old_tools = [n for n in self.tools.tool_names if n.startswith("mcp_")]
            for name in old_tools:
                self.tools.unregister(name)

            # Fire-and-forget: close old stacks in background, never block.
            for stack in self._mcp_stacks.values():
                self._close_mcp_stack_bg(stack)
            self._mcp_stacks.clear()
            self._mcp_connected_servers.clear()
            self._mcp_retry_after = 0.0  # reset backoff — explicit reload

            if mcp_servers is not None:
                self._mcp_servers = mcp_servers

            if not self._mcp_servers:
                return {
                    "status": "ok", "servers": [],
                    "tools_registered": 0, "tools_removed": len(old_tools),
                }

            from wtbot.agent.tools.mcp import connect_mcp_servers

            try:
                result = await connect_mcp_servers(
                    self._mcp_servers, self.tools,
                    on_tool_trip=self._on_mcp_tool_trip,
                )
                self._mcp_stacks.update(result.stacks)
                self._mcp_connected_servers.update(result.connected_servers)
                if not result.connected_servers:
                    self._mcp_retry_after = time.monotonic() + 30.0
                else:
                    self._mcp_retry_after = 0.0
            except BaseException as e:
                logger.error("Failed to reconnect MCP servers: {}", e)
                self._cleanup_failed_mcp()
                self._mcp_retry_after = time.monotonic() + 30.0
                return {"status": "error", "error": str(e), "tools_removed": len(old_tools)}

            # Sync config mtime so auto-reload won't re-trigger for
            # the same config that was just loaded by /mcp reload.
            try:
                from wtbot.config.loader import get_config_path
                self._mcp_config_mtime = get_config_path().stat().st_mtime
            except OSError:
                pass

            new_tools = [n for n in self.tools.tool_names if n.startswith("mcp_")]
            return {
                "status": "ok",
                "servers": list(self._mcp_servers.keys()),
                "tools_registered": len(new_tools),
                "tools_removed": len(old_tools),
            }

    def get_mcp_status(self) -> list[dict]:
        """Return current MCP server connection status."""
        servers = []
        for name, cfg in self._mcp_servers.items():
            tools = [n for n in self.tools.tool_names if n.startswith(f"mcp_{name}_")]
            if cfg.type:
                transport = cfg.type
            elif cfg.command:
                transport = "stdio"
            elif cfg.url:
                transport = "sse" if cfg.url.rstrip("/").endswith("/sse") else "streamableHttp"
            else:
                transport = "unknown"
            servers.append({
                "name": name,
                "transport": transport,
                "endpoint": cfg.command or cfg.url or "",
                "connected": name in self._mcp_connected_servers,
                "tools_count": len(tools),
                "tools": tools,
            })
        return servers

    async def _maybe_auto_reload_mcp(self) -> None:
        """Check if config.json changed and auto-reload MCP servers if needed.

        Called from the run() idle loop every ~5 s.  Compares the mcp_servers
        section of the current config with what's loaded — if different, triggers
        a background reload so tools stay in sync without manual /mcp reload.
        """
        from wtbot.config.loader import get_config_path, load_config

        config_path = get_config_path()
        try:
            mtime = config_path.stat().st_mtime
        except OSError:
            return
        if mtime == self._mcp_config_mtime:
            return  # file unchanged
        self._mcp_config_mtime = mtime

        try:
            config = load_config(config_path)
        except Exception:
            return

        new_servers = config.tools.mcp_servers
        # Quick comparison: same keys and same command/url per server?
        old_keys = set(self._mcp_servers.keys()) if self._mcp_servers else set()
        new_keys = set(new_servers.keys()) if new_servers else set()
        if old_keys == new_keys:
            changed = False
            for k in old_keys:
                old_cfg = self._mcp_servers[k]
                new_cfg = new_servers[k]
                if (old_cfg.command != new_cfg.command or old_cfg.url != new_cfg.url
                        or old_cfg.args != new_cfg.args or old_cfg.type != new_cfg.type
                        or old_cfg.enabled_tools != new_cfg.enabled_tools
                        or old_cfg.env != new_cfg.env
                        or old_cfg.headers != new_cfg.headers
                        or old_cfg.tool_timeout != new_cfg.tool_timeout):
                    changed = True
                    break
            if not changed:
                return

        logger.info(
            "Config change detected — auto-reloading MCP servers (old: {}, new: {})",
            sorted(old_keys), sorted(new_keys),
        )
        result = await self.reload_mcp(new_servers)
        if result["status"] == "ok":
            logger.info(
                "MCP auto-reload complete: {} tools registered from {}",
                result["tools_registered"],
                ", ".join(result.get("servers", [])) or "(none)",
            )
        else:
            logger.error("MCP auto-reload failed: {}", result.get("error", "unknown"))

    async def _safe_maybe_auto_reload_mcp(self) -> None:
        """F37: background-safe wrapper around ``_maybe_auto_reload_mcp``.

        Never raises — any exception is logged and swallowed so a stuck MCP
        reload can't crash the run() loop or leave a noisy unretrieved-
        exception task.  Scheduled by the run() idle tick so the inbound
        message queue stays drained even while a reload is in flight.
        """
        try:
            await self._maybe_auto_reload_mcp()
        except BaseException as exc:
            logger.debug("MCP auto-reload check failed", exc_info=True)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise

    async def _safe_reconnect_mcp(self) -> None:
        """F38: background-safe MCP reconnection after circuit breaker trip or startup failure.

        Performs a full reload (disconnect + reconnect) so that stale sessions
        and tripped circuit breakers are replaced with fresh ones.  Never
        raises — any exception is swallowed so the run() loop stays alive.
        """
        try:
            logger.info("MCP reconnect: attempting reconnection...")
            result = await self.reload_mcp()
            if result["status"] == "ok":
                logger.info(
                    "MCP reconnect successful: {} tools registered from {}",
                    result["tools_registered"],
                    ", ".join(result.get("servers", [])) or "(none)",
                )
            else:
                logger.warning("MCP reconnect failed: {}", result.get("error", "unknown"))
        except BaseException as exc:
            logger.debug("MCP reconnect attempt failed", exc_info=True)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise

    async def check_mcp_config(self) -> bool:
        """Public API: check config file and reload MCP if changed.

        Called from API endpoints (e.g. GET /mcp/servers) so the response
        always reflects the latest config on disk, without waiting for the
        background polling cycle.  Returns True if a reload was triggered.
        """
        from wtbot.config.loader import get_config_path

        try:
            mtime = get_config_path().stat().st_mtime
        except OSError:
            return False
        if mtime == self._mcp_config_mtime:
            return False
        try:
            await self._maybe_auto_reload_mcp()
        except BaseException as exc:
            logger.debug("MCP config check failed", exc_info=True)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            return False
        return True

    def schedule_background(self, coro) -> None:
        """Schedule a coroutine as a tracked background task (drained on shutdown)."""
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)  # F8: set.add, safe discard in callback
        task.add_done_callback(self._background_tasks.discard)

    def _remove_active_task(self, key: str, task: asyncio.Task) -> None:
        tasks = self._active_tasks.get(key)
        if tasks:
            try:
                tasks.remove(task)
            except ValueError:
                pass  # Already removed by cancel_session_tasks

    # -- AgentLoopFacade properties (F11) --

    @property
    def start_time(self) -> float:
        return self._start_time

    @property
    def last_usage(self) -> dict[str, int]:
        return self._last_usage

    def cancel_session_tasks(self, session_key: str) -> list[asyncio.Task]:
        """Pop and return active tasks for a session (for /stop command)."""
        return self._active_tasks.pop(session_key, [])

    def stop(self) -> None:
        """Stop the agent loop."""
        self._running = False
        logger.info("Agent loop stopping")

    async def _process_message(
        self,
        msg: InboundMessage,
        session_key: str | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
    ) -> OutboundMessage | None:
        """Process a single inbound message and return the response."""
        # System messages: parse origin from chat_id ("channel:chat_id")
        if msg.channel == "system":
            channel, chat_id = (msg.chat_id.split(":", 1) if ":" in msg.chat_id
                                else ("cli", msg.chat_id))
            logger.info("Processing system message from {}", msg.sender_id)
            key = f"{channel}:{chat_id}"
            session = self.sessions.get_or_create(key)
            await self.memory_consolidator.maybe_consolidate_by_tokens(session)
            self._set_tool_context(channel, chat_id, msg.metadata.get("message_id"))
            history = session.get_history(max_messages=0)
            current_role = "assistant" if msg.sender_id == "subagent" else "user"
            messages = self.context.build_messages(
                history=history,
                current_message=msg.content, channel=channel, chat_id=chat_id,
                current_role=current_role,
            )
            final_content, _, all_msgs, turn_new = await self._run_agent_loop(
                messages, channel=channel, chat_id=chat_id,
                message_id=msg.metadata.get("message_id"),
            )
            save_msgs = [messages[-1]] + turn_new
            self._save_turn(session, save_msgs)
            await self.sessions.async_save(session)
            # F18: consolidate only as background task (not also synchronously)
            return OutboundMessage(channel=channel, chat_id=chat_id,
                                  content=final_content or "Background task completed.")

        preview = msg.content[:80] + "..." if len(msg.content) > 80 else msg.content
        logger.info("Processing message from {}:{}: {}", msg.channel, msg.sender_id, preview)

        key = session_key or msg.session_key
        session = self.sessions.get_or_create(key)

        # Slash commands
        raw = msg.content.strip()
        ctx = CommandContext(msg=msg, session=session, key=key, raw=raw, loop=self)
        if result := await self.commands.dispatch(ctx):
            return result

        await self.memory_consolidator.maybe_consolidate_by_tokens(session)

        self._set_tool_context(msg.channel, msg.chat_id, msg.metadata.get("message_id"))
        if message_tool := self.tools.get("message"):
            if isinstance(message_tool, MessageTool):
                message_tool.start_turn()

        history = session.get_history(max_messages=0)
        initial_messages = self.context.build_messages(
            history=history,
            current_message=msg.content,
            media=msg.media if msg.media else None,
            channel=msg.channel, chat_id=msg.chat_id,
        )

        async def _bus_progress(content: str, *, tool_hint: bool = False) -> None:
            meta = dict(msg.metadata or {})
            meta["_progress"] = True
            meta["_tool_hint"] = tool_hint
            await self.bus.publish_outbound(OutboundMessage(
                channel=msg.channel, chat_id=msg.chat_id, content=content, metadata=meta,
            ))

        final_content, _, all_msgs, turn_new = await self._run_agent_loop(
            initial_messages,
            on_progress=on_progress or _bus_progress,
            on_stream=on_stream,
            on_stream_end=on_stream_end,
            channel=msg.channel, chat_id=msg.chat_id,
            message_id=msg.metadata.get("message_id"),
        )

        if final_content is None:
            final_content = "I've completed processing but have no response to give."

        # Save user message + new messages from the turn.  Using turn_new
        # instead of positional skip avoids data loss when auto-continuation
        # compaction shortens the message list.
        save_msgs = [initial_messages[-1]] + turn_new
        self._save_turn(session, save_msgs)
        await self.sessions.async_save(session)
        # F18: single consolidation path (background only, avoids redundant sync+async)

        if (mt := self.tools.get("message")) and isinstance(mt, MessageTool) and mt._sent_in_turn:
            return None

        preview = final_content[:120] + "..." if len(final_content) > 120 else final_content
        logger.info("Response to {}:{}: {}", msg.channel, msg.sender_id, preview)

        meta = dict(msg.metadata or {})
        if on_stream is not None:
            meta["_streamed"] = True
        meta["usage"] = self._last_usage
        return OutboundMessage(
            channel=msg.channel, chat_id=msg.chat_id, content=final_content,
            metadata=meta,
        )

    @staticmethod
    def _image_placeholder(block: dict[str, Any]) -> dict[str, str]:
        """Convert an inline image block into a compact text placeholder."""
        path = (block.get("_meta") or {}).get("path", "")
        return {"type": "text", "text": f"[image: {path}]" if path else "[image]"}

    def _sanitize_persisted_blocks(
        self,
        content: list[dict[str, Any]],
        *,
        truncate_text: bool = False,
        drop_runtime: bool = False,
    ) -> list[dict[str, Any]]:
        """Strip volatile multimodal payloads before writing session history."""
        filtered: list[dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict):
                filtered.append(block)
                continue

            if (
                drop_runtime
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
                and block["text"].startswith(ContextBuilder._RUNTIME_CONTEXT_TAG)
            ):
                continue

            if (
                block.get("type") == "image_url"
                and block.get("image_url", {}).get("url", "").startswith("data:image/")
            ):
                filtered.append(self._image_placeholder(block))
                continue

            if block.get("type") == "text" and isinstance(block.get("text"), str):
                text = block["text"]
                if truncate_text and len(text) > self._TOOL_RESULT_MAX_CHARS:
                    text = text[:self._TOOL_RESULT_MAX_CHARS] + "\n... (truncated)"
                filtered.append({**block, "text": text})
                continue

            filtered.append(block)

        return filtered

    def _save_turn(self, session: Session, messages: list[dict]) -> None:
        """Save new-turn messages into session, truncating large tool results."""
        for m in messages:
            entry = dict(m)
            role, content = entry.get("role"), entry.get("content")
            if role == "assistant" and not content and not entry.get("tool_calls"):
                continue  # skip empty assistant messages — they poison session context
            if role == "tool":
                if isinstance(content, str) and len(content) > self._TOOL_RESULT_MAX_CHARS:
                    entry["content"] = content[:self._TOOL_RESULT_MAX_CHARS] + "\n... (truncated)"
                elif isinstance(content, list):
                    filtered = self._sanitize_persisted_blocks(content, truncate_text=True)
                    if not filtered:
                        continue
                    entry["content"] = filtered
            elif role == "user":
                if isinstance(content, str) and content.startswith(ContextBuilder._RUNTIME_CONTEXT_TAG):
                    # Strip the runtime-context prefix, keep only the user text.
                    parts = content.split("\n\n", 1)
                    if len(parts) > 1 and parts[1].strip():
                        entry["content"] = parts[1]
                    else:
                        continue
                if isinstance(content, list):
                    filtered = self._sanitize_persisted_blocks(content, drop_runtime=True)
                    if not filtered:
                        continue
                    entry["content"] = filtered
            entry.setdefault("timestamp", datetime.now().isoformat())
            session.messages.append(entry)
        session.updated_at = datetime.now()

    async def process_direct(
        self,
        content: str,
        session_key: str = "cli:direct",
        channel: str = "cli",
        chat_id: str = "direct",
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        *,
        blocking_mcp: bool = False,
    ) -> OutboundMessage | None:
        """Process a message directly and return the outbound payload.

        When ``blocking_mcp`` is False (the default, used in serve mode),
        MCP connection is attempted in the background so the request is
        never delayed.  When True (used in CLI single-message mode), the
        call blocks until MCP servers are connected or time out.
        """
        t0 = time.monotonic()
        # Detect config changes so tool list is always up-to-date.
        await self.check_mcp_config()
        if blocking_mcp:
            await self._connect_mcp()
        elif not self._mcp_connected and self._mcp_servers:
            # Non-blocking: kick off a background connection attempt so
            # this request isn't delayed.
            if not self._mcp_lock.locked():
                self.schedule_background(self._connect_mcp())
        msg = InboundMessage(channel=channel, sender_id="user", chat_id=chat_id, content=content)
        result = await self._process_message(
            msg, session_key=session_key, on_progress=on_progress,
            on_stream=on_stream, on_stream_end=on_stream_end,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        if result is not None:
            result.metadata["_elapsed_ms"] = elapsed_ms
        return result
