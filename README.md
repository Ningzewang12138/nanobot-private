# nanobot-cli

English | [中文](README_zh.md)

A lightweight personal AI agent framework for the command line.

nanobot-cli is a stripped-down, CLI-focused fork of [nanobot](https://github.com/HKUDS/nanobot), removing all messaging platform adapters (Telegram, Discord, Slack, WeChat, etc.) and server/gateway components. What remains is a clean, powerful AI agent you interact with directly in your terminal — or through a REST API and Web UI.

## Features

- **Interactive CLI agent** with streaming output, Markdown rendering, and command history
- **REST API server** with synchronous and streaming (SSE) endpoints
- **Web UI** — dark-themed browser chat interface, zero build step required
- **Terminal chat client** — standalone Rich-based client for the REST API
- **25+ LLM providers** — Anthropic, OpenAI, DeepSeek, Ollama, Gemini, Groq, and more
- **Tool system** — file I/O, shell execution, web search/fetch, MCP servers, cron scheduling
- **Memory & context** — long-term memory consolidation, session history, skill injection
- **MCP support** — connect to any Model Context Protocol server (stdio or HTTP), with dynamic reload
- **Response timing** — elapsed time displayed after every response in all modes
- **Subagent delegation** — spawn subtasks for parallel agent work
- **Smart auto-continuation** — automatically continues when max tool iterations are reached, with configurable timeout
- **Context overflow recovery** — mid-run compaction and automatic retry when context window limits are hit
- **Robust error recovery** — graceful handling of API errors, output truncation, and MCP connection failures

## Quick Start

```bash
# Install
pip install -e .

# Setup (interactive wizard)
nanobot-cli onboard --wizard

# Chat
nanobot-cli agent
```

## CLI Commands

```bash
nanobot-cli agent                      # Interactive chat
nanobot-cli agent -m "Hello"           # Single message
nanobot-cli serve                      # Start REST API + Web UI
nanobot-cli status                     # Show config and provider status
nanobot-cli onboard                    # Initialize config and workspace
nanobot-cli provider login <name>      # OAuth login for a provider
```

## Serve Mode (REST API + Web UI)

Start the server to access the agent via HTTP and browser:

```bash
nanobot-cli serve                              # Default: port 8000
nanobot-cli serve --host 127.0.0.1 --port 8321 # Custom host/port
nanobot-cli serve --logs                       # Enable debug logs
```

Once running:

| URL | Description |
|-----|-------------|
| `http://host:port/ui` | Web UI (chat interface) |
| `http://host:port/docs` | Interactive API docs (Swagger) |

### API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health check (status + version) |
| `POST` | `/chat` | Synchronous chat (includes `elapsed_ms`) |
| `POST` | `/chat/stream` | Streaming chat (SSE, includes `elapsed_ms` in `done` event) |
| `GET` | `/mcp/servers` | List connected MCP servers and tools |
| `POST` | `/mcp/reload` | Reload MCP servers from config |
| `GET` | `/sessions` | List sessions |
| `GET` | `/sessions/{id}/messages?channel=api` | Fetch message history for a session |
| `DELETE` | `/sessions/{id}?channel=api` | Delete a session |

### Chat Request

```json
{
  "message": "Hello",
  "session_id": "my-session",
  "channel": "api",
  "chat_id": "default"
}
```

Only `message` is required. `session_id` is auto-generated if omitted; reuse it to continue a conversation.

### SSE Stream Events

```
data: {"type": "delta", "content": "..."}
data: {"type": "progress", "content": "Searching..."}
data: {"type": "stream_end"}
data: {"type": "done", "response": "...", "session_id": "...", "usage": {...}, "elapsed_ms": 1234}
data: {"type": "error", "error": "..."}
```

### API Authentication

By default the API is open (no key required). To require an API key, set `api.apiKey` in your config file or the `NANOBOT_CLI_API__API_KEY` environment variable. All endpoints except `GET /health` will then require the `X-API-Key` request header.

```bash
# Set key in config
# "api": { "apiKey": "your-secret-key" }

# Or via environment variable
NANOBOT_CLI_API__API_KEY=your-secret-key nanobot-cli serve
```

### CORS

The API defaults to localhost-only CORS origins. Override via `api.allowedOrigins` in config to add remote frontends:

```json
"api": {
  "allowedOrigins": [
    "http://localhost:3000",
    "https://your-frontend.example.com"
  ]
}
```

### Dynamic MCP Server Management

MCP server connections can be updated at runtime without restarting. Edit your config file, then reload:

```bash
# Interactive mode — use the /mcp slash command
/mcp              # List connected servers and tools
/mcp reload       # Reload from config (reconnects all servers)

# API mode — use the REST endpoints
curl http://127.0.0.1:8200/mcp/servers                     # List servers
curl -X POST http://127.0.0.1:8200/mcp/reload              # Reload from config
```

### Response Timing

Every response includes elapsed time:

- **CLI** (single-message and interactive): displayed as `(3.2s)` after each response
- **REST API**: `elapsed_ms` field in `ChatResponse` and SSE `done` events
- Timing covers the full processing cycle: LLM calls, tool execution, and MCP operations

### Concurrency

Each session has its own lock. Requests within the same session are serialized (the agent completes one turn before starting the next); requests from different sessions run fully in parallel. The number of concurrent sessions is bounded by `NANOBOT_CLI_MAX_CONCURRENT_REQUESTS` (default `3`; set to `0` for unlimited).

### curl Examples

```bash
# Health (no auth required)
curl http://127.0.0.1:8000/health

# Sync chat (with optional API key)
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-key" \
  -d '{"message": "Hello", "session_id": "s1"}'

# Streaming chat
curl -N -X POST http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-key" \
  -d '{"message": "Hello", "session_id": "s1"}'
```

## Web UI

The Web UI is a single-file HTML application served at `/ui` with no build step or Node.js required.

- Dark theme, ChatGPT-style layout
- Real-time SSE streaming with Markdown and code highlighting
- Session sidebar (create, switch, delete)
- MCP server management panel (view connected servers, reload from config)
- Connection status indicator
- Token usage display
- Responsive (desktop + mobile)

## Terminal Chat Client

A standalone Rich-based terminal client for the REST API:

```bash
nanobot-client                              # Connect to default server
nanobot-client --url http://host:8321       # Custom server
nanobot-client --session my-session         # Resume session
nanobot-client --no-stream                  # Sync mode
nanobot-client --no-markdown                # Plain text output
```

Client commands: `/new`, `/sessions`, `/switch <id>`, `/delete <id>`, `/status`, `/markdown`, `/clear`, `/help`, `/exit`

## Configuration

Config file: `~/.nanobot-cli/config.json`

```json
{
  "agents": {
    "defaults": {
      "model": "anthropic/claude-sonnet-4-20250514",
      "provider": "auto",
      "maxTokens": 8192,
      "contextWindowTokens": 65536,
      "temperature": 0.1,
      "maxToolIterations": 40,
      "maxAutoContinuations": 0,
      "autoContinuationTimeout": 600,
      "contextCompactThreshold": 0.75,
      "timezone": "UTC"
    }
  },
  "providers": {
    "anthropic": { "apiKey": "sk-ant-..." },
    "openrouter": { "apiKey": "sk-or-..." },
    "deepseek": { "apiKey": "sk-..." },
    "ollama": { "apiBase": "http://localhost:11434/v1" }
  },
  "tools": {
    "web": { "search": { "provider": "brave", "apiKey": "" } },
    "exec": { "enable": true, "timeout": 60 },
    "mcpServers": {}
  },
  "api": {
    "apiKey": "",
    "allowedOrigins": [
      "http://localhost:3000",
      "http://localhost:8000",
      "http://127.0.0.1:8000"
    ]
  }
}
```

**`api.apiKey`** — Shared secret required in the `X-API-Key` request header. Leave empty to disable authentication (default).

**`api.allowedOrigins`** — CORS allowed origins list. Defaults to common localhost ports. Add your frontend origin if it differs.

**`agents.defaults.maxAutoContinuations`** — Maximum number of auto-continuation rounds when the agent hits the tool iteration limit. `0` (default) means unlimited (bounded only by `autoContinuationTimeout`). Set to a positive integer to cap the number of continuation rounds.

**`agents.defaults.autoContinuationTimeout`** — Total time budget (in seconds) for auto-continuation rounds. Default `600` (10 minutes). The agent stops auto-continuing after this elapsed time, even if `maxAutoContinuations` hasn't been reached.

**`agents.defaults.contextCompactThreshold`** — Fraction of the context window that triggers in-loop compaction. Default `0.75`. When estimated tokens exceed this fraction of `contextWindowTokens`, older tool results are automatically compacted to free up space.

Environment variables with `NANOBOT_CLI_` prefix override config values (e.g., `NANOBOT_CLI_PROVIDERS__ANTHROPIC__API_KEY`).

Workspace: `~/.nanobot-cli/workspace/` (sessions, memory, skills)

## Supported LLM Providers

| Category | Providers |
|----------|-----------|
| Standard | Anthropic, OpenAI, DeepSeek, Gemini, Mistral, Groq |
| Gateways | OpenRouter, AiHubMix, SiliconFlow, VolcEngine, BytePlus |
| Chinese | Zhipu (GLM), DashScope (Qwen), Moonshot (Kimi), Step Fun |
| Local | Ollama, vLLM, OpenVINO Model Server |
| OAuth | OpenAI Codex, GitHub Copilot |

Provider is auto-detected from the model name, or can be set explicitly in config.

## Built-in Tools

| Tool | Description |
|------|-------------|
| `read_file` / `write_file` / `edit_file` / `list_dir` | File system operations |
| `exec` | Shell command execution |
| `web_search` / `web_fetch` | Web search and page fetching |
| `cron` | Schedule recurring tasks |
| `message` | Inter-agent messaging |
| `spawn` | Delegate subtasks to subagents |
| MCP tools | Any tools from connected MCP servers |

## Skills

Skills are Markdown files (`SKILL.md`) that teach the agent domain-specific tool usage:

| Skill | Description |
|-------|-------------|
| memory | Long-term memory management |
| cron | Cron job scheduling |
| github | GitHub API via `gh` CLI |
| weather | Weather from wttr.in / Open-Meteo |
| summarize | URL, file, and video summarization |
| clawhub | Search and install skills from ClawHub registry |
| tmux | Remote-control tmux sessions |
| skill-creator | Create new custom skills |

Custom skills: `~/.nanobot-cli/workspace/skills/<name>/SKILL.md`

## Architecture

```
nanobot_cli/
  agent/         Core agent loop, context builder, memory, tools
  api/           REST API server (FastAPI)
  bus/           Internal async message bus
  cli/           CLI commands (Typer + prompt_toolkit)
  client.py      Terminal chat client for the REST API
  command/       Slash command routing (/stop, /new, /help, /status)
  config/        Configuration schema & loader (Pydantic)
  cron/          Scheduled task service
  errors.py      Structured exception hierarchy
  providers/     LLM providers (Anthropic, OpenAI-compat, Azure, Codex)
  security/      URL validation utilities
  session/       Conversation history (JSONL persistence, atomic writes)
  static/        Web UI (single-file HTML)
  skills/        Built-in agent skills
  templates/     Default workspace templates
  utils/         Helpers (token estimation, text processing)
```

### Internal Design

- **Session persistence** uses atomic writes (write-to-temp + rename) to prevent data corruption on crash. Session locks use `WeakValueDictionary` for automatic cleanup.
- **Async I/O** — session and cron file operations are offloaded via `asyncio.to_thread()` to avoid blocking the event loop.
- **System prompt caching** — `ContextBuilder` caches the system prompt and invalidates on file mtime changes, avoiding redundant disk reads per message.
- **Tool factory** — `create_base_tools()` is a shared factory used by both `AgentLoop` and `SubagentManager`, eliminating duplicated tool registration code.
- **Provider factory** — `providers/factory.py` creates LLM providers from config, decoupled from the CLI layer for reuse in tests and API entry points.
- **Provider resolver** — `providers/resolver.py` matches models to provider configs, restoring proper dependency direction (providers depend on config, not vice versa).
- **Error hierarchy** — `errors.py` defines `NanobotError`, `ToolExecutionError`, `ProviderError`, and `ConfigError` for structured error handling.
- **Command facade** — `AgentLoopFacade` protocol exposes only the public interface needed by command handlers, avoiding direct access to private attributes.
- **Token usage accumulation** — `AgentRunner` accumulates prompt/completion tokens across all iterations, not just the last one.
- **Auto-continuation** — when the agent reaches its max tool iterations, the loop automatically compacts context and injects a continuation prompt, bounded by a configurable timeout and round limit.
- **Context overflow recovery** — detects API context-length errors (11 keyword patterns), force-compacts messages preserving tool-call-id correspondence and the original task request, then retries up to 2 times independently of the normal error budget.
- **Output truncation recovery** — detects `finish_reason="length"` and injects continuation prompts to recover partial responses, up to 3 attempts before returning the accumulated content.
- **Round-boundary compaction** — all message-dropping operations cut only at round boundaries (where an assistant message with `tool_calls` begins), preserving the pairing between `role: "assistant"` tool calls and `role: "tool"` results that the API requires. Shared compaction utilities (`agent/compaction.py`) are used by all three compaction call-sites.
- **BaseExceptionGroup safety** — `_dispatch()` and SSE streaming catch `BaseException` (not just `Exception`) because MCP SDK's anyio cancel-scope cleanup can raise `BaseExceptionGroup`, which would otherwise crash the agent loop or hang SSE connections.
- **MCP auto-detection** — the agent loop polls config file mtime every ~5 seconds, comparing all server fields (command, url, args, type, env, headers, tool_timeout, enabled_tools) to trigger automatic hot-reload when MCP configuration changes.
- **SSRF hardening** — IPv4-mapped IPv6 addresses (e.g. `::ffff:127.0.0.1`) are unwrapped and checked against IPv4 blocked networks, preventing bypass via mapped representations.
- **MCP connection failure cleanup** — `_connect_mcp` cleans up partially-registered tools on timeout/failure, preventing orphaned tools that caused confusing errors.
- **MCP status accuracy** — `get_mcp_status` reports `streamableHttp` (matching actual transport) and uses per-server connected inference (`connected and tools > 0`) instead of a single global flag.
- **Fatal tool error session integrity** — tool results are always appended to messages before breaking on fatal error, preventing session corruption from orphaned `tool_calls` without matching `tool` responses.
- **Stream event correctness** — `on_stream_end(resuming=True)` is only called when a retry will actually follow, eliminating spurious double-calls when max errors is reached.
- **Transient error detection precision** — `_TRANSIENT_ERROR_MARKERS` tightened from broad substrings (`"500"`, `"eof"`) to specific phrases (`"status 500"`, `"eof occurred"`, etc.), eliminating false-positive retries that wasted up to 31 seconds.
- **Session save after auto-continuation** — `_save_turn` now uses tracked `turn_new_messages` instead of positional skip offset, preventing silent data loss when auto-continuation compaction shortens the message list.
- **Usage accumulation across continuations** — token usage is now accumulated across all auto-continuation rounds (previously only the last round's usage was kept). Usage is also injected into outbound metadata so API clients receive accurate `usage` data.
- **Length recovery stream cleanup** — `on_stream_end(resuming=True)` is now only called inside the recovery branch (when continuation will actually follow), preventing a spurious double-call when length recoveries are exhausted.
- **Max-iterations stream cleanup** — added `on_stream_end(resuming=False)` in the for-else clause when `max_iterations` is exhausted, ensuring the streaming contract is properly closed.
- **Sync `/chat` error handling** — the synchronous `POST /chat` endpoint now wraps the agent call in `try/except BaseException` and returns a structured 500 error, matching the SSE path's error handling.
- **System message path 4-tuple unpack** — fixed crash when processing subagent results: the system message path was unpacking 3 values from `_run_agent_loop` which now returns 4. Also fixed session save in this path to use `turn_new_messages`.
- **Fatal tool error stream finalization** — added missing `on_stream_end(resuming=False)` in the fatal tool error break path, ensuring streaming clients receive a proper stream-end signal instead of appearing to hang.
- **Runner baseline tracking for context overflow** — added `new_message_start` field to `AgentRunResult` that tracks where new messages begin, reset after any internal context overflow compaction. Prevents silent data loss when in-runner compaction shortens the message list below the caller's `pre_run_len` expectation.

## Security

- **API key auth** — set `api.apiKey` to protect the REST API; unauthenticated access is only safe on loopback interfaces
- **CORS** — defaults to localhost-only; restrict further before exposing the server externally
- **SSRF protection** — web fetch and shell commands perform async DNS resolution to block requests to private/internal addresses
- **Shell guards** — the `exec` tool blocks patterns like `rm -rf`, `dd`, `shutdown`, and path traversal; combine with `tools.restrictToWorkspace: true` for stronger isolation
- **File sandboxing** — set `tools.restrictToWorkspace: true` to confine file operations to the workspace directory
- **SSRF redirect validation fail-closed** — `validate_resolved_url` returns `(False, error)` on DNS failures, empty hostnames, and parse errors, matching the fail-closed behavior of `validate_url_target`
- **SSRF streaming defense** — `_fetch_readability` uses `httpx.stream()` and validates the redirect target before reading the response body, preventing data from reaching internal services
- **API key timing resistance** — API key comparison uses `hmac.compare_digest()` for constant-time comparison, preventing timing side-channel attacks on both REST and WebSocket auth paths

## Requirements

- Python >= 3.11
- An API key for at least one LLM provider

## License

MIT
