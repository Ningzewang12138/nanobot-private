<p align="center">
  <h1 align="center">nanobot-cli</h1>
  <p align="center">A lightweight personal AI agent framework for the command line.</p>
  <p align="center">
    <a href="#english">English</a> | <a href="#中文">中文</a>
  </p>
</p>

---

<a id="english"></a>

## What is nanobot-cli?

nanobot-cli is a CLI-focused AI agent framework. It is a stripped-down fork of [nanobot](https://github.com/HKUDS/nanobot), removing all messaging platform adapters (Telegram, Discord, Slack, WeChat, etc.) and retaining only the core agent engine. What remains is a clean, extensible AI agent you interact with in your terminal, through a REST API, or via a built-in Web UI.

It is designed for developers who want a personal AI assistant that runs locally, supports 25+ LLM providers, can use tools (file I/O, shell, web, MCP), and doesn't require cloud infrastructure.

## Features

| Category | Description |
|----------|-------------|
| **Interactive CLI** | Streaming output, Markdown rendering, slash commands, command history |
| **REST API** | Synchronous and streaming (SSE) endpoints via FastAPI |
| **Web UI** | Dark-themed browser chat interface, zero build step, served at `/ui` |
| **Terminal Client** | Standalone Rich-based client for the REST API |
| **25+ LLM Providers** | Anthropic, OpenAI, DeepSeek, Gemini, Groq, Ollama, OpenRouter, and more |
| **Tool System** | File I/O, shell execution, web search/fetch, cron scheduling, subagent spawning |
| **MCP Support** | Connect to any Model Context Protocol server (stdio/HTTP), hot-reload |
| **Memory** | Long-term memory consolidation with automatic context compaction |
| **Skills** | Markdown-based skill injection (GitHub, weather, cron, summarize, etc.) |
| **Session Management** | Persistent sessions with JSONL storage, multi-session selection |
| **Auto-Continuation** | Automatically continues when tool iteration limits are reached |
| **Context Recovery** | Mid-run compaction and retry on context window overflow |

## Quick Start

```bash
# Install
pip install -e .

# Setup (interactive wizard)
nanobot-cli onboard --wizard

# Start interactive agent
nanobot-cli agent

# Or start the API server + Web UI
nanobot-cli serve
```

## Usage

### CLI Commands

```bash
nanobot-cli agent                      # Interactive chat (session selection on startup)
nanobot-cli agent -m "Hello"           # Single message mode
nanobot-cli serve                      # Start REST API + Web UI (default port 8000)
nanobot-cli serve --port 8321          # Custom port
nanobot-cli status                     # Show config and provider status
nanobot-cli onboard --wizard           # Initialize config
nanobot-cli provider login <name>      # OAuth login for a provider
```

### Slash Commands (in Agent Mode)

| Command | Description |
|---------|-------------|
| `/new` | Start a new conversation |
| `/stop` | Stop the current task |
| `/status` | Show bot status |
| `/mcp` | List MCP server connections |
| `/mcp reload` | Reload MCP servers from config (non-blocking) |
| `/restart` | Restart the bot |
| `/help` | Show available commands |

Slash commands support auto-completion after typing `/`.

### REST API

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health check |
| `POST` | `/chat` | Synchronous chat |
| `POST` | `/chat/stream` | Streaming chat (SSE) |
| `GET` | `/mcp/servers` | List MCP servers and tools |
| `POST` | `/mcp/reload` | Reload MCP configuration |
| `GET` | `/sessions` | List sessions |
| `GET` | `/sessions/{id}/messages` | Fetch message history |
| `DELETE` | `/sessions/{id}` | Delete a session |

API authentication is optional — set `api.apiKey` in config to enable `X-API-Key` header requirement. Interactive docs available at `/docs` (Swagger).

### Web UI

Visit `http://localhost:8000/ui` after `nanobot-cli serve`. Features:
- Real-time SSE streaming with Markdown rendering
- Session sidebar (create, switch, delete)
- MCP server management panel
- Token usage display, responsive layout

### Terminal Client

```bash
nanobot-client                              # Connect to default server
nanobot-client --url http://host:8321       # Custom server
nanobot-client --session my-session         # Resume session
```

## Built-in Tools

| Tool | Description |
|------|-------------|
| `read_file` / `write_file` / `edit_file` / `list_dir` | File system operations |
| `exec` | Shell command execution (with safety guards) |
| `web_search` | Web search (Brave, DuckDuckGo, Tavily, SearXNG, Jina) |
| `web_fetch` | Fetch and extract content from URLs |
| `cron` | Schedule one-time and recurring tasks |
| `message` | Send messages to chat channels |
| `spawn` | Delegate subtasks to subagents |
| MCP tools | Dynamically loaded from connected MCP servers |

## Built-in Skills

| Skill | Description |
|-------|-------------|
| `memory` | Long-term memory with grep-based recall |
| `cron` | Cron job scheduling guidance |
| `github` | GitHub operations via `gh` CLI |
| `weather` | Weather forecasts (wttr.in / Open-Meteo) |
| `summarize` | URL, file, and video summarization |
| `clawhub` | Search and install skills from ClawHub registry |
| `tmux` | Remote-control tmux sessions |
| `skill-creator` | Create new custom skills |

Custom skills: `~/.nanobot-cli/workspace/skills/<name>/SKILL.md`

## Supported LLM Providers

| Category | Providers |
|----------|-----------|
| **Standard** | Anthropic, OpenAI, DeepSeek, Gemini, Mistral, Groq |
| **Gateways** | OpenRouter, AiHubMix, SiliconFlow, VolcEngine, BytePlus |
| **Chinese** | Zhipu (GLM), DashScope (Qwen), Moonshot (Kimi), Step Fun |
| **Local** | Ollama, vLLM, OpenVINO Model Server |
| **OAuth** | OpenAI Codex, GitHub Copilot |

Provider is auto-detected from model name, or set explicitly in config.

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
      "contextCompactThreshold": 0.75
    }
  },
  "providers": {
    "anthropic": { "apiKey": "sk-ant-..." },
    "openrouter": { "apiKey": "sk-or-..." },
    "ollama": { "apiBase": "http://localhost:11434/v1" }
  },
  "tools": {
    "web": { "search": { "provider": "brave", "apiKey": "" } },
    "exec": { "enable": true, "timeout": 60 },
    "mcpServers": {}
  },
  "api": {
    "apiKey": "",
    "allowedOrigins": ["http://localhost:3000", "http://localhost:8000"]
  }
}
```

Environment variables with `NANOBOT_CLI_` prefix override config values (e.g., `NANOBOT_CLI_PROVIDERS__ANTHROPIC__API_KEY`).

## Project Structure

```
nanobot_cli/                    # ~13,000 lines across 65 Python files
  agent/                        # Core agent engine
    loop.py                     #   Main agent loop, message dispatch, auto-continuation
    runner.py                   #   LLM call loop with tool execution
    context.py                  #   System prompt builder with caching
    memory.py                   #   Long-term memory consolidation
    compaction.py               #   Context window compaction utilities
    subagent.py                 #   Subagent spawning and lifecycle
    skills.py                   #   Skill loading and injection
    hook.py                     #   Agent lifecycle hooks (streaming, progress)
    tools/                      #   Built-in tool implementations
      base.py                   #     Tool base class and factory
      registry.py               #     Tool registration and dispatch
      shell.py                  #     Shell command execution
      filesystem.py             #     File I/O tools
      web.py                    #     Web search and fetch
      message.py                #     Inter-agent messaging
      mcp.py                    #     MCP tool bridge
      cron.py                   #     Cron scheduling tool
      spawn.py                  #     Subagent spawning tool
  api/                          # REST API layer
    server.py                   #   FastAPI server (sync, SSE, WebSocket)
  bus/                          # Internal async message bus
    events.py                   #   Event types
    queue.py                    #   Async queue-based pub/sub
  cli/                          # CLI entry points
    commands.py                 #   Typer commands + prompt_toolkit input
    stream.py                   #   Rich streaming renderer
  client.py                     # Standalone terminal chat client
  command/                      # Slash command system
    builtin.py                  #   Built-in command handlers
    router.py                   #   Command routing (priority + normal dispatch)
  config/                       # Configuration
    schema.py                   #   Pydantic config models
    loader.py                   #   Config loading, migration, onboarding
    paths.py                    #   Path resolution
  cron/                         # Scheduled task service
    service.py                  #   Cron runner with file-backed store
    types.py                    #   Job types
  providers/                    # LLM providers
    base.py                     #   Provider protocol and response types
    factory.py                  #   Provider creation from config
    resolver.py                 #   Model-to-provider matching
    anthropic_provider.py       #   Anthropic (native SDK)
    openai_compat_provider.py   #   OpenAI-compatible (covers 20+ providers)
    transcription.py            #   Speech-to-text provider
  security/                     # Security utilities
    network.py                  #   SSRF protection, URL validation
  session/                      # Session persistence
    manager.py                  #   JSONL session storage with atomic writes
    models.py                   #   Session data model
  skills/                       # Built-in skill definitions (Markdown)
  static/                       # Web UI (single-file HTML)
  templates/                    # Default workspace templates
  utils/                        # Shared utilities
    helpers.py                  #   Token estimation, text processing
    evaluator.py                #   Safe expression evaluator
  errors.py                     # Structured exception hierarchy
```

## Architecture Overview

```
                    +-----------+
                    |  Web UI   |  (static/index.html)
                    +-----+-----+
                          |
  nanobot-cli agent       |  nanobot-cli serve
  (interactive CLI)       |  (REST API)
        |                 |
        v                 v
  +--cli/commands.py--+  +--api/server.py--+
  |  prompt_toolkit   |  |  FastAPI + SSE  |
  |  Rich rendering   |  |  WebSocket      |
  +--------+----------+  +-------+---------+
           |                      |
           +-------+    +---------+
                   |    |
                   v    v
            +--agent/loop.py--+       +--command/router.py--+
            |  AgentLoop      | <---> |  Slash commands      |
            |  Session mgmt   |       |  /new /stop /mcp     |
            |  Auto-continue  |       +---------------------+
            +--------+--------+
                     |
           +---------+---------+
           |                   |
           v                   v
  +--agent/runner.py--+  +--agent/tools/*--+
  |  LLM call loop    |  |  10 built-in    |
  |  Tool dispatch     |  |  + MCP tools    |
  |  Error recovery   |  |  + Skills       |
  +--------+----------+  +--------+--------+
           |                       |
           v                       v
  +--providers/*------+  +--session/manager.py--+
  |  Anthropic        |  |  JSONL persistence    |
  |  OpenAI-compat    |  |  Atomic writes        |
  |  25+ providers    |  |  Memory consolidation |
  +-------------------+  +----------------------+
```

## Security

- **API key auth** — optional `X-API-Key` header for REST API
- **CORS** — defaults to localhost-only; configurable via `api.allowedOrigins`
- **SSRF protection** — DNS resolution check blocks requests to private/internal addresses (including IPv4-mapped IPv6)
- **Shell guards** — blocks dangerous patterns (`rm -rf`, `dd`, `shutdown`, path traversal)
- **File sandboxing** — `tools.restrictToWorkspace: true` confines file ops to workspace
- **Timing-safe auth** — `hmac.compare_digest()` for API key comparison

## Roadmap

- [ ] Plugin system for custom tool packages
- [ ] Multi-agent collaboration (agent-to-agent delegation beyond subagents)
- [ ] Conversation branching and tree-based history
- [ ] Voice input/output integration
- [ ] Built-in RAG with local vector store
- [ ] Container sandboxing for shell execution
- [ ] Streaming Web UI improvements (tool call visualization, token cost display)
- [ ] OpenAPI spec-based auto-tool generation
- [ ] Session export/import (JSON, Markdown)
- [ ] Provider benchmarking and auto-selection

## Requirements

- Python >= 3.11
- An API key for at least one LLM provider

## License

MIT

---

<a id="中文"></a>

## nanobot-cli 是什么？

nanobot-cli 是一个专注于命令行的 AI 智能体框架。它是 [nanobot](https://github.com/HKUDS/nanobot) 的精简分支，移除了所有即时通讯平台适配器（Telegram、Discord、Slack、微信等），只保留核心智能体引擎。你可以在终端中直接与它交互，也可以通过 REST API 或内置 Web UI 使用。

它面向开发者设计：本地运行、支持 25+ LLM 服务商、具备工具调用能力（文件操作、Shell、网页搜索、MCP），无需云基础设施。

## 功能特性

| 类别 | 说明 |
|------|------|
| **交互式 CLI** | 流式输出、Markdown 渲染、斜杠命令、命令历史 |
| **REST API** | 同步和流式（SSE）接口，基于 FastAPI |
| **Web UI** | 暗色主题浏览器聊天界面，零构建步骤，`/ui` 访问 |
| **终端客户端** | 基于 Rich 的独立 REST API 客户端 |
| **25+ LLM 服务商** | Anthropic、OpenAI、DeepSeek、Gemini、Groq、Ollama、OpenRouter 等 |
| **工具系统** | 文件读写、Shell 执行、网页搜索/抓取、定时任务、子智能体 |
| **MCP 支持** | 连接任意 MCP 服务器（stdio/HTTP），支持热重载 |
| **记忆系统** | 长期记忆整合，自动上下文压缩 |
| **技能系统** | 基于 Markdown 的技能注入（GitHub、天气、定时、摘要等） |
| **会话管理** | 持久化会话（JSONL 存储），启动时多会话选择 |
| **自动续行** | 工具迭代达到上限时自动继续 |
| **上下文恢复** | 运行中压缩和上下文窗口溢出重试 |

## 快速开始

```bash
# 安装
pip install -e .

# 初始化配置（交互式向导）
nanobot-cli onboard --wizard

# 启动交互式智能体
nanobot-cli agent

# 或启动 API 服务器 + Web UI
nanobot-cli serve
```

## 使用方式

### CLI 命令

```bash
nanobot-cli agent                      # 交互式聊天（启动时选择会话）
nanobot-cli agent -m "你好"            # 单条消息模式
nanobot-cli serve                      # 启动 REST API + Web UI（默认 8000 端口）
nanobot-cli serve --port 8321          # 自定义端口
nanobot-cli status                     # 查看配置和服务商状态
nanobot-cli onboard --wizard           # 初始化配置
```

### 斜杠命令（智能体模式内）

| 命令 | 说明 |
|------|------|
| `/new` | 开始新对话 |
| `/stop` | 停止当前任务 |
| `/status` | 查看机器人状态 |
| `/mcp` | 列出 MCP 服务器连接 |
| `/mcp reload` | 从配置重载 MCP 服务器（非阻塞） |
| `/restart` | 重启机器人 |
| `/help` | 显示可用命令 |

输入 `/` 后支持自动补全。

### REST API

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/health` | 健康检查 |
| `POST` | `/chat` | 同步聊天 |
| `POST` | `/chat/stream` | 流式聊天（SSE） |
| `GET` | `/mcp/servers` | 列出 MCP 服务器和工具 |
| `POST` | `/mcp/reload` | 重载 MCP 配置 |
| `GET` | `/sessions` | 列出会话 |
| `GET` | `/sessions/{id}/messages` | 获取消息历史 |
| `DELETE` | `/sessions/{id}` | 删除会话 |

API 认证可选 —— 在配置中设置 `api.apiKey` 启用 `X-API-Key` 请求头验证。交互式文档访问 `/docs`（Swagger）。

### Web UI

`nanobot-cli serve` 后访问 `http://localhost:8000/ui`：
- 实时 SSE 流式输出，Markdown 渲染
- 会话侧边栏（创建、切换、删除）
- MCP 服务器管理面板
- Token 用量显示，响应式布局

### 终端客户端

```bash
nanobot-client                              # 连接默认服务器
nanobot-client --url http://host:8321       # 自定义服务器
nanobot-client --session my-session         # 恢复会话
```

## 内置工具

| 工具 | 说明 |
|------|------|
| `read_file` / `write_file` / `edit_file` / `list_dir` | 文件系统操作 |
| `exec` | Shell 命令执行（带安全防护） |
| `web_search` | 网页搜索（Brave、DuckDuckGo、Tavily、SearXNG、Jina） |
| `web_fetch` | 抓取和提取网页内容 |
| `cron` | 定时任务调度（一次性和周期性） |
| `message` | 向聊天频道发送消息 |
| `spawn` | 委派子任务给子智能体 |
| MCP 工具 | 从连接的 MCP 服务器动态加载 |

## 内置技能

| 技能 | 说明 |
|------|------|
| `memory` | 长期记忆（grep 召回） |
| `cron` | 定时任务调度指引 |
| `github` | 通过 `gh` CLI 操作 GitHub |
| `weather` | 天气预报（wttr.in / Open-Meteo） |
| `summarize` | URL、文件、视频摘要 |
| `clawhub` | 从 ClawHub 注册表搜索安装技能 |
| `tmux` | 远程控制 tmux 会话 |
| `skill-creator` | 创建自定义技能 |

自定义技能路径：`~/.nanobot-cli/workspace/skills/<name>/SKILL.md`

## 支持的 LLM 服务商

| 类别 | 服务商 |
|------|--------|
| **主流** | Anthropic、OpenAI、DeepSeek、Gemini、Mistral、Groq |
| **聚合网关** | OpenRouter、AiHubMix、SiliconFlow、火山引擎、BytePlus |
| **国内** | 智谱（GLM）、灵积（通义千问）、Moonshot（Kimi）、阶跃星辰 |
| **本地** | Ollama、vLLM、OpenVINO Model Server |
| **OAuth** | OpenAI Codex、GitHub Copilot |

服务商可从模型名称自动检测，也可在配置中显式指定。

## 配置

配置文件：`~/.nanobot-cli/config.json`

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
      "contextCompactThreshold": 0.75
    }
  },
  "providers": {
    "anthropic": { "apiKey": "sk-ant-..." },
    "openrouter": { "apiKey": "sk-or-..." },
    "ollama": { "apiBase": "http://localhost:11434/v1" }
  },
  "tools": {
    "web": { "search": { "provider": "brave", "apiKey": "" } },
    "exec": { "enable": true, "timeout": 60 },
    "mcpServers": {}
  },
  "api": {
    "apiKey": "",
    "allowedOrigins": ["http://localhost:3000", "http://localhost:8000"]
  }
}
```

环境变量 `NANOBOT_CLI_` 前缀可覆盖配置（如 `NANOBOT_CLI_PROVIDERS__ANTHROPIC__API_KEY`）。

## 项目结构

```
nanobot_cli/                    # 约 13,000 行代码，65 个 Python 文件
  agent/                        # 核心智能体引擎
    loop.py                     #   主循环、消息分发、自动续行
    runner.py                   #   LLM 调用循环 + 工具执行
    context.py                  #   系统提示词构建（带缓存）
    memory.py                   #   长期记忆整合
    compaction.py               #   上下文窗口压缩工具
    subagent.py                 #   子智能体生命周期管理
    skills.py                   #   技能加载与注入
    hook.py                     #   智能体生命周期钩子（流式、进度）
    tools/                      #   内置工具实现
      base.py                   #     工具基类和工厂
      registry.py               #     工具注册与分发
      shell.py                  #     Shell 命令执行
      filesystem.py             #     文件读写工具
      web.py                    #     网页搜索与抓取
      message.py                #     跨智能体消息
      mcp.py                    #     MCP 工具桥接
      cron.py                   #     定时调度工具
      spawn.py                  #     子智能体创建工具
  api/                          # REST API 层
    server.py                   #   FastAPI 服务（同步、SSE、WebSocket）
  bus/                          # 内部异步消息总线
  cli/                          # CLI 入口
    commands.py                 #   Typer 命令 + prompt_toolkit 输入
    stream.py                   #   Rich 流式渲染器
  client.py                     # 独立终端聊天客户端
  command/                      # 斜杠命令系统
    builtin.py                  #   内置命令处理器
    router.py                   #   命令路由（优先级 + 普通分发）
  config/                       # 配置管理
    schema.py                   #   Pydantic 配置模型
    loader.py                   #   配置加载、迁移、引导
    paths.py                    #   路径解析
  cron/                         # 定时任务服务
    service.py                  #   基于文件存储的 Cron 运行器
    types.py                    #   任务类型定义
  providers/                    # LLM 服务商
    base.py                     #   服务商协议和响应类型
    factory.py                  #   从配置创建服务商
    resolver.py                 #   模型到服务商的匹配
    anthropic_provider.py       #   Anthropic（原生 SDK）
    openai_compat_provider.py   #   OpenAI 兼容（覆盖 20+ 服务商）
    transcription.py            #   语音转文字服务
  security/                     # 安全工具
    network.py                  #   SSRF 防护、URL 验证
  session/                      # 会话持久化
    manager.py                  #   JSONL 会话存储（原子写入）
    models.py                   #   会话数据模型
  skills/                       # 内置技能定义（Markdown）
  static/                       # Web UI（单文件 HTML）
  templates/                    # 默认工作区模板
  utils/                        # 共享工具
    helpers.py                  #   Token 估算、文本处理
    evaluator.py                #   安全表达式求值器
  errors.py                     # 结构化异常层级
```

## 架构概览

```
                    +-----------+
                    |  Web UI   |  (static/index.html)
                    +-----+-----+
                          |
  nanobot-cli agent       |  nanobot-cli serve
  (交互式 CLI)             |  (REST API)
        |                 |
        v                 v
  +--cli/commands.py--+  +--api/server.py--+
  |  prompt_toolkit   |  |  FastAPI + SSE  |
  |  Rich 渲染        |  |  WebSocket      |
  +--------+----------+  +-------+---------+
           |                      |
           +-------+    +---------+
                   |    |
                   v    v
            +--agent/loop.py--+       +--command/router.py--+
            |  AgentLoop      | <---> |  斜杠命令            |
            |  会话管理        |       |  /new /stop /mcp    |
            |  自动续行        |       +---------------------+
            +--------+--------+
                     |
           +---------+---------+
           |                   |
           v                   v
  +--agent/runner.py--+  +--agent/tools/*--+
  |  LLM 调用循环      |  |  10 个内置工具   |
  |  工具分发           |  |  + MCP 工具     |
  |  错误恢复           |  |  + 技能         |
  +--------+----------+  +--------+--------+
           |                       |
           v                       v
  +--providers/*------+  +--session/manager.py--+
  |  Anthropic        |  |  JSONL 持久化         |
  |  OpenAI 兼容       |  |  原子写入             |
  |  25+ 服务商        |  |  记忆整合             |
  +-------------------+  +----------------------+
```

## 安全

- **API 密钥认证** —— REST API 可选 `X-API-Key` 头部
- **CORS** —— 默认仅允许 localhost，可通过 `api.allowedOrigins` 配置
- **SSRF 防护** —— DNS 解析检查，阻止访问私有/内网地址（含 IPv4 映射 IPv6）
- **Shell 防护** —— 拦截危险命令（`rm -rf`、`dd`、`shutdown`、路径穿越）
- **文件沙箱** —— `tools.restrictToWorkspace: true` 限制文件操作在工作区内
- **时序安全认证** —— `hmac.compare_digest()` 常量时间密钥比较

## 路线图

- [ ] 插件系统（自定义工具包）
- [ ] 多智能体协作（超越子智能体的 Agent-to-Agent 委派）
- [ ] 对话分支与树形历史
- [ ] 语音输入/输出集成
- [ ] 内置 RAG（本地向量存储）
- [ ] 容器化沙箱执行 Shell 命令
- [ ] Web UI 增强（工具调用可视化、Token 成本展示）
- [ ] 基于 OpenAPI 规范的自动工具生成
- [ ] 会话导入/导出（JSON、Markdown）
- [ ] 服务商性能评测与自动选择

## 系统要求

- Python >= 3.11
- 至少一个 LLM 服务商的 API 密钥

## 许可证

MIT
