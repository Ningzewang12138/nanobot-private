"""Built-in slash command handlers."""

from __future__ import annotations

import asyncio
import os
import sys

from nanobot_cli import __version__
from nanobot_cli.bus.events import OutboundMessage
from nanobot_cli.command.router import CommandContext, CommandRouter
from nanobot_cli.utils.helpers import build_status_content


async def cmd_stop(ctx: CommandContext) -> OutboundMessage:
    """Cancel all active tasks and subagents for the session."""
    loop = ctx.loop
    msg = ctx.msg
    tasks = loop.cancel_session_tasks(msg.session_key)
    cancelled = sum(1 for t in tasks if not t.done() and t.cancel())
    for t in tasks:
        try:
            await t
        except (asyncio.CancelledError, Exception):
            pass
    sub_cancelled = await loop.subagents.cancel_by_session(msg.session_key)
    total = cancelled + sub_cancelled
    content = f"Stopped {total} task(s)." if total else "No active task to stop."
    return OutboundMessage(channel=msg.channel, chat_id=msg.chat_id, content=content)


async def cmd_restart(ctx: CommandContext) -> OutboundMessage:
    """Restart the process in-place via os.execv."""
    msg = ctx.msg

    async def _do_restart():
        await asyncio.sleep(1)
        os.execv(sys.executable, [sys.executable, "-m", "nanobot_cli"] + sys.argv[1:])

    asyncio.create_task(_do_restart())
    return OutboundMessage(channel=msg.channel, chat_id=msg.chat_id, content="Restarting...")


async def cmd_status(ctx: CommandContext) -> OutboundMessage:
    """Build an outbound status message for a session."""
    loop = ctx.loop
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    ctx_est = 0
    try:
        ctx_est, _ = loop.memory_consolidator.estimate_session_prompt_tokens(session)
    except Exception:
        pass
    if ctx_est <= 0:
        ctx_est = loop.last_usage.get("prompt_tokens", 0)
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content=build_status_content(
            version=__version__, model=loop.model,
            start_time=loop.start_time, last_usage=loop.last_usage,
            context_window_tokens=loop.context_window_tokens,
            session_msg_count=len(session.get_history(max_messages=0)),
            context_tokens_estimate=ctx_est,
        ),
        metadata={"render_as": "text"},
    )


async def cmd_new(ctx: CommandContext) -> OutboundMessage:
    """Start a fresh session."""
    loop = ctx.loop
    session = ctx.session or loop.sessions.get_or_create(ctx.key)
    snapshot = session.messages[session.last_consolidated:]
    session.clear()
    loop.sessions.save(session)
    loop.sessions.invalidate(session.key)
    if snapshot:
        loop.schedule_background(loop.memory_consolidator.archive_messages(snapshot))
    return OutboundMessage(
        channel=ctx.msg.channel, chat_id=ctx.msg.chat_id,
        content="New session started.",
    )


async def cmd_mcp(ctx: CommandContext) -> OutboundMessage:
    """MCP server management: list, reload."""
    loop = ctx.loop
    msg = ctx.msg
    args = (ctx.args or "").strip().lower()

    if not args or args == "list":
        servers = loop.get_mcp_status()
        if not servers:
            content = "No MCP servers configured.\nTip: add mcpServers to config.json — changes are auto-detected."
        else:
            lines = ["MCP Servers:"]
            for s in servers:
                status = "connected" if s["connected"] else "disconnected"
                lines.append(f"  {s['name']} ({s['transport']}) — {status}, {s['tools_count']} tools")
                for t in s["tools"]:
                    lines.append(f"    - {t}")
            lines.append("  (config changes are auto-detected)")
            content = "\n".join(lines)

    elif args == "reload":
        # Spawn reload in background so the priority dispatch returns
        # immediately and never blocks the run() loop.  The result is
        # delivered as a separate outbound message when the reload finishes.
        async def _bg_reload():
            from nanobot_cli.config.loader import load_config
            try:
                config = load_config()
                result = await loop.reload_mcp(config.tools.mcp_servers)
                if result["status"] == "ok":
                    body = (
                        f"MCP servers reloaded.\n"
                        f"  Removed: {result['tools_removed']} tools\n"
                        f"  Registered: {result['tools_registered']} tools\n"
                        f"  Servers: {', '.join(result.get('servers', [])) or '(none)'}"
                    )
                else:
                    body = f"MCP reload failed: {result.get('error', 'unknown error')}"
            except BaseException as e:
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                body = f"Error reloading MCP servers: {e}"
            try:
                await loop.bus.publish_outbound(OutboundMessage(
                    channel=msg.channel, chat_id=msg.chat_id, content=body,
                    metadata={"render_as": "text"},
                ))
            except BaseException:
                pass

        loop.schedule_background(_bg_reload())
        content = "Reloading MCP servers..."

    else:
        content = (
            "Usage:\n"
            "  /mcp           List MCP servers and tools\n"
            "  /mcp reload    Reload MCP servers from config"
        )

    return OutboundMessage(
        channel=msg.channel, chat_id=msg.chat_id, content=content,
        metadata={"render_as": "text"},
    )


async def cmd_help(ctx: CommandContext) -> OutboundMessage:
    """Return available slash commands."""
    lines = [
        "🐈 nanobot-cli commands:",
        "/new — Start a new conversation",
        "/stop — Stop the current task",
        "/restart — Restart the bot",
        "/status — Show bot status",
        "/mcp — Manage MCP server connections",
        "/help — Show available commands",
    ]
    return OutboundMessage(
        channel=ctx.msg.channel,
        chat_id=ctx.msg.chat_id,
        content="\n".join(lines),
        metadata={"render_as": "text"},
    )


def register_builtin_commands(router: CommandRouter) -> None:
    """Register the default set of slash commands."""
    router.priority("/stop", cmd_stop)
    router.priority("/restart", cmd_restart)
    # /mcp (list) and /mcp reload are both priority — handled before the
    # dispatch lock so they never block the run() loop or go through
    # the full _process_message pipeline.
    router.priority("/mcp", cmd_mcp)
    router.priority_prefix("/mcp ", cmd_mcp)
    # Also register as exact/prefix so that process_direct() → dispatch()
    # finds it in serve mode (dispatch only checks exact/prefix, not priority).
    router.exact("/mcp", cmd_mcp)
    router.prefix("/mcp ", cmd_mcp)
    router.exact("/new", cmd_new)
    router.exact("/status", cmd_status)
    router.exact("/help", cmd_help)
