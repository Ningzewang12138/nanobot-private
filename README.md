# nanobot-cli

A lightweight personal AI agent framework for the command line.

nanobot-cli is a stripped-down, CLI-focused fork of [nanobot](https://github.com/HKUDS/nanobot), removing all messaging platform adapters (Telegram, Discord, Slack, WeChat, etc.) and server/gateway components. What remains is a clean, powerful AI agent that you interact with directly in your terminal.

## Features

- **Interactive CLI agent** with streaming output, markdown rendering, and command history
- **REST API server** with sync/streaming endpoints, session management, and Swagger docs
- **Terminal chat client** for the REST API — streaming, session management, Markdown rendering
- **Web UI** — browser-based chat interface with dark theme, SSE streaming, and session management
- **25+ LLM providers** including Anthropic, OpenAI, DeepSeek, Ollama, Gemini, Groq, and more
- **Tool system** - file operations, shell execution, web search/fetch, MCP servers, cron scheduling
- **Memory & context** - long-term memory consolidation, session history, skill-based knowledge injection
- **MCP support** - connect to any Model Context Protocol server (stdio or HTTP)
- **Subagent delegation** - spawn subtasks for parallel agent work
- **Interactive onboarding wizard** for easy setup

## Quick Start

### Install

```bash
pip install -e .
```

### Setup

```bash
# Initialize config and workspace
nanobot-cli onboard

# Or use the interactive wizard
nanobot-cli onboard --wizard
```

### Usage

```bash
# Single message mode
nanobot-cli agent -m "What is the capital of France?"

# Interactive chat mode
nanobot-cli agent

# Check status
nanobot-cli status

# OAuth login (for providers that require it)
nanobot-cli provider login openai-codex
```

## REST API Server (Serve Mode)

nanobot-cli includes a built-in REST API server powered by FastAPI, allowing you to interact with the agent over HTTP.

### Starting the Server

```bash
# Start on default port 8000
nanobot-cli serve

# Custom host and port
nanobot-cli serve --host 127.0.0.1 --port 8321

# Enable runtime debug logs
nanobot-cli serve --logs

# Custom workspace or config
nanobot-cli serve -w /path/to/workspace -c /path/to/config.json
```

Once running:
- **Web UI** at `http://<host>:<port>/ui`
- **API docs** at `http://<host>:<port>/docs`

### Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health check — returns status and version |
| `POST` | `/chat` | Synchronous chat — send a message, get a response |
| `POST` | `/chat/stream` | Streaming chat — returns Server-Sent Events (SSE) |
| `GET` | `/sessions` | List all active sessions |
| `DELETE` | `/sessions/{session_id}` | Clear a session's history |

### Examples

**Health check:**

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok","version":"0.1.0"}
```

**Synchronous chat:**

```bash
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Hello", "session_id": "my-session"}'
# {"response":"...","session_id":"my-session","usage":{}}
```

**Streaming chat (SSE):**

```bash
curl -N -X POST http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message": "Hello", "session_id": "my-session"}'
# data: {"type": "delta", "content": "..."}
# data: {"type": "stream_end"}
# data: {"type": "done", "response": "...", "session_id": "...", "usage": {}}
```

**Python client:**

```python
import requests

base = "http://127.0.0.1:8000"

# Synchronous
resp = requests.post(f"{base}/chat", json={"message": "Hello", "session_id": "s1"})
print(resp.json()["response"])

# Streaming
resp = requests.post(f"{base}/chat/stream", json={"message": "Hello"}, stream=True)
for line in resp.iter_lines():
    if line:
        print(line.decode())
```

### Chat Request Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `message` | `string` | *(required)* | The user message |
| `session_id` | `string` | auto-generated | Reuse to continue a conversation |
| `channel` | `string` | `"api"` | Logical channel identifier |
| `chat_id` | `string` | `"default"` | Chat identifier within the channel |

### SSE Event Types

| Type | Description |
|------|-------------|
| `delta` | Incremental text chunk from the LLM |
| `progress` | Tool execution progress update |
| `stream_end` | Current stream segment finished |
| `done` | Final response with `response`, `session_id`, and `usage` |
| `error` | Error message if processing failed |

### Notes

- Requests to the **same session** are serialized; different sessions run in parallel.
- Max concurrency is configurable via the `NANOBOT_CLI_MAX_CONCURRENT_REQUESTS` environment variable (default: 3).
- The server uses Uvicorn as the ASGI server.

## Terminal Chat Client

A standalone interactive terminal client that connects to the REST API server.

### Starting the Client

```bash
# Default — connects to http://127.0.0.1:8000
nanobot-client

# Or run as a Python module
python -m nanobot_cli.client

# Custom server URL
nanobot-client --url http://127.0.0.1:8321

# Resume an existing session
nanobot-client --session my-session

# Disable streaming (use synchronous /chat endpoint)
nanobot-client --no-stream

# Disable markdown rendering
nanobot-client --no-markdown
```

### Client Commands

| Command | Description |
|---------|-------------|
| `/help` | Show help message |
| `/new` | Start a new session |
| `/sessions` | List all active sessions |
| `/switch <id>` | Switch to an existing session |
| `/delete <id>` | Delete a session |
| `/status` | Show connection and session status |
| `/clear` | Clear the terminal screen |
| `/markdown` | Toggle markdown rendering on/off |
| `/exit` | Quit the client |

### Features

- **Streaming output** with Rich Live + Markdown rendering and thinking spinner
- **Session management** — create, list, switch, delete sessions without leaving the chat
- **Sync mode** (`--no-stream`) for environments where SSE is not ideal
- **Token usage display** in sync mode (input/output tokens)
- **Windows compatible** — UTF-8 encoding, TTY/pipe auto-detection
- **Graceful error handling** — connection loss, HTTP errors, keyboard interrupt

## Web UI

A browser-based chat interface served directly by the REST API server. No build step or Node.js required.

### Accessing the Web UI

Start the server and open the URL in your browser:

```bash
nanobot-cli serve --port 8000
# Open http://127.0.0.1:8000/ui in your browser
```

### Features

- **Dark theme** — clean, ChatGPT-style chat interface
- **Real-time streaming** — SSE-based token-by-token rendering
- **Markdown & code highlighting** — rendered via marked.js + highlight.js
- **Session sidebar** — create, switch, and delete sessions
- **Connection status** — health check indicator with auto-polling
- **Thinking indicator** — animated dots while the agent processes
- **Token usage** — displays input/output token counts per response
- **Responsive** — works on desktop and mobile
- **Progress updates** — shows tool execution progress inline

## Configuration

Configuration is stored at `~/.nanobot-cli/config.json`. Key settings:

```json
{
  "agents": {
    "defaults": {
      "model": "anthropic/claude-opus-4-5",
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
    "web": {
      "search": { "provider": "brave", "apiKey": "" }
    },
    "exec": { "enable": true, "timeout": 60 },
    "mcpServers": {}
  }
}
```

Environment variables with `NANOBOT_CLI_` prefix override config values (e.g., `NANOBOT_CLI_PROVIDERS__ANTHROPIC__API_KEY`).

## Architecture

```
nanobot_cli/
  agent/         # Core agent loop, context builder, memory, tools
  api/           # REST API server (FastAPI endpoints)
  bus/           # Internal message bus (async queue)
  cli/           # CLI interface (Typer + prompt_toolkit)
  client.py      # Terminal chat client for the REST API
  command/       # Slash command routing (/stop, /new, /help, /status)
  config/        # Pydantic configuration schema & loader
  cron/          # Scheduled task service
  providers/     # LLM provider implementations (Anthropic, OpenAI-compat, Azure)
  security/      # URL validation utilities
  session/       # Conversation history (JSONL persistence)
  static/        # Web UI (single-file HTML chat client)
  skills/        # Built-in skills (memory, cron, github, weather, etc.)
  templates/     # Default workspace templates
  utils/         # Helpers (token estimation, text processing)
```

## Supported LLM Providers

| Category | Providers |
|----------|-----------|
| **Standard** | Anthropic, OpenAI, DeepSeek, Gemini, Mistral, Groq |
| **Gateways** | OpenRouter, AiHubMix, SiliconFlow, VolcEngine, BytePlus |
| **Chinese** | Zhipu (GLM), DashScope (Qwen), Moonshot (Kimi), Step Fun |
| **Local** | Ollama, vLLM, OpenVINO Model Server |
| **OAuth** | OpenAI Codex, GitHub Copilot |

Provider is auto-detected from the model name, or can be explicitly set in config.

## Built-in Tools

- **read_file / write_file / edit_file / list_dir** - File system operations
- **exec** - Shell command execution
- **web_search / web_fetch** - Web search and page fetching
- **cron** - Schedule recurring tasks
- **message** - Inter-agent messaging
- **spawn** - Delegate subtasks to subagents
- **MCP tools** - Any tools from connected MCP servers

## Skills

Skills are markdown files (`SKILL.md`) that teach the agent how to use tools for specific tasks:

- **memory** - Long-term memory management
- **cron** - Cron job scheduling guidance
- **github** - GitHub API integration
- **weather** - Weather information retrieval
- **summarize** - Content summarization
- **skill-creator** - Create new custom skills

Custom skills can be added to `~/.nanobot-cli/workspace/skills/`.

## Requirements

- Python >= 3.11
- An API key for at least one LLM provider

## License

MIT
