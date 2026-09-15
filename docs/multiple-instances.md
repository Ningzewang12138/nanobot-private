# Multiple Instances

Run multiple nanobot instances simultaneously with separate configs and runtime data. Use `--config` as the main entrypoint. Optionally pass `--workspace` during `onboard` when you want to initialize or update the saved workspace for a specific instance.

## Quick Start

If you want each instance to have its own dedicated workspace from the start, pass both `--config` and `--workspace` during onboarding.

**Initialize instances:**

```bash
# Create separate instance configs and workspaces
nanobot onboard --config ~/.nanobot-work/config.json --workspace ~/.nanobot-work/workspace
nanobot onboard --config ~/.nanobot-research/config.json --workspace ~/.nanobot-research/workspace
nanobot onboard --config ~/.nanobot-staging/config.json --workspace ~/.nanobot-staging/workspace
```

**Configure each instance:**

Edit `~/.nanobot-work/config.json`, `~/.nanobot-research/config.json`, etc. with different models, tools, and WebUI ports. The workspace you passed during `onboard` is saved into each config as that instance's default workspace.

**Run instances:**

```bash
# Check one instance before starting it
nanobot status --config ~/.nanobot-work/config.json

# Instance A - work agent
nanobot gateway --config ~/.nanobot-work/config.json

# Instance B - research agent
nanobot gateway --config ~/.nanobot-research/config.json

# Instance C - staging agent with custom port
nanobot gateway --config ~/.nanobot-staging/config.json --port 18792
```

## Path Resolution

When using `--config`, nanobot derives its runtime data directory from the config file location. The workspace still comes from `agents.defaults.workspace` unless you override it with `--workspace`.

To open a CLI session against one of these instances locally:

```bash
nanobot agent -c ~/.nanobot-work/config.json -m "Hello from the work instance"
nanobot agent -c ~/.nanobot-research/config.json -m "Hello from the research instance"

# Open the browser workbench for a specific instance
nanobot webui -c ~/.nanobot-work/config.json

# Optional one-off workspace override
nanobot agent -c ~/.nanobot-work/config.json -w /tmp/nanobot-work-test
```

> Interactive `nanobot agent` and `nanobot webui` commands with the same `--config` and explicit `--workspace` selectors share one gateway instance. Different selectors produce isolated runtime state and processes. The one-shot and `--classic` agent paths remain direct local executions.

| Component | Resolved From | Example |
|-----------|---------------|---------|
| **Config** | `--config` path | `~/.nanobot-A/config.json` |
| **Workspace** | `--workspace` or config | `~/.nanobot-A/workspace/` |
| **Sessions** | config directory + workspace ID | `~/.nanobot-A/sessions/<workspace-id>/` |
| **Cron Jobs** | workspace directory | `~/.nanobot-A/workspace/cron/` |
| **Media / runtime state** | config directory | `~/.nanobot-A/media/` |

## How It Works

- `--config` selects which config file to load
- By default, the workspace comes from `agents.defaults.workspace` in that config
- If you pass `--workspace`, it overrides the workspace from the config file

## Minimal Setup

1. Copy your base config into a new instance directory.
2. Set a different `agents.defaults.workspace` for that instance.
3. Start the instance with `--config`.

Example config fragment:

```json
{
  "agents": {
    "defaults": {
      "workspace": "~/.nanobot-work/workspace"
    }
  },
  "channels": {
    "websocket": {
      "enabled": true,
      "port": 8766
    }
  },
  "gateway": {
    "host": "127.0.0.1",
    "port": 18790
  }
}
```

The copied base config can keep using the same `modelPresets` and `agents.defaults.modelPreset`. If this instance needs a different model, add another preset and set `agents.defaults.modelPreset` to that preset name.

Start separate instances:

```bash
nanobot status --config ~/.nanobot-work/config.json
nanobot gateway --config ~/.nanobot-work/config.json
nanobot gateway --config ~/.nanobot-research/config.json
```

Each gateway instance also exposes a lightweight HTTP health endpoint on `gateway.host:gateway.port`. By default, the gateway binds to `127.0.0.1`, so the endpoint stays local unless you explicitly set `gateway.host` to a public or LAN-facing address.

- `GET /health` returns `{"status":"ok"}`
- Other paths return `404`

Override workspace for one-off runs when needed:

```bash
nanobot gateway --config ~/.nanobot-work/config.json --workspace /tmp/nanobot-work-test
```

## Common Use Cases

- Run separate agents for different projects, each with its own WebUI port
- Keep testing and production instances isolated
- Use different models or providers for different teams
- Serve multiple tenants with separate configs and runtime data

## Notes

- Each instance must use a different port if they run at the same time
- Session data follows the active config directory; use a different workspace per instance to isolate memory, skills, and the stable session namespace ID
- `--workspace` overrides the workspace defined in the config file
- Cron jobs are stored in the active workspace; runtime media/state is derived from the config directory
