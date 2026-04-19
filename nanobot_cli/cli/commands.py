"""CLI commands for nanobot-cli."""

import asyncio
from contextlib import contextmanager, nullcontext

import os
import signal
import sys
from pathlib import Path
from typing import Any

# Force UTF-8 encoding for Windows console
if sys.platform == "win32":
    if sys.stdout.encoding != "utf-8":
        os.environ["PYTHONIOENCODING"] = "utf-8"
        # Re-open stdout/stderr with UTF-8 encoding
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

import typer
from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.formatted_text import ANSI, HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text

from nanobot_cli import __logo__, __version__
from nanobot_cli.cli.stream import StreamRenderer, ThinkingSpinner
from nanobot_cli.config.paths import get_workspace_path, is_default_workspace
from nanobot_cli.config.schema import Config
from nanobot_cli.utils.helpers import sync_workspace_templates

app = typer.Typer(
    name="nanobot-cli",
    context_settings={"help_option_names": ["-h", "--help"]},
    help=f"{__logo__} nanobot-cli - Personal AI Agent",
    no_args_is_help=True,
)

console = Console()
EXIT_COMMANDS = {"exit", "quit", "/exit", "/quit", ":q"}

# ---------------------------------------------------------------------------
# CLI input: prompt_toolkit for editing, paste, history, and display
# ---------------------------------------------------------------------------

_PROMPT_SESSION: PromptSession | None = None
_SAVED_TERM_ATTRS = None  # original termios settings, restored on exit

# Slash command definitions: (command, description).
# Order determines display order in the completion menu.
_SLASH_COMMANDS: list[tuple[str, str]] = [
    ("/new",         "Start a new conversation"),
    ("/stop",        "Stop the current task"),
    ("/status",      "Show bot status"),
    ("/mcp",         "List MCP server connections"),
    ("/mcp reload",  "Reload MCP servers from config"),
    ("/restart",     "Restart the bot"),
    ("/help",        "Show available commands"),
]


class _SlashCompleter:
    """prompt_toolkit Completer that shows slash commands when input starts with '/'."""

    def get_completions(self, document, complete_event):
        from prompt_toolkit.completion import Completion

        text = document.text_before_cursor
        if not text.startswith("/"):
            return

        text_lower = text.lower()
        for cmd, desc in _SLASH_COMMANDS:
            if cmd.lower().startswith(text_lower):
                yield Completion(
                    cmd,
                    start_position=-len(text),
                    display_meta=desc,
                )

    # Satisfy prompt_toolkit's Completer protocol without importing at module
    # level.  prompt_toolkit checks for get_completions (duck-typing), and the
    # async wrapper is only needed if the caller uses get_completions_async.
    async def get_completions_async(self, document, complete_event):
        for c in self.get_completions(document, complete_event):
            yield c


def _flush_pending_tty_input() -> None:
    """Drop unread keypresses typed while the model was generating output."""
    try:
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return
    except Exception:
        return

    try:
        import termios
        termios.tcflush(fd, termios.TCIFLUSH)
        return
    except Exception:
        pass

    try:
        import select  # F34: only import on POSIX where it works on stdin
        while True:
            ready, _, _ = select.select([fd], [], [], 0)
            if not ready:
                break
            if not os.read(fd, 4096):
                break
    except Exception:
        return


def _restore_terminal() -> None:
    """Restore terminal to its original state (echo, line buffering, etc.)."""
    if _SAVED_TERM_ATTRS is None:
        return
    try:
        import termios
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _SAVED_TERM_ATTRS)
    except Exception:
        pass


def _init_prompt_session() -> None:
    """Create the prompt_toolkit session with persistent file history."""
    global _PROMPT_SESSION, _SAVED_TERM_ATTRS

    # Save terminal state so we can restore it on exit
    try:
        import termios
        _SAVED_TERM_ATTRS = termios.tcgetattr(sys.stdin.fileno())
    except Exception:
        pass

    from nanobot_cli.config.paths import get_cli_history_path

    history_file = get_cli_history_path()
    history_file.parent.mkdir(parents=True, exist_ok=True)

    _PROMPT_SESSION = PromptSession(
        history=FileHistory(str(history_file)),
        enable_open_in_editor=False,
        multiline=False,   # Enter submits (single line mode)
        completer=_SlashCompleter(),
        complete_while_typing=True,
    )


def _make_console() -> Console:
    # Re-export from stream module (canonical definition).
    from nanobot_cli.cli.stream import _make_console as _mc
    return _mc()


def _render_interactive_ansi(render_fn) -> str:
    """Render Rich output to ANSI so prompt_toolkit can print it safely."""
    ansi_console = Console(
        force_terminal=True,
        color_system=console.color_system or "standard",
        width=console.width,
    )
    with ansi_console.capture() as capture:
        render_fn(ansi_console)
    return capture.get()


def _print_agent_response(
    response: str,
    render_markdown: bool,
    metadata: dict | None = None,
) -> None:
    """Render assistant response with consistent terminal styling."""
    console = _make_console()
    content = response or ""
    body = _response_renderable(content, render_markdown, metadata)
    console.print()
    console.print(f"[cyan]{__logo__} nanobot-cli[/cyan]")
    console.print(body)
    console.print()


def _response_renderable(content: str, render_markdown: bool, metadata: dict | None = None):
    """Render plain-text command output without markdown collapsing newlines."""
    if not render_markdown:
        return Text(content)
    if (metadata or {}).get("render_as") == "text":
        return Text(content)
    return Markdown(content)


async def _print_interactive_line(text: str) -> None:
    """Print async interactive updates with prompt_toolkit-safe Rich styling."""
    def _write() -> None:
        ansi = _render_interactive_ansi(
            lambda c: c.print(f"  [dim]\u21b3 {text}[/dim]")
        )
        print_formatted_text(ANSI(ansi), end="")

    await run_in_terminal(_write)


async def _print_interactive_response(
    response: str,
    render_markdown: bool,
    metadata: dict | None = None,
) -> None:
    """Print async interactive replies with prompt_toolkit-safe Rich styling."""
    def _write() -> None:
        content = response or ""
        ansi = _render_interactive_ansi(
            lambda c: (
                c.print(),
                c.print(f"[cyan]{__logo__} nanobot-cli[/cyan]"),
                c.print(_response_renderable(content, render_markdown, metadata)),
                c.print(),
            )
        )
        print_formatted_text(ANSI(ansi), end="")

    await run_in_terminal(_write)


def _print_cli_progress_line(text: str, thinking: ThinkingSpinner | None) -> None:
    """Print a CLI progress line, pausing the spinner if needed."""
    with thinking.pause() if thinking else nullcontext():
        console.print(f"  [dim]\u21b3 {text}[/dim]")


async def _print_interactive_progress_line(text: str, thinking: ThinkingSpinner | None) -> None:
    """Print an interactive progress line, pausing the spinner if needed."""
    with thinking.pause() if thinking else nullcontext():
        await _print_interactive_line(text)


def _is_exit_command(command: str) -> bool:
    """Return True when input should end interactive chat."""
    return command.lower() in EXIT_COMMANDS


async def _read_interactive_input_async() -> str:
    """Read user input using prompt_toolkit (handles paste, history, display)."""
    if _PROMPT_SESSION is None:
        raise RuntimeError("Call _init_prompt_session() first")
    try:
        with patch_stdout():
            return await _PROMPT_SESSION.prompt_async(
                HTML("<b fg='ansiblue'>You:</b> "),
            )
    except EOFError as exc:
        raise KeyboardInterrupt from exc



def version_callback(value: bool):
    if value:
        console.print(f"{__logo__} nanobot-cli v{__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        None, "--version", "-v", callback=version_callback, is_eager=True
    ),
):
    """nanobot-cli - Personal AI Agent."""
    pass


# ============================================================================
# Onboard / Setup
# ============================================================================


@app.command()
def onboard(
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    config_file: str | None = typer.Option(None, "--config", "-c", help="Path to config file"),
    wizard: bool = typer.Option(False, "--wizard", help="Use interactive wizard"),
):
    """Initialize nanobot-cli configuration and workspace."""
    from nanobot_cli.config.loader import get_config_path, load_config, save_config, set_config_path
    from nanobot_cli.config.schema import Config

    if config_file:
        config_path = Path(config_file).expanduser().resolve()
        set_config_path(config_path)
        console.print(f"[dim]Using config: {config_path}[/dim]")
    else:
        config_path = get_config_path()

    def _apply_workspace_override(loaded: Config) -> Config:
        if workspace:
            loaded.agents.defaults.workspace = workspace
        return loaded

    # Create or update config
    if config_path.exists():
        if wizard:
            config = _apply_workspace_override(load_config(config_path))
        else:
            console.print(f"[yellow]Config already exists at {config_path}[/yellow]")
            console.print("  [bold]y[/bold] = overwrite with defaults (existing values will be lost)")
            console.print("  [bold]N[/bold] = refresh config, keeping existing values and adding new fields")
            if typer.confirm("Overwrite?"):
                config = _apply_workspace_override(Config())
                save_config(config, config_path)
                console.print(f"[green]\u2713[/green] Config reset to defaults at {config_path}")
            else:
                config = _apply_workspace_override(load_config(config_path))
                save_config(config, config_path)
                console.print(f"[green]\u2713[/green] Config refreshed at {config_path} (existing values preserved)")
    else:
        config = _apply_workspace_override(Config())
        if not wizard:
            save_config(config, config_path)
            console.print(f"[green]\u2713[/green] Created config at {config_path}")

    # Run interactive wizard if enabled
    if wizard:
        from nanobot_cli.cli.onboard import run_onboard

        try:
            result = run_onboard(initial_config=config)
            if not result.should_save:
                console.print("[yellow]Configuration discarded. No changes were saved.[/yellow]")
                return

            config = result.config
            save_config(config, config_path)
            console.print(f"[green]\u2713[/green] Config saved at {config_path}")
        except Exception as e:
            console.print(f"[red]\u2717[/red] Error during configuration: {e}")
            console.print("[yellow]Please run 'nanobot-cli onboard' again to complete setup.[/yellow]")
            raise typer.Exit(1)

    # Create workspace, preferring the configured workspace path.
    workspace_path = get_workspace_path(config.workspace_path)
    if not workspace_path.exists():
        workspace_path.mkdir(parents=True, exist_ok=True)
        console.print(f"[green]\u2713[/green] Created workspace at {workspace_path}")

    sync_workspace_templates(workspace_path)

    agent_cmd = 'nanobot-cli agent -m "Hello!"'
    if config_file:
        agent_cmd += f" --config {config_path}"

    console.print(f"\n{__logo__} nanobot-cli is ready!")
    console.print("\nNext steps:")
    if wizard:
        console.print(f"  1. Chat: [cyan]{agent_cmd}[/cyan]")
    else:
        console.print(f"  1. Add your API key to [cyan]{config_path}[/cyan]")
        console.print("     Get one at: https://openrouter.ai/keys")
        console.print(f"  2. Chat: [cyan]{agent_cmd}[/cyan]")


def _make_provider(config: Config):
    """Create the appropriate LLM provider from config (F22: delegates to factory)."""
    from nanobot_cli.errors import ProviderConfigError
    from nanobot_cli.providers.factory import create_provider

    try:
        return create_provider(config)
    except ProviderConfigError as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)


def _load_runtime_config(config: str | None = None, workspace: str | None = None) -> Config:
    """Load config and optionally override the active workspace."""
    from nanobot_cli.config.loader import load_config, set_config_path

    config_path = None
    if config:
        config_path = Path(config).expanduser().resolve()
        if not config_path.exists():
            console.print(f"[red]Error: Config file not found: {config_path}[/red]")
            raise typer.Exit(1)
        set_config_path(config_path)
        console.print(f"[dim]Using config: {config_path}[/dim]")

    loaded = load_config(config_path)
    _warn_deprecated_config_keys(config_path)
    if workspace:
        loaded.agents.defaults.workspace = workspace
    return loaded


def _warn_deprecated_config_keys(config_path: Path | None) -> None:
    """Hint users to remove obsolete keys from their config file."""
    import json
    from nanobot_cli.config.loader import get_config_path

    path = config_path or get_config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if "memoryWindow" in raw.get("agents", {}).get("defaults", {}):
        console.print(
            "[dim]Hint: `memoryWindow` in your config is no longer used "
            "and can be safely removed.[/dim]"
        )


def _setup_logging(logs: bool) -> None:
    """Enable or disable nanobot-cli runtime logging."""
    from loguru import logger
    if logs:
        logger.enable("nanobot_cli")
    else:
        logger.disable("nanobot_cli")


def _create_cron(cfg: "Config") -> Any:
    """Create CronService with workspace-scoped store, migrating legacy data if needed."""
    from nanobot_cli.cron.service import CronService
    if is_default_workspace(cfg.workspace_path):
        _migrate_cron_store(cfg)
    return CronService(cfg.workspace_path / "cron" / "jobs.json")


def _build_agent_loop(
    cfg: "Config",
    bus: Any,
    cron: Any,
    session_manager: Any | None = None,
) -> Any:
    """Construct an AgentLoop from the given config objects."""
    from nanobot_cli.agent.loop import AgentLoop

    return AgentLoop(
        bus=bus,
        provider=_make_provider(cfg),
        workspace=cfg.workspace_path,
        model=cfg.agents.defaults.model,
        max_iterations=cfg.agents.defaults.max_tool_iterations,
        max_auto_continuations=cfg.agents.defaults.max_auto_continuations,
        auto_continuation_timeout=cfg.agents.defaults.auto_continuation_timeout,
        context_window_tokens=cfg.agents.defaults.context_window_tokens,
        context_compact_threshold=cfg.agents.defaults.context_compact_threshold,
        web_search_config=cfg.tools.web.search,
        web_proxy=cfg.tools.web.proxy or None,
        exec_config=cfg.tools.exec,
        cron_service=cron,
        restrict_to_workspace=cfg.tools.restrict_to_workspace,
        mcp_servers=cfg.tools.mcp_servers,
        timezone=cfg.agents.defaults.timezone,
        session_manager=session_manager,
    )


def _migrate_cron_store(config: "Config") -> None:
    """One-time migration: move legacy global cron store into the workspace."""
    from nanobot_cli.config.paths import get_cron_dir

    legacy_path = get_cron_dir() / "jobs.json"
    new_path = config.workspace_path / "cron" / "jobs.json"
    if legacy_path.is_file() and not new_path.exists():
        new_path.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.move(str(legacy_path), str(new_path))


def _prompt_session_choice(sessions: Any, default_key: str) -> str:
    """Show all existing sessions and let the user pick one or start fresh.

    Returns the chosen session key.
    """
    from datetime import datetime as _dt

    # Collect non-empty sessions (most recent first, cap at 9).
    all_info = sessions.list_sessions()  # sorted by updated_at desc
    candidates: list[tuple[str, int, str]] = []  # (key, msg_count, updated_at)
    for info in all_info[:9]:
        key = info["key"]
        session = sessions.get_or_create(key)
        count = len(session.messages)
        if count > 0:
            candidates.append((key, count, info.get("updated_at", "")))

    if not candidates:
        console.print("[dim]Starting new session.[/dim]")
        return default_key

    console.print("[dim]Existing sessions:[/dim]")
    for i, (key, count, updated) in enumerate(candidates, 1):
        try:
            ts = _dt.fromisoformat(updated).strftime("%Y-%m-%d %H:%M")
        except Exception:
            ts = updated or "unknown"
        console.print(f"  [bold]{i}[/bold] [cyan]{key}[/cyan] — {count} messages, last active {ts}")

    new_num = len(candidates) + 1
    console.print(f"  [bold]{new_num}[/bold] Start new session")

    try:
        choice = input(f"  Choose [1-{new_num}] (default: 1): ").strip()
    except (EOFError, KeyboardInterrupt):
        console.print()
        choice = "1"

    # "New session" chosen
    if choice == str(new_num):
        if sessions.session_exists(default_key):
            s = sessions.get_or_create(default_key)
            s.clear()
            sessions.save(s)
            sessions.invalidate(s.key)
        console.print("[dim]New session started.[/dim]")
        return default_key

    # Parse numeric choice (default: 1 = most recent)
    try:
        idx = int(choice) - 1
    except ValueError:
        idx = 0

    if not (0 <= idx < len(candidates)):
        idx = 0

    chosen_key, chosen_count, _ = candidates[idx]
    console.print(f"[dim]Resuming session [cyan]{chosen_key}[/cyan] ({chosen_count} messages).[/dim]")
    return chosen_key


# ============================================================================
# Agent Commands
# ============================================================================


@app.command()
def agent(
    message: str = typer.Option(None, "--message", "-m", help="Message to send to the agent"),
    session_id: str = typer.Option("cli:direct", "--session", "-s", help="Session ID"),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    config: str | None = typer.Option(None, "--config", "-c", help="Config file path"),
    markdown: bool = typer.Option(True, "--markdown/--no-markdown", help="Render assistant output as Markdown"),
    logs: bool = typer.Option(False, "--logs/--no-logs", help="Show nanobot-cli runtime logs during chat"),
):
    """Interact with the agent directly."""
    from nanobot_cli.bus.queue import MessageBus
    config = _load_runtime_config(config, workspace)
    sync_workspace_templates(config.workspace_path)

    bus = MessageBus()
    cron = _create_cron(config)
    _setup_logging(logs)

    agent_loop = _build_agent_loop(config, bus, cron)

    # Shared reference for progress callbacks
    _thinking: ThinkingSpinner | None = None

    async def _cli_progress(content: str, *, tool_hint: bool = False) -> None:
        _print_cli_progress_line(content, _thinking)

    if message:
        # Single message mode - direct call, no bus needed
        async def run_once():
            renderer = StreamRenderer(render_markdown=markdown)
            response = await agent_loop.process_direct(
                message, session_id,
                on_progress=_cli_progress,
                on_stream=renderer.on_delta,
                on_stream_end=renderer.on_end,
                blocking_mcp=True,
            )
            if not renderer.streamed:
                await renderer.close()
                _print_agent_response(
                    response.content if response else "",
                    render_markdown=markdown,
                    metadata=response.metadata if response else None,
                )
            elapsed_ms = (response.metadata or {}).get("_elapsed_ms") if response else None
            if elapsed_ms is not None:
                _make_console().print(f"  [dim]({elapsed_ms / 1000:.1f}s)[/dim]")
            await agent_loop.close_mcp()

        asyncio.run(run_once())
    else:
        # Interactive mode - route through bus like other channels
        from nanobot_cli.bus.events import InboundMessage
        _init_prompt_session()

        if ":" in session_id:
            cli_channel, cli_chat_id = session_id.split(":", 1)
        else:
            cli_channel, cli_chat_id = "cli", session_id

        # Ask user whether to resume the previous session or start fresh.
        session_key = f"{cli_channel}:{cli_chat_id}"
        session_id = _prompt_session_choice(agent_loop.sessions, session_key)
        if ":" in session_id:
            cli_channel, cli_chat_id = session_id.split(":", 1)
        else:
            cli_channel, cli_chat_id = "cli", session_id

        console.print(f"{__logo__} Interactive mode (type [bold]exit[/bold] or [bold]Ctrl+C[/bold] to quit)\n")

        def _handle_signal(signum, frame):
            sig_name = signal.Signals(signum).name
            _restore_terminal()
            console.print(f"\nReceived {sig_name}, goodbye!")
            sys.exit(0)

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        # SIGHUP is not available on Windows
        if hasattr(signal, 'SIGHUP'):
            signal.signal(signal.SIGHUP, _handle_signal)
        # Ignore SIGPIPE to prevent silent process termination when writing to closed pipes
        if hasattr(signal, 'SIGPIPE'):
            signal.signal(signal.SIGPIPE, signal.SIG_IGN)

        async def run_interactive():
            bus_task = asyncio.create_task(agent_loop.run())
            turn_done = asyncio.Event()
            turn_done.set()
            turn_response: list[tuple[str, dict]] = []
            turn_elapsed_ms: int | None = None
            renderer: StreamRenderer | None = None

            async def _consume_outbound():
                nonlocal renderer, turn_elapsed_ms
                while True:
                    try:
                        msg = await asyncio.wait_for(bus.consume_outbound(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    except asyncio.CancelledError:
                        break

                    try:
                        if msg.metadata.get("_stream_delta"):
                            if renderer:
                                await renderer.on_delta(msg.content)
                            continue
                        if msg.metadata.get("_stream_end"):
                            if renderer:
                                await renderer.on_end(
                                    resuming=msg.metadata.get("_resuming", False),
                                )
                            continue
                        if msg.metadata.get("_streamed"):
                            # If the renderer never streamed any visible content
                            # (e.g., LLM errors after tool calls), show the final
                            # content as a regular response instead of discarding it.
                            turn_elapsed_ms = msg.metadata.get("_elapsed_ms")
                            if renderer and not renderer.streamed and msg.content:
                                await renderer.close()
                                renderer = None
                                turn_response.append((msg.content, dict(msg.metadata or {})))
                            turn_done.set()
                            continue

                        if msg.metadata.get("_progress"):
                            await _print_interactive_progress_line(msg.content, _thinking)
                            continue

                        if not turn_done.is_set():
                            if msg.content:
                                turn_response.append((msg.content, dict(msg.metadata or {})))
                            turn_elapsed_ms = (msg.metadata or {}).get("_elapsed_ms")
                            turn_done.set()
                        elif msg.content:
                            await _print_interactive_response(
                                msg.content,
                                render_markdown=markdown,
                                metadata=msg.metadata,
                            )
                    except asyncio.CancelledError:
                        break
                    except Exception:
                        # Never let a rendering error crash the consumer loop;
                        # unset turn_done would hang the CLI forever.
                        logger.exception("Error processing outbound message")
                        if not turn_done.is_set():
                            turn_done.set()

            outbound_task = asyncio.create_task(_consume_outbound())

            try:
                while True:
                    try:
                        _flush_pending_tty_input()
                        user_input = await _read_interactive_input_async()
                        command = user_input.strip()
                        if not command:
                            continue

                        if _is_exit_command(command):
                            _restore_terminal()
                            console.print("\nGoodbye!")
                            break

                        turn_done.clear()
                        turn_response.clear()
                        turn_elapsed_ms = None
                        renderer = StreamRenderer(render_markdown=markdown)

                        await bus.publish_inbound(InboundMessage(
                            channel=cli_channel,
                            sender_id="user",
                            chat_id=cli_chat_id,
                            content=user_input,
                            metadata={"_wants_stream": True},
                        ))

                        await turn_done.wait()

                        elapsed_ms = turn_elapsed_ms
                        if not elapsed_ms and turn_response:
                            elapsed_ms = turn_response[0][1].get("_elapsed_ms")

                        if turn_response:
                            content, meta = turn_response[0]
                            if content and not meta.get("_streamed"):
                                if renderer:
                                    await renderer.close()
                                _print_agent_response(
                                    content, render_markdown=markdown, metadata=meta,
                                )
                        elif renderer and not renderer.streamed:
                            await renderer.close()

                        if elapsed_ms is not None:
                            _make_console().print(f"  [dim]({elapsed_ms / 1000:.1f}s)[/dim]")
                    except KeyboardInterrupt:
                        _restore_terminal()
                        console.print("\nGoodbye!")
                        break
                    except EOFError:
                        _restore_terminal()
                        console.print("\nGoodbye!")
                        break
            finally:
                agent_loop.stop()
                outbound_task.cancel()
                await asyncio.gather(bus_task, outbound_task, return_exceptions=True)
                await agent_loop.close_mcp()

        asyncio.run(run_interactive())


# ============================================================================
# Serve Command (REST API)
# ============================================================================


@app.command()
def serve(
    port: int = typer.Option(8200, "--port", "-p", help="Server port"),
    host: str = typer.Option("127.0.0.1", "--host", help="Server host"),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    config: str | None = typer.Option(None, "--config", "-c", help="Config file path"),
    logs: bool = typer.Option(False, "--logs/--no-logs", help="Show nanobot-cli runtime logs"),
):
    """Start the REST API server."""
    from nanobot_cli.api.server import create_app
    from nanobot_cli.bus.queue import MessageBus
    from nanobot_cli.session.manager import SessionManager

    cfg = _load_runtime_config(config, workspace)
    sync_workspace_templates(cfg.workspace_path)
    _setup_logging(logs)

    bus = MessageBus()
    session_manager = SessionManager(cfg.workspace_path)
    cron = _create_cron(cfg)

    # Pass session_manager so AgentLoop and the API share the same session store.
    agent_loop = _build_agent_loop(cfg, bus, cron, session_manager=session_manager)

    app = create_app(agent_loop, session_manager, api_config=cfg.api, bus=bus)

    console.print(f"{__logo__} nanobot-cli API server v{__version__}")
    console.print(f"  Listening on [cyan]http://{host}:{port}[/cyan]")
    console.print(f"  Web UI at  [cyan]http://{host}:{port}/ui[/cyan]")
    console.print(f"  API docs at [cyan]http://{host}:{port}/docs[/cyan]")

    import uvicorn
    uvicorn.run(app, host=host, port=port, log_level="info")


# ============================================================================
# Status Commands
# ============================================================================


@app.command()
def status():
    """Show nanobot-cli status."""
    import time as _time

    from nanobot_cli.config.loader import get_config_path, load_config

    config_path = get_config_path()
    config = load_config()
    workspace = config.workspace_path

    console.print(f"{__logo__} nanobot-cli Status\n")

    config_mark = "[green]\u2713[/green]" if config_path.exists() else "[red]\u2717[/red]"
    workspace_mark = "[green]\u2713[/green]" if workspace.exists() else "[red]\u2717[/red]"
    console.print(f"Config: {config_path} {config_mark}")
    console.print(f"Workspace: {workspace} {workspace_mark}")

    if config_path.exists():
        from nanobot_cli.providers.registry import PROVIDERS

        model = config.agents.defaults.model
        console.print(f"Model: {model}")

        # Check API keys from registry
        for spec in PROVIDERS:
            p = getattr(config.providers, spec.name, None)
            if p is None:
                continue
            if spec.is_oauth:
                console.print(f"{spec.label}: [green]\u2713 (OAuth)[/green]")
            elif spec.is_local:
                if p.api_base:
                    console.print(f"{spec.label}: [green]\u2713 {p.api_base}[/green]")
                else:
                    console.print(f"{spec.label}: [dim]not set[/dim]")
            else:
                has_key = bool(p.api_key)
                key_mark = "[green]\u2713[/green]" if has_key else "[dim]not set[/dim]"
                console.print(f"{spec.label}: {key_mark}")

        # Connectivity check: send a minimal request to the configured model
        console.print()
        console.print(f"[dim]Checking model connectivity...[/dim]")
        try:
            provider = _make_provider(config)
        except (SystemExit, Exception) as e:
            console.print(f"  Model: [red]\u2717 Cannot create provider: {e}[/red]")
            return

        async def _check():
            return await provider.chat(
                messages=[{"role": "user", "content": "hi"}],
                model=model,
                max_tokens=16,
                temperature=0,
            )

        t0 = _time.monotonic()
        try:
            resp = asyncio.run(_check())
            elapsed_ms = int((_time.monotonic() - t0) * 1000)
        except Exception as e:
            elapsed_ms = int((_time.monotonic() - t0) * 1000)
            console.print(f"  Model: [red]\u2717 {type(e).__name__}: {e}[/red]  ({elapsed_ms}ms)")
            return

        # "stop" and "length" both indicate the model responded successfully.
        # "error" with a max_tokens/output-limit message is also a success
        # (the model ran, it just hit the token cap).
        _TOKEN_LIMIT_HINTS = ("max_tokens", "max_completion_tokens", "output limit", "model output limit")
        err_text = (resp.content or "").lower()
        is_token_limit_err = resp.finish_reason == "error" and any(h in err_text for h in _TOKEN_LIMIT_HINTS)

        if resp.finish_reason in ("stop", "length") or is_token_limit_err:
            console.print(f"  Model: [green]\u2713 connected[/green]  ({elapsed_ms}ms)")
        elif resp.finish_reason == "error":
            console.print(f"  Model: [red]\u2717 {(resp.content or 'unknown error')[:200]}[/red]  ({elapsed_ms}ms)")
        else:
            console.print(f"  Model: [green]\u2713 connected[/green] (finish_reason={resp.finish_reason})  ({elapsed_ms}ms)")


# ============================================================================
# OAuth Login
# ============================================================================

provider_app = typer.Typer(help="Manage providers")
app.add_typer(provider_app, name="provider")


_LOGIN_HANDLERS: dict[str, Any] = {}  # F35: proper type (was lowercase callable)


def _register_login(name: str):
    def decorator(fn):
        _LOGIN_HANDLERS[name] = fn
        return fn
    return decorator


@provider_app.command("login")
def provider_login(
    provider: str = typer.Argument(..., help="OAuth provider (e.g. 'openai-codex', 'github-copilot')"),
):
    """Authenticate with an OAuth provider."""
    from nanobot_cli.providers.registry import PROVIDERS

    key = provider.replace("-", "_")
    spec = next((s for s in PROVIDERS if s.name == key and s.is_oauth), None)
    if not spec:
        names = ", ".join(s.name.replace("_", "-") for s in PROVIDERS if s.is_oauth)
        console.print(f"[red]Unknown OAuth provider: {provider}[/red]  Supported: {names}")
        raise typer.Exit(1)

    handler = _LOGIN_HANDLERS.get(spec.name)
    if not handler:
        console.print(f"[red]Login not implemented for {spec.label}[/red]")
        raise typer.Exit(1)

    console.print(f"{__logo__} OAuth Login - {spec.label}\n")
    handler()


@_register_login("openai_codex")
def _login_openai_codex() -> None:
    try:
        from oauth_cli_kit import get_token, login_oauth_interactive
        token = None
        try:
            token = get_token()
        except Exception:
            pass
        if not (token and token.access):
            console.print("[cyan]Starting interactive OAuth login...[/cyan]\n")
            token = login_oauth_interactive(
                print_fn=lambda s: console.print(s),
                prompt_fn=lambda s: typer.prompt(s),
            )
        if not (token and token.access):
            console.print("[red]\u2717 Authentication failed[/red]")
            raise typer.Exit(1)
        console.print(f"[green]\u2713 Authenticated with OpenAI Codex[/green]  [dim]{token.account_id}[/dim]")
    except ImportError:
        console.print("[red]oauth_cli_kit not installed. Run: pip install oauth-cli-kit[/red]")
        raise typer.Exit(1)


@_register_login("github_copilot")
def _login_github_copilot() -> None:
    import asyncio

    from openai import AsyncOpenAI

    console.print("[cyan]Starting GitHub Copilot device flow...[/cyan]\n")

    async def _trigger():
        client = AsyncOpenAI(
            api_key="dummy",
            base_url="https://api.githubcopilot.com",
        )
        await client.chat.completions.create(
            model="gpt-4o",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=1,
        )

    try:
        asyncio.run(_trigger())
        console.print("[green]\u2713 Authenticated with GitHub Copilot[/green]")
    except Exception as e:
        console.print(f"[red]Authentication error: {e}[/red]")
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
