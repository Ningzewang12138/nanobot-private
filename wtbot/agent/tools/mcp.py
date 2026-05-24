"""MCP client: connects to MCP servers and wraps their tools as native wtbot tools."""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import httpx
from loguru import logger

from wtbot.agent.tools.base import Tool
from wtbot.agent.tools.registry import ToolRegistry


def _extract_nullable_branch(options: Any) -> tuple[dict[str, Any], bool] | None:
    """Return the single non-null branch for nullable unions."""
    if not isinstance(options, list):
        return None

    non_null: list[dict[str, Any]] = []
    saw_null = False
    for option in options:
        if not isinstance(option, dict):
            return None
        if option.get("type") == "null":
            saw_null = True
            continue
        non_null.append(option)

    if saw_null and len(non_null) == 1:
        return non_null[0], True
    return None


def _normalize_schema_for_openai(schema: Any) -> dict[str, Any]:
    """Normalize only nullable JSON Schema patterns for tool definitions."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    normalized = dict(schema)

    raw_type = normalized.get("type")
    if isinstance(raw_type, list):
        non_null = [item for item in raw_type if item != "null"]
        if "null" in raw_type and len(non_null) == 1:
            normalized["type"] = non_null[0]
            normalized["nullable"] = True

    for key in ("oneOf", "anyOf"):
        nullable_branch = _extract_nullable_branch(normalized.get(key))
        if nullable_branch is not None:
            branch, _ = nullable_branch
            merged = {k: v for k, v in normalized.items() if k != key}
            merged.update(branch)
            normalized = merged
            normalized["nullable"] = True
            break

    if "properties" in normalized and isinstance(normalized["properties"], dict):
        normalized["properties"] = {
            name: _normalize_schema_for_openai(prop)
            if isinstance(prop, dict)
            else prop
            for name, prop in normalized["properties"].items()
        }

    if "items" in normalized and isinstance(normalized["items"], dict):
        normalized["items"] = _normalize_schema_for_openai(normalized["items"])

    if normalized.get("type") != "object":
        return normalized

    normalized.setdefault("properties", {})
    normalized.setdefault("required", [])
    return normalized


class MCPToolWrapper(Tool):
    """Wraps a single MCP server tool as a wtbot Tool.

    Includes a circuit breaker: after ``_TRIP_THRESHOLD`` consecutive failures
    the tool is "tripped" and returns instant errors without contacting the
    server.  A tripped tool notifies its ``on_trip`` callback (if set) so
    the owning AgentLoop can schedule a reconnection attempt.
    """

    _TRIP_THRESHOLD = 3  # consecutive failures before tripping

    def __init__(self, session, server_name: str, tool_def, tool_timeout: int = 30):
        self._session = session
        self._server_name = server_name
        self._original_name = tool_def.name
        self._name = f"mcp_{server_name}_{tool_def.name}"
        self._description = tool_def.description or tool_def.name
        raw_schema = tool_def.inputSchema or {"type": "object", "properties": {}}
        self._parameters = _normalize_schema_for_openai(raw_schema)
        self._tool_timeout = tool_timeout
        # Circuit breaker state
        self._consecutive_failures: int = 0
        self._tripped: bool = False
        self.on_trip: Any = None  # callable(server_name) set by AgentLoop

    @property
    def name(self) -> str:
        return self._name

    @property
    def server_name(self) -> str:
        return self._server_name

    @property
    def description(self) -> str:
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._parameters

    @property
    def tripped(self) -> bool:
        return self._tripped

    def reset(self) -> None:
        """Reset the circuit breaker (e.g. after successful reconnection)."""
        self._consecutive_failures = 0
        self._tripped = False

    def _record_failure(self) -> None:
        """Record a failure and trip the breaker if threshold reached."""
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._TRIP_THRESHOLD and not self._tripped:
            self._tripped = True
            logger.warning(
                "MCP tool '{}' circuit breaker tripped after {} consecutive failures",
                self._name,
                self._consecutive_failures,
            )
            if self.on_trip:
                try:
                    self.on_trip(self._server_name)
                except Exception:
                    pass

    def _record_success(self) -> None:
        """Record a success and reset the failure counter."""
        self._consecutive_failures = 0
        # Note: do NOT reset _tripped here — once tripped, only an explicit
        # reload/reconnect should clear it (via reset()).

    async def execute(self, **kwargs: Any) -> str:
        from mcp import types

        if self._tripped:
            return (
                f"Error: MCP server '{self._server_name}' is unreachable "
                f"(circuit breaker tripped after {self._consecutive_failures} failures). "
                f"Use a different approach or wait for automatic reconnection."
            )

        try:
            result = await asyncio.wait_for(
                self._session.call_tool(self._original_name, arguments=kwargs),
                timeout=self._tool_timeout,
            )
        except asyncio.TimeoutError:
            logger.warning("MCP tool '{}' timed out after {}s", self._name, self._tool_timeout)
            self._record_failure()
            return f"Error: MCP tool '{self._name}' timed out after {self._tool_timeout}s"
        except asyncio.CancelledError:
            # MCP SDK's anyio cancel scopes can leak CancelledError on timeout/failure.
            # Re-raise only if our task was externally cancelled (e.g. /stop).
            task = asyncio.current_task()
            if task is not None and task.cancelling() > 0:
                raise
            logger.warning("MCP tool '{}' was cancelled by server/SDK", self._name)
            self._record_failure()
            return f"Error: MCP tool '{self._name}' was cancelled by server"
        except BaseException as exc:
            # Catch BaseException to handle BaseExceptionGroup from anyio
            # cancel-scope teardown.  Re-raise KeyboardInterrupt/SystemExit.
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "MCP tool '{}' failed: {}: {}",
                self._name,
                type(exc).__name__,
                exc,
            )
            self._record_failure()
            return f"Error: MCP tool '{self._name}' failed: {type(exc).__name__}"

        self._record_success()
        parts = []
        for block in result.content:
            if isinstance(block, types.TextContent):
                parts.append(block.text)
            else:
                parts.append(str(block))
        return "\n".join(parts) or "(no output)"


@dataclass
class MCPConnectResult:
    """Result of connecting to MCP servers."""

    connected_servers: set[str]
    """Names of servers that connected successfully."""
    stacks: dict[str, AsyncExitStack]
    """Per-server AsyncExitStack for independent lifecycle management."""
    failed_servers: dict[str, str]
    """server_name -> error message for servers that failed."""


async def _connect_single_server(
    name: str,
    cfg: Any,
    registry: ToolRegistry,
    on_tool_trip: Any,
    timeout: float = 10.0,
) -> tuple[str, AsyncExitStack | None, str | None]:
    """Connect a single MCP server with its own stack and timeout.

    Returns (server_name, stack_or_None, error_or_None).
    """
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.sse import sse_client
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client

    stack = AsyncExitStack()
    await stack.__aenter__()

    try:
        transport_type = cfg.type
        if not transport_type:
            if cfg.command:
                transport_type = "stdio"
            elif cfg.url:
                transport_type = (
                    "sse" if cfg.url.rstrip("/").endswith("/sse") else "streamableHttp"
                )
            else:
                await stack.aclose()
                return name, None, "no command or url configured"

        if transport_type == "stdio":
            params = StdioServerParameters(
                command=cfg.command, args=cfg.args, env=cfg.env or None
            )
            read, write = await stack.enter_async_context(stdio_client(params))
        elif transport_type == "sse":
            def httpx_client_factory(
                headers: dict[str, str] | None = None,
                timeout: httpx.Timeout | None = None,
                auth: httpx.Auth | None = None,
            ) -> httpx.AsyncClient:
                merged_headers = {**(cfg.headers or {}), **(headers or {})}
                return httpx.AsyncClient(
                    headers=merged_headers or None,
                    follow_redirects=True,
                    timeout=timeout,
                    auth=auth,
                )

            read, write = await stack.enter_async_context(
                sse_client(cfg.url, httpx_client_factory=httpx_client_factory)
            )
        elif transport_type == "streamableHttp":
            http_client = await stack.enter_async_context(
                httpx.AsyncClient(
                    headers=cfg.headers or None,
                    follow_redirects=True,
                    timeout=None,
                )
            )
            read, write, _ = await stack.enter_async_context(
                streamable_http_client(cfg.url, http_client=http_client)
            )
        else:
            await stack.aclose()
            return name, None, f"unknown transport type '{transport_type}'"

        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()

        tools = await session.list_tools()
        enabled_tools = set(cfg.enabled_tools)
        allow_all_tools = "*" in enabled_tools
        registered_count = 0
        matched_enabled_tools: set[str] = set()
        for tool_def in tools.tools:
            wrapped_name = f"mcp_{name}_{tool_def.name}"
            if (
                not allow_all_tools
                and tool_def.name not in enabled_tools
                and wrapped_name not in enabled_tools
            ):
                logger.debug(
                    "MCP: skipping tool '{}' from server '{}' (not in enabledTools)",
                    wrapped_name,
                    name,
                )
                continue
            wrapper = MCPToolWrapper(session, name, tool_def, tool_timeout=cfg.tool_timeout)
            wrapper.on_trip = on_tool_trip
            registry.register(wrapper)
            logger.debug("MCP: registered tool '{}' from server '{}'", wrapper.name, name)
            registered_count += 1
            if enabled_tools:
                if tool_def.name in enabled_tools:
                    matched_enabled_tools.add(tool_def.name)
                if wrapped_name in enabled_tools:
                    matched_enabled_tools.add(wrapped_name)

        if enabled_tools and not allow_all_tools:
            unmatched_enabled_tools = sorted(enabled_tools - matched_enabled_tools)
            if unmatched_enabled_tools:
                available_raw = [t.name for t in tools.tools]
                available_wrapped = [f"mcp_{name}_{t.name}" for t in tools.tools]
                logger.warning(
                    "MCP server '{}': enabledTools entries not found: {}. Available raw names: {}. "
                    "Available wrapped names: {}",
                    name,
                    ", ".join(unmatched_enabled_tools),
                    ", ".join(available_raw) or "(none)",
                    ", ".join(available_wrapped) or "(none)",
                )

        logger.info("MCP server '{}': connected, {} tools registered", name, registered_count)
        return name, stack, None

    except asyncio.TimeoutError:
        logger.error("MCP server '{}': connection timed out ({}s)", name, timeout)
        # Clean up partially-registered tools from this server
        for n in list(registry.tool_names):
            if n.startswith(f"mcp_{name}_"):
                registry.unregister(n)
        try:
            await asyncio.wait_for(stack.aclose(), timeout=5.0)
        except BaseException:
            pass
        return name, None, f"connection timed out ({timeout}s)"
    except Exception as e:
        logger.error("MCP server '{}': failed to connect: {}", name, e)
        for n in list(registry.tool_names):
            if n.startswith(f"mcp_{name}_"):
                registry.unregister(n)
        try:
            await asyncio.wait_for(stack.aclose(), timeout=5.0)
        except BaseException:
            pass
        return name, None, str(e)


async def connect_mcp_servers(
    mcp_servers: dict,
    registry: ToolRegistry,
    on_tool_trip: Any = None,
    per_server_timeout: float = 10.0,
) -> MCPConnectResult:
    """Connect to configured MCP servers concurrently with per-server timeouts.

    Each server gets its own AsyncExitStack so one server's failure or slow
    cleanup doesn't affect others.  Connections run in parallel via
    asyncio.gather — one slow server no longer blocks the rest.

    Args:
        on_tool_trip: Optional callback ``(server_name: str) -> None`` invoked
            when a tool's circuit breaker trips (consecutive failures).
        per_server_timeout: Timeout in seconds for each individual server
            connection (default 10s).

    Returns:
        MCPConnectResult with connected servers, their stacks, and failures.
    """

    async def _connect_with_timeout(name: str, cfg: Any):
        return await asyncio.wait_for(
            _connect_single_server(name, cfg, registry, on_tool_trip, per_server_timeout),
            timeout=per_server_timeout,
        )

    tasks = []
    for name, cfg in mcp_servers.items():
        tasks.append(_connect_with_timeout(name, cfg))

    if not tasks:
        return MCPConnectResult(connected_servers=set(), stacks={}, failed_servers={})

    results = await asyncio.gather(*tasks, return_exceptions=True)

    connected_servers: set[str] = set()
    stacks: dict[str, AsyncExitStack] = {}
    failed_servers: dict[str, str] = {}

    server_names = list(mcp_servers.keys())
    for i, result in enumerate(results):
        name = server_names[i]
        if isinstance(result, BaseException):
            # asyncio.TimeoutError from the outer wait_for, or unexpected error
            error_msg = f"{type(result).__name__}: {result}" if str(result) else type(result).__name__
            logger.error("MCP server '{}': failed: {}", name, error_msg)
            # Clean up any tools that might have been partially registered
            for n in list(registry.tool_names):
                if n.startswith(f"mcp_{name}_"):
                    registry.unregister(n)
            failed_servers[name] = error_msg
        else:
            srv_name, srv_stack, error = result
            if srv_stack is not None:
                connected_servers.add(srv_name)
                stacks[srv_name] = srv_stack
            else:
                failed_servers[srv_name] = error or "unknown error"

    return MCPConnectResult(
        connected_servers=connected_servers,
        stacks=stacks,
        failed_servers=failed_servers,
    )
