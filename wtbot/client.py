#!/usr/bin/env python3
"""
wtbot API 交互式终端客户端

连接到 wtbot serve 模式的 REST API，提供流式聊天、session 管理等功能。

用法:
    python wtbotent.py                        # 默认连接 http://127.0.0.1:8000
    python wtbotent.py --url http://host:8321  # 自定义地址
    python wtbotent.py --session my-session    # 恢复已有 session
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

# Force UTF-8 on Windows to avoid emoji encoding errors
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import InMemoryHistory
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

LOGO = "\U0001f408"  # 🐈
VERSION = "0.1.0"

console = Console()

# ---------------------------------------------------------------------------
# API Client
# ---------------------------------------------------------------------------


class WtbotApiClient:
    """Thin wrapper around the wtbot REST API."""

    def __init__(self, base_url: str, timeout: float = 300.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    # -- Health ---------------------------------------------------------------

    def health(self) -> dict:
        with httpx.Client(timeout=5.0) as c:
            r = c.get(f"{self.base_url}/health")
            r.raise_for_status()
            return r.json()

    # -- Chat (sync) ----------------------------------------------------------

    def chat(self, message: str, session_id: str, channel: str = "api") -> dict:
        with httpx.Client(timeout=self.timeout) as c:
            r = c.post(
                f"{self.base_url}/chat",
                json={"message": message, "session_id": session_id, "channel": channel},
            )
            r.raise_for_status()
            return r.json()

    # -- Chat (stream) --------------------------------------------------------

    def chat_stream(self, message: str, session_id: str, channel: str = "api"):
        """Generator yielding SSE event dicts from /chat/stream."""
        with httpx.Client(timeout=httpx.Timeout(self.timeout, connect=10.0)) as c:
            with c.stream(
                "POST",
                f"{self.base_url}/chat/stream",
                json={"message": message, "session_id": session_id, "channel": channel},
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    line = line.strip()
                    if line.startswith("data: "):
                        yield json.loads(line[6:])

    # -- Sessions -------------------------------------------------------------

    def list_sessions(self) -> list[dict]:
        with httpx.Client(timeout=10.0) as c:
            r = c.get(f"{self.base_url}/sessions")
            r.raise_for_status()
            return r.json()

    def delete_session(self, session_id: str, channel: str = "api") -> dict:
        with httpx.Client(timeout=10.0) as c:
            r = c.delete(
                f"{self.base_url}/sessions/{session_id}",
                params={"channel": channel},
            )
            r.raise_for_status()
            return r.json()


# ---------------------------------------------------------------------------
# Streaming Renderer
# ---------------------------------------------------------------------------


class ClientStreamRenderer:
    """Render streamed SSE events to terminal using Rich Live + Markdown."""

    def __init__(self, render_markdown: bool = True):
        self._md = render_markdown
        self._buf = ""
        self._live: Live | None = None
        self._last_render = 0.0

    def _renderable(self):
        if self._md and self._buf.strip():
            return Markdown(self._buf)
        return Text(self._buf or "")

    def on_event(self, event: dict) -> str | None:
        """Process one SSE event. Returns final response on 'done', error string on 'error'."""
        etype = event.get("type")

        if etype == "delta":
            self._buf += event.get("content", "")
            self._ensure_live()
            self._refresh()

        elif etype == "progress":
            # Temporarily stop live to print progress inline
            if self._live:
                self._live.stop()
            console.print(f"  [dim]\u21b3 {event.get('content', '')}[/dim]")
            if self._live:
                self._live.start()

        elif etype == "stream_end":
            self._flush()

        elif etype == "done":
            self._stop()
            usage = event.get("usage") or {}
            elapsed_ms = event.get("elapsed_ms") or 0
            parts: list[str] = []
            if usage:
                inp = usage.get("input_tokens", usage.get("prompt_tokens", 0))
                out = usage.get("output_tokens", usage.get("completion_tokens", 0))
                if inp or out:
                    parts.append(f"tokens: {inp} in / {out} out")
            if elapsed_ms:
                parts.append(f"⏱ {_format_elapsed(elapsed_ms)}")
            if parts:
                console.print(f"[dim]{' · '.join(parts)}[/dim]")
            return event.get("response", "")

        elif etype == "error":
            self._stop()
            return f"__ERROR__:{event.get('error', 'Unknown error')}"

        return None

    def _ensure_live(self):
        if self._live is None:
            console.print()
            console.print(f"[cyan]{LOGO} wtbot[/cyan]")
            self._live = Live(
                self._renderable(),
                console=console,
                auto_refresh=False,
            )
            self._live.start()

    def _refresh(self):
        now = time.monotonic()
        if self._live and (now - self._last_render > 0.05 or "\n" in self._buf[-10:]):
            self._live.update(self._renderable())
            self._live.refresh()
            self._last_render = now

    def _flush(self):
        """Final render of current buffer."""
        if self._live:
            self._live.update(self._renderable())
            self._live.refresh()

    def _stop(self):
        if self._live:
            self._live.update(self._renderable())
            self._live.refresh()
            self._live.stop()
            self._live = None
        console.print()


# ---------------------------------------------------------------------------
# Slash Commands
# ---------------------------------------------------------------------------

HELP_TEXT = """\
[bold cyan]Available commands[/bold cyan]

  [green]/help[/green]            Show this help message
  [green]/new[/green]             Start a new session
  [green]/sessions[/green]        List all sessions
  [green]/switch[/green] [dim]<id>[/dim]    Switch to an existing session
  [green]/delete[/green] [dim]<id>[/dim]    Delete a session
  [green]/status[/green]          Show connection & session status
  [green]/clear[/green]           Clear the terminal screen
  [green]/markdown[/green]        Toggle markdown rendering on/off
  [green]/exit[/green]            Quit the client
"""


def handle_command(
    cmd: str,
    api: WtbotApiClient,
    state: dict,
) -> bool:
    """Handle a slash command. Returns True to continue loop, False to exit."""
    parts = cmd.strip().split(maxsplit=1)
    command = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if command in ("/exit", "/quit"):
        console.print("[dim]Goodbye![/dim]")
        return False

    elif command == "/help":
        console.print(HELP_TEXT)

    elif command == "/new":
        import uuid
        state["session_id"] = str(uuid.uuid4())[:12]
        console.print(f"[green]\u2713[/green] New session: [cyan]{state['session_id']}[/cyan]")

    elif command == "/sessions":
        _show_sessions(api)

    elif command == "/switch":
        if not arg:
            console.print("[red]Usage: /switch <session_id>[/red]")
        else:
            state["session_id"] = arg
            console.print(f"[green]\u2713[/green] Switched to session: [cyan]{arg}[/cyan]")

    elif command == "/delete":
        if not arg:
            console.print("[red]Usage: /delete <session_id>[/red]")
        else:
            _delete_session(api, arg)

    elif command == "/status":
        _show_status(api, state)

    elif command == "/clear":
        console.clear()

    elif command == "/markdown":
        state["markdown"] = not state.get("markdown", True)
        status = "on" if state["markdown"] else "off"
        console.print(f"[green]\u2713[/green] Markdown rendering: [cyan]{status}[/cyan]")

    else:
        console.print(f"[red]Unknown command:[/red] {command}  (type [green]/help[/green] for help)")

    return True


def _show_sessions(api: WtbotApiClient):
    try:
        sessions = api.list_sessions()
    except Exception as e:
        console.print(f"[red]Error fetching sessions:[/red] {e}")
        return

    if not sessions:
        console.print("[dim]No active sessions[/dim]")
        return

    table = Table(title="Sessions", border_style="dim")
    table.add_column("Session ID", style="cyan")
    table.add_column("Messages", justify="right")
    table.add_column("Updated", style="dim")
    for s in sessions:
        table.add_row(s["session_id"], str(s["messages"]), s["updated_at"][:19])
    console.print(table)


def _delete_session(api: WtbotApiClient, session_id: str):
    try:
        api.delete_session(session_id)
        console.print(f"[green]\u2713[/green] Session [cyan]{session_id}[/cyan] cleared")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            console.print(f"[yellow]Session '{session_id}' not found or already empty[/yellow]")
        else:
            console.print(f"[red]Error:[/red] {e}")
    except Exception as e:
        console.print(f"[red]Error:[/red] {e}")


def _show_status(api: WtbotApiClient, state: dict):
    try:
        health = api.health()
        server_status = f"[green]\u2713 Connected[/green] (v{health['version']})"
    except Exception:
        server_status = "[red]\u2717 Unreachable[/red]"

    table = Table(show_header=False, border_style="dim", pad_edge=False)
    table.add_column("Key", style="dim")
    table.add_column("Value")
    table.add_row("Server", state["base_url"])
    table.add_row("Status", server_status)
    table.add_row("Session", f"[cyan]{state['session_id']}[/cyan]")
    table.add_row("Markdown", "[green]on[/green]" if state.get("markdown", True) else "[yellow]off[/yellow]")
    console.print(Panel(table, title="Client Status", border_style="blue"))


# ---------------------------------------------------------------------------
# Main Loop
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(description="wtbot API terminal client")
    parser.add_argument(
        "--url", default="http://127.0.0.1:8000",
        help="Base URL of the wtbot serve API (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--session", "-s", default=None,
        help="Session ID to use (default: auto-generated)",
    )
    parser.add_argument(
        "--no-stream", action="store_true",
        help="Use synchronous /chat endpoint instead of streaming",
    )
    parser.add_argument(
        "--no-markdown", action="store_true",
        help="Disable markdown rendering",
    )
    args = parser.parse_args()

    import uuid
    api = WtbotApiClient(args.url)
    state = {
        "base_url": args.url,
        "session_id": args.session or str(uuid.uuid4())[:12],
        "markdown": not args.no_markdown,
        "stream": not args.no_stream,
    }

    # -- Check server connectivity --
    try:
        health = api.health()
        server_version = health["version"]
    except Exception:
        console.print(f"[red]\u2717 Cannot connect to {args.url}[/red]")
        console.print("[dim]Make sure wtbot serve is running.[/dim]")
        sys.exit(1)

    # -- Welcome banner --
    console.print()
    console.print(Panel.fit(
        f"[bold cyan]{LOGO} wtbot client[/bold cyan]  v{VERSION}\n"
        f"[dim]Server: {args.url} (v{server_version})[/dim]\n"
        f"[dim]Session: {state['session_id']}[/dim]\n"
        f"[dim]Type [green]/help[/green] for commands, [green]/exit[/green] to quit[/dim]",
        border_style="cyan",
    ))
    console.print()

    # -- Input method: prompt_toolkit for TTY, fallback for piped input --
    is_tty = sys.stdin.isatty()

    if is_tty:
        prompt_session: PromptSession = PromptSession(
            history=InMemoryHistory(),
            enable_open_in_editor=False,
            multiline=False,
        )

    def _read_input() -> str | None:
        """Read one line of user input. Returns None on EOF/interrupt."""
        try:
            if is_tty:
                return prompt_session.prompt(HTML("<b fg='ansiblue'>You:</b> "))
            else:
                line = input("You: ")
                return line
        except (EOFError, KeyboardInterrupt):
            return None

    # -- Main loop --
    while True:
        user_input = _read_input()
        if user_input is None:
            console.print("\n[dim]Goodbye![/dim]")
            break

        user_input = user_input.strip()
        if not user_input:
            continue

        # Exit shortcuts
        if user_input.lower() in {"exit", "quit", ":q"}:
            console.print("[dim]Goodbye![/dim]")
            break

        # Slash commands
        if user_input.startswith("/"):
            if not handle_command(user_input, api, state):
                break
            continue

        # -- Send message to API --
        try:
            if state["stream"]:
                _send_stream(api, user_input, state)
            else:
                _send_sync(api, user_input, state)
        except httpx.ConnectError:
            console.print("[red]\u2717 Lost connection to server[/red]")
        except httpx.HTTPStatusError as e:
            console.print(f"[red]HTTP Error {e.response.status_code}:[/red] {e.response.text[:200]}")
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrupted[/yellow]")
        except Exception as e:
            console.print(f"[red]Error:[/red] {e}")


def _send_stream(api: WtbotApiClient, message: str, state: dict):
    """Send message via streaming endpoint and render with Live."""
    renderer = ClientStreamRenderer(render_markdown=state.get("markdown", True))
    with console.status("[dim]wtbot is thinking...[/dim]", spinner="dots"):
        # Get the first event to stop spinner
        events = api.chat_stream(message, state["session_id"])
        first_event = next(events, None)

    if first_event is None:
        console.print("[dim]No response[/dim]")
        return

    # Process first event
    result = renderer.on_event(first_event)

    # Process remaining events
    if result is None:
        for event in events:
            result = renderer.on_event(event)
            if result is not None:
                break

    if result and result.startswith("__ERROR__:"):
        console.print(f"[red]Error:[/red] {result[10:]}")


def _send_sync(api: WtbotApiClient, message: str, state: dict):
    """Send message via sync endpoint."""
    with console.status("[dim]wtbot is thinking...[/dim]", spinner="dots"):
        data = api.chat(message, state["session_id"])

    content = data.get("response", "")
    if not content:
        console.print("[dim]No response[/dim]")
        return

    console.print()
    console.print(f"[cyan]{LOGO} wtbot[/cyan]")
    if state.get("markdown", True):
        console.print(Markdown(content))
    else:
        console.print(content)
    console.print()

    usage = data.get("usage", {})
    elapsed_ms = data.get("elapsed_ms", 0)
    parts: list[str] = []
    if usage:
        inp = usage.get("input_tokens", usage.get("prompt_tokens", 0))
        out = usage.get("output_tokens", usage.get("completion_tokens", 0))
        if inp or out:
            parts.append(f"tokens: {inp} in / {out} out")
    if elapsed_ms:
        parts.append(f"⏱ {_format_elapsed(elapsed_ms)}")
    if parts:
        console.print(f"[dim]{' · '.join(parts)}[/dim]")


def _format_elapsed(ms: int) -> str:
    """Human-readable elapsed time."""
    if ms < 1000:
        return f"{ms}ms"
    s = ms / 1000.0
    if s < 60:
        return f"{s:.2f}s" if s < 10 else f"{s:.1f}s"
    m = int(s // 60)
    rem = round(s - m * 60)
    return f"{m}m{rem:02d}s"


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    main()
