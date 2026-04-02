# nanobot-cli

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
- **MCP support** — connect to any Model Context Protocol server (stdio or HTTP)
- **Subagent delegation** — spawn subtasks for parallel agent work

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
| `POST` | `/chat` | Synchronous chat |
| `POST` | `/chat/stream` | Streaming chat (SSE) |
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
data: {"type": "done", "response": "...", "session_id": "...", "usage": {...}}
data: {"type": "error", "error": "..."}
```

### API Authentication

By default the API is open. To require an API key, set `api.api_key` in your config (or the `NANOBOT_CLI_API__API_KEY` environment variable). All endpoints except `/health` will then require the `X-API-Key` header.

```bash
nanobot-cli serve  # key checked against config api.api_key
```

### CORS

The API defaults to localhost-only CORS origins (`http://localhost:*`, `http://127.0.0.1:*`). Add remote frontends via `api.allowed_origins` in config.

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
    "api_key": "",
    "allowed_origins": [
      "http://localhost:8000",
      "http://127.0.0.1:8000"
    ]
  }
}
```

**`api.api_key`** — Shared secret required in the `X-API-Key` request header. Leave empty to disable authentication (default).

**`api.allowed_origins`** — CORS allowed origins list. Defaults to common localhost ports. Add your frontend origin if it differs.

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
  providers/     LLM providers (Anthropic, OpenAI-compat, Azure, Codex)
  security/      URL validation utilities
  session/       Conversation history (JSONL persistence)
  static/        Web UI (single-file HTML)
  skills/        Built-in agent skills
  templates/     Default workspace templates
  utils/         Helpers (token estimation, text processing)
```

## Requirements

- Python >= 3.11
- An API key for at least one LLM provider

## License

MIT
