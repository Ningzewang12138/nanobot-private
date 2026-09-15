<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./images/readme-cover-dark.svg">
  <img alt="nanobot README cover" src="./images/readme-cover-light.svg">
</picture>

# nanobot

🐈 **nanobot** is a lightweight, self-hosted personal AI agent runtime written in Python, with a React/TypeScript WebUI. This is a **local, stripped-down build**: it talks to you through exactly two surfaces — the **terminal** and the **browser WebUI** — with no third-party chat-platform integrations (no Telegram, Discord, Slack, WhatsApp, Feishu, WeChat, etc.) and no channel plugin system. Everything else — tools, long-term memory, MCP integrations, model routing, multi-agent delegation, scheduled automation, and an OpenAI-compatible API — is unchanged from upstream.

> This fork is derived from [HKUDS/nanobot](https://github.com/HKUDS/nanobot). If you want the full multi-channel project, its community links, and official releases, go there instead — this README documents the local build in this repository.

## What it can do

- run in a terminal client or a browser WebUI, sharing the same sessions and local gateway
- use tools such as files, shell, web search, web fetch, MCP, cron, image generation, and subagents
- keep session history and long-term memory through Dream
- run long-horizon goals and scheduled automations
- expose a Python SDK and an OpenAI-compatible API for local integrations
- run as a long-running local agent gateway (foreground, background, or as an OS service)

## Install

Prerequisites: Python 3.11+. [Bun](https://bun.sh/) is only needed if you plan to rebuild the WebUI frontend.

```bash
git clone <this-repo-url>
cd nanobot
python -m venv .venv
source .venv/bin/activate   # .venv\Scripts\Activate.ps1 on Windows
python -m pip install -e .
```

Verify the install:

```bash
nanobot --version
```

`nanobot webui` rebuilds stale frontend assets automatically from `webui/` when needed; a bundled build already ships under `nanobot/web/dist/`.

## Quick Start

**Open nanobot in your browser**

```bash
nanobot webui
```

Creates the config and workspace if needed, enables the local WebSocket transport, starts (or joins) the shared local gateway, and opens `http://127.0.0.1:8765`. Binds to localhost by default.

1. Open **Settings → Models** and choose a provider, credential, and model.
2. Start a new topic and send `Hello!` to verify the connection.
3. Before project work, choose the intended workspace and access mode from the composer.

**Work entirely in the terminal**

```bash
nanobot
```

Opens the native terminal client with the launch directory as its workspace. It shares saved conversations and the local gateway with the WebUI.

- Type `/` to discover commands, `/sessions` to switch conversations, or `@` to mention an app, MCP server, or saved session.
- Press `Enter` to send. While nanobot is working, `Enter` sends now and `Tab` sends after the current response. `Shift+Enter` adds a newline (`Ctrl+J` in terminals that can't distinguish modified Enter keys).

For one request and an immediate exit:

```bash
nanobot -m "Hello!"
```

**Keep nanobot running after you close the terminal**

```bash
nanobot gateway --background
nanobot gateway status
nanobot gateway logs
nanobot gateway restart
nanobot gateway stop
```

This promotes the shared gateway to persistent background mode, keeping the WebUI transport and automations running after every local terminal and WebUI launcher exits.

**Gateway-first workflow**

```bash
nanobot gateway
```

Runs the same gateway in the current terminal without opening a browser. Useful for long-lived service operation; see [Deployment](./docs/deployment.md) for Docker, Docker Compose, systemd, and macOS LaunchAgent setups.

See the [CLI reference](./docs/cli-reference.md) for session branching, diffs, history, shortcuts, gateway lifecycle, and more.

## WebUI

The WebUI ships inside the Python package with no separate frontend build required. It is the browser workbench for persistent topics, temporary chats, visible agent activity, workspace controls, Apps, Skills, Automations, and settings.

<p align="center">
  <img src="images/nanobot_webui.png" alt="nanobot webui preview" width="900">
</p>

Use it to:

- keep separate topics for different tasks and projects;
- use temporary chats when a conversation should not be saved to history or memory;
- inspect reasoning, tool calls, file edits, diffs, command output, and generated artifacts;
- switch models and workspaces without leaving the conversation;
- configure providers, connect Apps, discover Skills, and manage Automations from one place.

See the [WebUI guide](./docs/webui.md) for LAN access, background operation, workspace controls, and the full feature tour. Working on the frontend itself? See [`webui/README.md`](./webui/README.md).

## Architecture

nanobot centers everything around a small agent loop: messages come in from the terminal or the WebUI's WebSocket transport, the LLM decides when tools are needed, and memory or skills are pulled in only as context instead of becoming a heavy orchestration layer.

```
Terminal / WebUI ──▶ MessageBus (InboundMessage) ──▶ AgentLoop ──▶ AgentRunner ──▶ LLM Provider
                                                          │                          │
                                                          ▼                          ▼
                                                       Tools ◀──── Context ──── Memory / Skills
                                                          │
                                                          ▼
                                          MessageBus (OutboundMessage) ──▶ Terminal / WebUI
```

See [Architecture](./docs/architecture.md) for the source-level map.

## Configuration

Config lives at `~/.nanobot/config.json` (or wherever `--config` points). See [Configuration](./docs/configuration.md) for the full reference, including providers, local transport settings, security, and the WebSocket transport under `channels.websocket`.

- Choose a provider/model: [Providers and Models](./docs/providers.md)
- Copy provider setup recipes: [Provider Cookbook](./docs/provider-cookbook.md)
- Want web search, MCP, or security settings? See [Configuration](./docs/configuration.md)
- Run locally? See [Ollama](./docs/providers.md#ollama) and [vLLM or another local OpenAI-compatible server](./docs/providers.md#vllm-or-other-local-openai-compatible-server)

## Docs

Browse [`docs/README.md`](./docs/README.md) for the full documentation index.

- Task-oriented guides: [Guides](./docs/guides/README.md)
- Start from zero: [Install and Quick Start](./docs/quick-start.md)
- Understand the runtime model: [Concepts](./docs/concepts.md)
- Read the source-level map: [Architecture](./docs/architecture.md)
- Debug setup and runtime failures: [Troubleshooting](./docs/troubleshooting.md)
- Schedule or trigger agent work: [Automations](./docs/automations.md)
- Configure providers, web search, MCP, and runtime behavior: [Configuration](./docs/configuration.md)
- Integrate with local tools and automations: [OpenAI-Compatible API](./docs/openai-api.md) · [Python SDK](./docs/python-sdk.md)
- Run nanobot with Docker or as a Linux/macOS service: [Deployment](./docs/deployment.md)

## Development

See [`CONTRIBUTING.md`](./CONTRIBUTING.md) and [`AGENTS.md`](./AGENTS.md) for the codebase map, development commands, and code style used in this repository.

## License

MIT — see [`LICENSE`](./LICENSE). Based on [HKUDS/nanobot](https://github.com/HKUDS/nanobot), Copyright (c) 2025-present Xubin Ren and the nanobot contributors.
