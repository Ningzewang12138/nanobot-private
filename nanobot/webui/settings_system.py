"""System settings domain logic."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict
from zoneinfo import ZoneInfo

from nanobot.config.schema import Config
from nanobot.llm_usage import llm_usage_payload
from nanobot.optional_features import OptionalFeatureError
from nanobot.security.workspace_access import workspace_sandbox_status
from nanobot.webui.settings_capabilities import network_safety_payload
from nanobot.webui.settings_contracts import (
    QueryParams,
    SettingsRequest,
    SettingsRouteResult,
    WebUISettingsError,
    query_first,
    query_first_alias,
)

if TYPE_CHECKING:
    from nanobot.webui.settings_services import WebUISettingsServices

SettingsOperation = Callable[..., Any]


@dataclass(frozen=True)
class SystemSettingsOperations:
    cli_apps_payload: SettingsOperation
    cli_apps_action: SettingsOperation
    nanobot_features_payload: SettingsOperation
    nanobot_features_action: SettingsOperation
    nanobot_feature_instance_target: SettingsOperation
    mcp_presets_action: SettingsOperation
    reload_mcp: SettingsOperation
    mcp_runtime_status: Callable[[], Mapping[str, str]] | None
    check_for_update: SettingsOperation


class SystemSettingsPayload(TypedDict):
    runtime: dict[str, Any]
    usage: dict[str, Any]
    advanced: dict[str, Any]
    version: dict[str, Any]
    docs: dict[str, Any]


_DOCS_STABLE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:\.post\d+)?$")
_DOCS_LATEST_URL = "https://nanobot.wiki/docs/latest"


def docs_version(version: str) -> str:
    """Map package versions to the matching public docs path."""
    normalized = version.strip()
    if _DOCS_STABLE_VERSION_RE.fullmatch(normalized):
        return normalized
    return "latest"


def docs_payload(version: str) -> dict[str, Any]:
    selected_version = docs_version(version)
    base_url = f"https://nanobot.wiki/docs/{selected_version}"
    return {
        "version": selected_version,
        "base_url": base_url,
        "latest_url": _DOCS_LATEST_URL,
    }


def system_settings_payload(
    config: Config,
    *,
    config_path: Path,
    version: str,
) -> SystemSettingsPayload:
    defaults = config.agents.defaults
    exec_config = config.tools.exec
    sandbox_status = workspace_sandbox_status(
        restrict_to_workspace=config.tools.restrict_to_workspace,
        workspace=config.workspace_path,
    )
    return {
        "runtime": {
            "config_path": str(config_path.expanduser()),
            "workspace_path": str(config.workspace_path),
            "gateway_host": config.gateway.host,
            "gateway_port": config.gateway.port,
            "heartbeat": {
                "enabled": config.gateway.heartbeat.enabled,
                "interval_s": config.gateway.heartbeat.interval_s,
                "keep_recent_messages": config.gateway.heartbeat.keep_recent_messages,
            },
            "dream": {
                "schedule": defaults.dream.describe_schedule(),
            },
            "unified_session": defaults.unified_session,
        },
        "usage": llm_usage_payload(timezone_name=defaults.timezone),
        "advanced": {
            "restrict_to_workspace": config.tools.restrict_to_workspace,
            "workspace_sandbox": sandbox_status.as_dict(),
            **network_safety_payload(config),
            "mcp_server_count": len(config.tools.mcp_servers),
            "exec_enabled": exec_config.enable,
            "exec_sandbox": exec_config.sandbox or None,
            "exec_path_prepend_set": bool(exec_config.path_prepend),
            "exec_path_append_set": bool(exec_config.path_append),
        },
        "version": {"current": version},
        "docs": docs_payload(version),
    }


def settings_usage_payload(config: Config) -> dict[str, Any]:
    """Return the lightweight token usage slice for Overview refreshes."""
    return llm_usage_payload(timezone_name=config.agents.defaults.timezone)


def update_agent_system_settings(config: Config, query: QueryParams) -> tuple[bool, bool]:
    defaults = config.agents.defaults
    changed = False
    restart_required = False

    timezone = query_first(query, "timezone")
    if timezone is not None:
        timezone = timezone.strip()
        if not timezone:
            raise WebUISettingsError("timezone is required")
        try:
            ZoneInfo(timezone)
        except Exception:
            raise WebUISettingsError("invalid timezone") from None
        timezone_changed = defaults.timezone != timezone
        if timezone_changed or defaults.timezone_mode != "manual":
            defaults.timezone = timezone
            defaults.timezone_mode = "manual"
            changed = True
            restart_required = timezone_changed

    tool_hint_max_length = query_first_alias(
        query,
        "tool_hint_max_length",
        "toolHintMaxLength",
    )
    if tool_hint_max_length is not None:
        try:
            parsed = int(tool_hint_max_length)
        except ValueError:
            raise WebUISettingsError(
                "tool_hint_max_length must be an integer"
            ) from None
        if parsed < 20 or parsed > 500:
            raise WebUISettingsError(
                "tool_hint_max_length must be between 20 and 500"
            )
        if defaults.tool_hint_max_length != parsed:
            defaults.tool_hint_max_length = parsed
            changed = True
            restart_required = True
    return changed, restart_required




class SystemSettingsHandler:
    """Handle system commands behind a transport-neutral request DTO."""

    def __init__(self, settings: WebUISettingsServices, logger: Any) -> None:
        self.settings = settings
        self.logger = logger

    async def handle(
        self,
        action: str,
        request: SettingsRequest,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        if action == "cli-list":
            return await self._cli_apps(request, operations)
        if action.startswith("cli-"):
            return await self._cli_apps_action(
                request,
                action.removeprefix("cli-"),
                operations,
            )
        if action == "features-list":
            return await self._features(operations)
        if action == "features-enable":
            return await self._features_action(request, "enable", operations)
        if action == "mcp-list":
            return await self._mcp_presets(request, None, operations)
        if action.startswith("mcp-"):
            return await self._mcp_presets(
                request,
                action.removeprefix("mcp-"),
                operations,
            )
        if action == "version-check":
            return await self._version_check(operations)
        return SettingsRouteResult.failure(404, "unknown settings action")

    async def _cli_apps(
        self,
        request: SettingsRequest,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        installed_only = (query_first(request.query, "installed_only") or "").lower() in {
            "1",
            "true",
            "yes",
        }
        try:
            payload = await operations.cli_apps_payload(
                installed_only=installed_only,
                config_path=self.settings.config.path,
            )
        except Exception:
            self.logger.exception("failed to load CLI Apps payload")
            return SettingsRouteResult.failure(500, "failed to load CLI Apps")
        return SettingsRouteResult.success(payload)

    async def _cli_apps_action(
        self,
        request: SettingsRequest,
        action: str,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        try:
            payload = await asyncio.to_thread(
                operations.cli_apps_action,
                action,
                request.query,
                config_path=self.settings.config.path,
            )
        except WebUISettingsError as exc:
            return SettingsRouteResult.failure(exc.status, exc.message)
        except Exception as exc:
            status = getattr(exc, "status", 500)
            message = getattr(exc, "message", str(exc))
            if status >= 500:
                self.logger.exception("CLI Apps action '{}' failed", action)
            return SettingsRouteResult.failure(status, message)
        return SettingsRouteResult.success(payload)

    async def _features(
        self,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        try:
            payload = await asyncio.to_thread(
                operations.nanobot_features_payload,
                config_path=self.settings.config.path,
            )
        except Exception:
            self.logger.exception("failed to load nanobot features")
            return SettingsRouteResult.failure(500, "failed to load nanobot features")
        return SettingsRouteResult.success(payload)

    def _nanobot_features_payload(
        self,
        operations: SystemSettingsOperations,
    ) -> dict[str, Any]:
        return operations.nanobot_features_payload(config_path=self.settings.config.path)

    def _nanobot_features_action(
        self,
        action: str,
        query: QueryParams,
        operations: SystemSettingsOperations,
        *,
        allow_install: bool = True,
    ) -> dict[str, Any]:
        return self.settings.mutate(
            operations.nanobot_features_action,
            action,
            query,
            allow_install=allow_install,
        )

    async def _features_action(
        self,
        request: SettingsRequest,
        action: str,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        try:
            payload = await asyncio.to_thread(
                self._nanobot_features_action,
                action,
                request.query,
                operations,
                allow_install=(
                    action != "enable"
                    or self.allow_feature_package_install(request)
                ),
            )
        except OptionalFeatureError as exc:
            return SettingsRouteResult.failure(exc.status, exc.message)
        except Exception as exc:
            status = getattr(exc, "status", 500)
            message = getattr(exc, "message", str(exc))
            if status >= 500:
                self.logger.exception(
                    "nanobot feature action '{}' failed",
                    action,
                )
            return SettingsRouteResult.failure(status, message)
        return SettingsRouteResult.success(
            payload,
            decorate_restart=True,
            restart_section="runtime",
        )



    def allow_feature_package_install(self, request: SettingsRequest) -> bool:
        if request.local_browser:
            return True
        try:
            return bool(
                self.settings.config.load().tools.webui_allow_remote_package_install
            )
        except Exception:
            self.logger.exception("failed to load remote package install policy")
            return False


    async def _mcp_presets(
        self,
        request: SettingsRequest,
        action: str | None,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        try:
            payload = await operations.mcp_presets_action(
                action,
                request.query,
                reload_mcp=operations.reload_mcp,
                mcp_runtime_status=operations.mcp_runtime_status,
                config=self.settings.config,
            )
        except Exception as exc:
            status = getattr(exc, "status", 500)
            message = getattr(exc, "message", str(exc))
            if status >= 500:
                self.logger.exception(
                    "MCP preset action '{}' failed",
                    action or "list",
                )
            return SettingsRouteResult.failure(status, message)
        return SettingsRouteResult.success(
            payload,
            decorate_restart=action is not None,
            restart_section="runtime" if action is not None else None,
        )

    async def _version_check(
        self,
        operations: SystemSettingsOperations,
    ) -> SettingsRouteResult:
        try:
            update_info = await asyncio.to_thread(operations.check_for_update)
        except Exception:
            self.logger.exception("version check failed")
            return SettingsRouteResult.failure(500, "version check failed")
        return SettingsRouteResult.success({"updateAvailable": update_info})
