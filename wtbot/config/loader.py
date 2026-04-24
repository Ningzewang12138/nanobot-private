"""Configuration loading utilities."""

import copy
import json
import shutil
from pathlib import Path

import pydantic
from loguru import logger

from wtbot.config.schema import Config

# Module-level config path state (F24: documented constraint).
# Must be set once at startup via set_config_path() before any config is loaded.
# Not thread-safe; do not modify after the server has started.
_current_config_path: Path | None = None


def set_config_path(path: Path) -> None:
    """Set the current config path (used to derive data directory)."""
    global _current_config_path
    _current_config_path = path


def get_config_path() -> Path:
    """Get the configuration file path."""
    if _current_config_path:
        return _current_config_path
    return Path.home() / ".wtbot" / "config.json"


def load_config(config_path: Path | None = None) -> Config:
    """
    Load configuration from file or create default.

    Args:
        config_path: Optional path to config file. Uses default if not provided.

    Returns:
        Loaded configuration object.
    """
    path = config_path or get_config_path()

    # Migrate from legacy directories (~/.nanobot-cli/, ~/.nanobot/) if new path doesn't exist.
    # Prefer the most recent legacy layout (.nanobot-cli) over the oldest (.nanobot).
    if not path.exists() and config_path is None:
        for legacy_dir in (".nanobot-cli", ".nanobot"):
            legacy = Path.home() / legacy_dir / "config.json"
            if legacy.exists():
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(legacy), str(path))
                    logger.info("Migrated config from legacy path {}", legacy)
                except Exception as exc:
                    logger.warning("Failed to migrate legacy config: {}", exc)
                break

    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                raw_data = json.load(f)
            data = _migrate_config(copy.deepcopy(raw_data))
            # Persist migrated config if it changed
            if data != raw_data:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
                logger.info("Saved migrated config to {}", path)
            return Config.model_validate(data)
        except (json.JSONDecodeError, ValueError, pydantic.ValidationError) as e:
            logger.warning(f"Failed to load config from {path}: {e}")
            logger.warning("Using default configuration.")

    return Config()


def _stub_provider_key(model: str) -> str:
    """Return the camelCase config key for a placeholder provider stub.

    Derives the provider from the model prefix (e.g. "anthropic/claude-..." →
    "anthropic").  Falls back to "anthropic" for unrecognised models.
    """
    from pydantic.alias_generators import to_camel

    from wtbot.providers.registry import PROVIDERS

    if "/" in model:
        prefix = model.split("/", 1)[0].lower().replace("-", "_")
        for spec in PROVIDERS:
            if spec.name == prefix and not spec.is_oauth and not spec.is_local:
                return to_camel(spec.name)
    return "anthropic"


def save_config(config: Config, config_path: Path | None = None) -> None:
    """
    Save configuration to file.

    Args:
        config: Configuration to save.
        config_path: Optional path to save to. Uses default if not provided.
    """
    path = config_path or get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    data = config.model_dump(mode="json", by_alias=True)

    # Strip unconfigured providers so the file stays clean.
    # A provider is considered unconfigured if it has no apiKey, no custom
    # apiBase, and no extraHeaders set.
    if "providers" in data:
        configured = {
            k: v for k, v in data["providers"].items()
            if v.get("apiKey") or v.get("apiBase") or v.get("extraHeaders")
        }
        if configured:
            data["providers"] = configured
        else:
            # No providers are configured yet.  Keep a single stub entry so
            # the user can see exactly where to paste their API key.
            stub = _stub_provider_key(config.agents.defaults.model)
            data["providers"] = {stub: {"apiKey": ""}}

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _migrate_config(data: dict) -> dict:
    """Migrate old config formats to current."""
    # Move tools.exec.restrictToWorkspace → tools.restrictToWorkspace
    tools = data.get("tools", {})
    exec_cfg = tools.get("exec", {})
    if "restrictToWorkspace" in exec_cfg and "restrictToWorkspace" not in tools:
        tools["restrictToWorkspace"] = exec_cfg.pop("restrictToWorkspace")

    # Strip keys that are internal/runtime-only and should not persist to disk
    data.pop("gateway", None)
    data.pop("channels", None)

    # Remove unconfigured provider entries (empty apiKey, no apiBase, no extraHeaders)
    # so the file only shows providers the user has actually set up.
    if "providers" in data:
        configured = {
            k: v for k, v in data["providers"].items()
            if v.get("apiKey") or v.get("apiBase") or v.get("extraHeaders")
        }
        if configured:
            data["providers"] = configured
        else:
            del data["providers"]

    # Migrate workspace path from any legacy location (~/.nanobot/, ~/.nanobot-cli/) to ~/.wtbot/
    agents = data.get("agents", {})
    defaults = agents.get("defaults", {})
    ws = defaults.get("workspace", "")
    if ws:
        ws_norm = ws.replace("\\", "/")
        if "/.wtbot/" not in ws_norm:
            for legacy in ("/.nanobot-cli/", "/.nanobot/"):
                if legacy in ws_norm:
                    defaults["workspace"] = ws.replace(legacy, "/.wtbot/")
                    logger.info("Migrated workspace path: {} -> {}", ws, defaults["workspace"])
                    break

    return data
