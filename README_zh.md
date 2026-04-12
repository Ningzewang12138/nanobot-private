# nanobot-cli

[English](README.md) | 中文

一个轻量级的个人 AI Agent 命令行框架。

nanobot-cli 是 [nanobot](https://github.com/HKUDS/nanobot) 的精简 CLI 分支，移除了所有消息平台适配器（Telegram、Discord、Slack、微信等）和服务器/网关组件。保留的是一个干净、强大的 AI Agent，你可以直接在终端中交互，也可以通过 REST API 和 Web UI 使用。

## 功能特性

- **交互式 CLI Agent** — 流式输出、Markdown 渲染、命令历史
- **REST API 服务器** — 同步和流式（SSE）端点
- **Web UI** — 暗色主题浏览器聊天界面，零构建步骤
- **终端聊天客户端** — 基于 Rich 的独立 REST API 客户端
- **25+ LLM 提供商** — Anthropic、OpenAI、DeepSeek、Ollama、Gemini、Groq 等
- **工具系统** — 文件 I/O、Shell 执行、Web 搜索/抓取、MCP 服务器、定时任务
- **记忆与上下文** — 长期记忆归档、会话历史、技能注入
- **MCP 支持** — 连接任意 Model Context Protocol 服务器（stdio 或 HTTP），支持动态重载
- **响应计时** — 每次响应后显示耗时，覆盖所有模式
- **子代理委派** — 启动子任务进行并行 Agent 工作
- **智能自动续跑** — 达到最大工具迭代次数时自动继续，支持可配置超时
- **上下文溢出恢复** — 运行中自动压缩上下文，API 报上下文超限时自动重试
- **健壮错误恢复** — 优雅处理 API 错误、输出截断和 MCP 连接失败

## 快速开始

```bash
# 安装
pip install -e .

# 配置（交互式向导）
nanobot-cli onboard --wizard

# 开始聊天
nanobot-cli agent
```

## CLI 命令

```bash
nanobot-cli agent                      # 交互式聊天
nanobot-cli agent -m "你好"            # 单条消息
nanobot-cli serve                      # 启动 REST API + Web UI
nanobot-cli status                     # 显示配置和提供商状态
nanobot-cli onboard                    # 初始化配置和工作区
nanobot-cli provider login <name>      # OAuth 登录提供商
```

## 服务模式（REST API + Web UI）

启动服务器以通过 HTTP 和浏览器访问 Agent：

```bash
nanobot-cli serve                              # 默认：端口 8000
nanobot-cli serve --host 127.0.0.1 --port 8321 # 自定义主机/端口
nanobot-cli serve --logs                       # 启用调试日志
```

启动后：

| URL | 描述 |
|-----|------|
| `http://host:port/ui` | Web UI（聊天界面） |
| `http://host:port/docs` | 交互式 API 文档（Swagger） |

### API 端点

| 方法 | 路径 | 描述 |
|------|------|------|
| `GET` | `/health` | 健康检查（状态 + 版本） |
| `POST` | `/chat` | 同步聊天（包含 `elapsed_ms`） |
| `POST` | `/chat/stream` | 流式聊天（SSE，`done` 事件包含 `elapsed_ms`） |
| `GET` | `/mcp/servers` | 列出已连接的 MCP 服务器和工具 |
| `POST` | `/mcp/reload` | 从配置文件重载 MCP 服务器 |
| `GET` | `/sessions` | 列出会话 |
| `GET` | `/sessions/{id}/messages?channel=api` | 获取会话的消息历史 |
| `DELETE` | `/sessions/{id}?channel=api` | 删除会话 |

### 聊天请求

```json
{
  "message": "你好",
  "session_id": "my-session",
  "channel": "api",
  "chat_id": "default"
}
```

只有 `message` 是必填项。`session_id` 如果省略会自动生成；复用它可以继续对话。

### SSE 流式事件

```
data: {"type": "delta", "content": "..."}
data: {"type": "progress", "content": "搜索中..."}
data: {"type": "stream_end"}
data: {"type": "done", "response": "...", "session_id": "...", "usage": {...}, "elapsed_ms": 1234}
data: {"type": "error", "error": "..."}
```

### API 认证

默认 API 是开放的（无需密钥）。要启用 API Key 认证，在配置文件中设置 `api.apiKey` 或设置环境变量 `NANOBOT_CLI_API__API_KEY`。除 `GET /health` 外的所有端点都将要求 `X-API-Key` 请求头。

```bash
# 在配置中设置密钥
# "api": { "apiKey": "your-secret-key" }

# 或通过环境变量
NANOBOT_CLI_API__API_KEY=your-secret-key nanobot-cli serve
```

### CORS

API 默认仅允许 localhost CORS 来源。通过配置中的 `api.allowedOrigins` 添加远程前端：

```json
"api": {
  "allowedOrigins": [
    "http://localhost:3000",
    "https://your-frontend.example.com"
  ]
}
```

### 动态 MCP 服务器管理

MCP 服务器连接可在运行时更新，无需重启。编辑配置文件后重载：

```bash
# 交互模式 — 使用 /mcp 斜杠命令
/mcp              # 列出已连接的服务器和工具
/mcp reload       # 从配置文件重载（重新连接所有服务器）

# API 模式 — 使用 REST 端点
curl http://127.0.0.1:8200/mcp/servers                     # 列出服务器
curl -X POST http://127.0.0.1:8200/mcp/reload              # 从配置重载
```

### 响应计时

每次响应都包含耗时信息：

- **CLI**（单消息和交互模式）：响应后显示 `(3.2s)`
- **REST API**：`ChatResponse` 和 SSE `done` 事件中的 `elapsed_ms` 字段
- 计时覆盖完整处理周期：LLM 调用、工具执行和 MCP 操作

### 并发控制

每个会话有独立的锁。同一会话内的请求串行执行（Agent 完成一轮后才开始下一轮）；不同会话的请求完全并行。并发会话数由 `NANOBOT_CLI_MAX_CONCURRENT_REQUESTS` 限制（默认 `3`；设为 `0` 表示不限制）。

### curl 示例

```bash
# 健康检查（无需认证）
curl http://127.0.0.1:8000/health

# 同步聊天（带可选 API Key）
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-key" \
  -d '{"message": "你好", "session_id": "s1"}'

# 流式聊天
curl -N -X POST http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-key" \
  -d '{"message": "你好", "session_id": "s1"}'
```

## Web UI

Web UI 是一个单文件 HTML 应用，在 `/ui` 路径提供，无需构建步骤或 Node.js。

- 暗色主题，ChatGPT 风格布局
- 实时 SSE 流式传输，支持 Markdown 和代码高亮
- 会话侧边栏（创建、切换、删除）
- MCP 服务器管理面板（查看已连接服务器、从配置重载）
- 连接状态指示器
- Token 使用量显示
- 响应式设计（桌面 + 移动端）

## 终端聊天客户端

一个基于 Rich 的独立终端客户端，用于连接 REST API：

```bash
nanobot-client                              # 连接默认服务器
nanobot-client --url http://host:8321       # 自定义服务器
nanobot-client --session my-session         # 恢复会话
nanobot-client --no-stream                  # 同步模式
nanobot-client --no-markdown                # 纯文本输出
```

客户端命令：`/new`、`/sessions`、`/switch <id>`、`/delete <id>`、`/status`、`/markdown`、`/clear`、`/help`、`/exit`

## 配置

配置文件位置：`~/.nanobot-cli/config.json`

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

**`api.apiKey`** — 请求头 `X-API-Key` 中需要的共享密钥。留空则禁用认证（默认）。

**`api.allowedOrigins`** — CORS 允许的来源列表。默认包含常见 localhost 端口。如果前端来源不同，请添加。

**`agents.defaults.maxAutoContinuations`** — 达到工具迭代上限时的最大自动续跑轮数。`0`（默认）表示不限制（仅受 `autoContinuationTimeout` 约束）。设为正整数可限制续跑轮数。

**`agents.defaults.autoContinuationTimeout`** — 自动续跑的总时间预算（秒）。默认 `600`（10 分钟）。超过此时间后，即使 `maxAutoContinuations` 未耗尽，Agent 也会停止续跑。

**`agents.defaults.contextCompactThreshold`** — 触发循环内上下文压缩的阈值比例。默认 `0.75`。当估算 token 数超过 `contextWindowTokens` 的该比例时，旧的工具结果会被自动压缩以释放空间。

环境变量以 `NANOBOT_CLI_` 前缀可覆盖配置值（如 `NANOBOT_CLI_PROVIDERS__ANTHROPIC__API_KEY`）。

工作区：`~/.nanobot-cli/workspace/`（会话、记忆、技能）

## 支持的 LLM 提供商

| 类别 | 提供商 |
|------|--------|
| 标准 | Anthropic、OpenAI、DeepSeek、Gemini、Mistral、Groq |
| 网关 | OpenRouter、AiHubMix、SiliconFlow、火山引擎、BytePlus |
| 国产 | 智谱（GLM）、灵积（通义千问）、月之暗面（Kimi）、阶跃星辰 |
| 本地 | Ollama、vLLM、OpenVINO Model Server |
| OAuth | OpenAI Codex、GitHub Copilot |

提供商可从模型名称自动检测，也可在配置中显式指定。

## 内置工具

| 工具 | 描述 |
|------|------|
| `read_file` / `write_file` / `edit_file` / `list_dir` | 文件系统操作 |
| `exec` | Shell 命令执行 |
| `web_search` / `web_fetch` | Web 搜索和页面抓取 |
| `cron` | 定时任务调度 |
| `message` | Agent 间消息传递 |
| `spawn` | 委派子任务给子代理 |
| MCP 工具 | 来自已连接 MCP 服务器的任意工具 |

## 技能系统

技能是 Markdown 文件（`SKILL.md`），教会 Agent 特定领域的工具使用：

| 技能 | 描述 |
|------|------|
| memory | 长期记忆管理 |
| cron | 定时任务调度 |
| github | 通过 `gh` CLI 使用 GitHub API |
| weather | 天气查询（wttr.in / Open-Meteo） |
| summarize | URL、文件和视频摘要 |
| clawhub | 从 ClawHub 注册表搜索和安装技能 |
| tmux | 远程控制 tmux 会话 |
| skill-creator | 创建自定义技能 |

自定义技能目录：`~/.nanobot-cli/workspace/skills/<name>/SKILL.md`

## 架构

```
nanobot_cli/
  agent/         核心 Agent 循环、上下文构建、记忆、工具
  api/           REST API 服务器（FastAPI）
  bus/           内部异步消息总线
  cli/           CLI 命令（Typer + prompt_toolkit）
  client.py      REST API 终端聊天客户端
  command/       斜杠命令路由（/stop、/new、/help、/status）
  config/        配置模式与加载器（Pydantic）
  cron/          定时任务服务
  errors.py      结构化异常层级
  providers/     LLM 提供商（Anthropic、OpenAI 兼容、Azure、Codex）
  security/      URL 验证工具
  session/       对话历史（JSONL 持久化，原子写入）
  static/        Web UI（单文件 HTML）
  skills/        内置 Agent 技能
  templates/     默认工作区模板
  utils/         辅助函数（Token 估算、文本处理）
```

### 内部设计

- **会话持久化** 使用原子写入（写入临时文件 + 重命名）防止崩溃时数据损坏。会话锁使用 `WeakValueDictionary` 自动清理。
- **异步 I/O** — 会话和定时任务的文件操作通过 `asyncio.to_thread()` 卸载，避免阻塞事件循环。
- **系统提示缓存** — `ContextBuilder` 缓存系统提示词，通过文件 mtime 变化触发失效，避免每条消息都重复读盘。
- **工具工厂** — `create_base_tools()` 是共享工厂函数，`AgentLoop` 和 `SubagentManager` 共用，消除重复的工具注册代码。
- **提供商工厂** — `providers/factory.py` 从配置创建 LLM 提供商，与 CLI 层解耦，可在测试和 API 入口复用。
- **提供商解析器** — `providers/resolver.py` 将模型匹配到提供商配置，恢复了正确的依赖方向（提供商依赖配置，而非反向）。
- **异常层级** — `errors.py` 定义 `NanobotError`、`ToolExecutionError`、`ProviderError` 和 `ConfigError`，用于结构化错误处理。
- **命令门面** — `AgentLoopFacade` Protocol 仅暴露命令处理器需要的公共接口，避免直接访问私有属性。
- **Token 用量累加** — `AgentRunner` 跨所有迭代累加 prompt/completion tokens，而非仅记录最后一次。
- **自动续跑** — 当 Agent 达到最大工具迭代次数时，循环自动压缩上下文并注入续跑提示词，受可配置的超时和轮数上限约束。
- **上下文溢出恢复** — 检测 API 上下文长度错误（11 种关键词模式），强制压缩消息（保留 tool_call_id 对应关系和原始任务请求），最多独立重试 2 次，不消耗常规错误预算。
- **输出截断恢复** — 检测 `finish_reason="length"`，注入续写提示词恢复部分响应，最多尝试 3 次后返回累积内容。
- **轮次边界压缩** — 所有消息丢弃操作仅在轮次边界（带 `tool_calls` 的 assistant 消息起始处）切割，保留 API 要求的 `role: "assistant"` 工具调用与 `role: "tool"` 结果的配对关系。共享压缩工具（`agent/compaction.py`）被三个压缩调用点复用。
- **BaseExceptionGroup 安全** — `_dispatch()` 和 SSE 流式处理捕获 `BaseException`（而非仅 `Exception`），因为 MCP SDK 的 anyio 取消作用域清理可能抛出 `BaseExceptionGroup`，否则会导致 Agent 循环崩溃或 SSE 连接挂起。
- **MCP 自动检测** — Agent 循环每 ~5 秒轮询配置文件 mtime，比较所有服务器字段（command、url、args、type、env、headers、tool_timeout、enabled_tools）以在 MCP 配置变更时触发自动热重载。
- **SSRF 加固** — IPv4 映射的 IPv6 地址（如 `::ffff:127.0.0.1`）会被解包并检查 IPv4 封锁网络，防止通过映射表示绕过。
- **MCP 连接失败清理** — `_connect_mcp` 在超时/失败时清理部分注册的工具，防止孤立工具导致混淆错误。
- **MCP 状态准确性** — `get_mcp_status` 报告 `streamableHttp`（匹配实际传输协议）而非 `http`，并使用按服务器的连接推断（`connected and tools > 0`）而非单一全局标志。
- **致命工具错误的会话完整性** — 工具结果在致命错误中断前始终追加到消息中，防止孤立的 `tool_calls` 缺少匹配 `tool` 响应导致会话损坏。
- **流事件正确性** — `on_stream_end(resuming=True)` 仅在实际重试时调用，消除达到最大错误次数时的虚假双重调用。
- **瞬态错误检测精度** — `_TRANSIENT_ERROR_MARKERS` 从宽泛子串（`"500"`、`"eof"`）收紧为特定短语（`"status 500"`、`"eof occurred"` 等），消除最多浪费 31 秒的误报重试。
- **自动续跑后的会话保存** — `_save_turn` 现在使用跟踪的 `turn_new_messages` 而非位置偏移量跳过，防止自动续跑压缩缩短消息列表时的静默数据丢失。
- **跨续跑的用量累加** — token 用量现在跨所有自动续跑轮次累加（之前仅保留最后一轮的用量）。用量也注入到出站元数据中，使 API 客户端收到准确的 `usage` 数据。
- **长度恢复的流清理** — `on_stream_end(resuming=True)` 现在仅在恢复分支内调用（当续写实际会发生时），防止长度恢复次数耗尽时的虚假双重调用。
- **最大迭代次数的流清理** — 在 `max_iterations` 耗尽时的 for-else 子句中添加 `on_stream_end(resuming=False)`，确保流式传输契约正确关闭。
- **同步 `/chat` 错误处理** — 同步 `POST /chat` 端点现在用 `try/except BaseException` 包裹 Agent 调用并返回结构化 500 错误，与 SSE 路径的错误处理保持一致。
- **系统消息路径 4 元组解包** — 修复处理子代理结果时的崩溃：系统消息路径从 `_run_agent_loop` 解包 3 个值，但该函数现在返回 4 个值。同时修复此路径中的会话保存以使用 `turn_new_messages`。
- **致命工具错误的流终结** — 在致命工具错误中断路径中添加缺失的 `on_stream_end(resuming=False)`，确保流式客户端收到正确的流结束信号，而非表现为挂起。
- **Runner 上下文溢出基线跟踪** — 在 `AgentRunResult` 中添加 `new_message_start` 字段，跟踪新消息的起始位置，在内部上下文溢出压缩后重置。防止 Runner 内压缩将消息列表缩短到调用方 `pre_run_len` 预期以下时的静默数据丢失。

## 安全

- **API Key 认证** — 设置 `api.apiKey` 保护 REST API；未认证访问仅在回环接口上安全
- **CORS** — 默认仅 localhost；对外暴露服务器前请进一步限制
- **SSRF 防护** — Web 抓取和 Shell 命令执行异步 DNS 解析，阻止对私有/内网地址的请求
- **Shell 防护** — `exec` 工具拦截 `rm -rf`、`dd`、`shutdown` 等危险模式和路径穿越；配合 `tools.restrictToWorkspace: true` 可获得更强隔离
- **文件沙箱** — 设置 `tools.restrictToWorkspace: true` 将文件操作限制在工作区目录内
- **SSRF 重定向验证失败关闭** — `validate_resolved_url` 在 DNS 失败、空主机名和解析错误时返回 `(False, error)`，匹配 `validate_url_target` 的失败关闭行为
- **SSRF 流式防御** — `_fetch_readability` 使用 `httpx.stream()` 并在读取响应体前验证重定向目标，防止数据到达内部服务
- **API Key 计时抗性** — API Key 比较使用 `hmac.compare_digest()` 进行常量时间比较，防止 REST 和 WebSocket 认证路径上的计时侧信道攻击

## 环境要求

- Python >= 3.11
- 至少一个 LLM 提供商的 API Key

## 许可证

MIT
