# nanobot-cli

A lightweight personal AI agent framework for the command line.

nanobot-cli is a stripped-down, CLI-focused fork of [nanobot](https://github.com/HKUDS/nanobot), removing all messaging platform adapters (Telegram, Discord, Slack, WeChat, etc.) and server/gateway components. What remains is a clean, powerful AI agent that you interact with directly in your terminal.

## Features

- **Interactive CLI agent** with streaming output, markdown rendering, and command history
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

## Configuration

Configuration is stored at `~/.nanobot/config.json`. Key settings:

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

Environment variables with `NANOBOT_` prefix override config values (e.g., `NANOBOT_PROVIDERS__ANTHROPIC__API_KEY`).

## Architecture

```
nanobot_cli/
  agent/         # Core agent loop, context builder, memory, tools
  bus/           # Internal message bus (async queue)
  cli/           # CLI interface (Typer + prompt_toolkit)
  command/       # Slash command routing (/stop, /new, /help, /status)
  config/        # Pydantic configuration schema & loader
  cron/          # Scheduled task service
  providers/     # LLM provider implementations (Anthropic, OpenAI-compat, Azure)
  security/      # URL validation utilities
  session/       # Conversation history (JSONL persistence)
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

Custom skills can be added to `~/.nanobot/workspace/skills/`.

## Requirements

- Python >= 3.11
- An API key for at least one LLM provider

## License

MIT
