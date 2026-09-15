"""Nanobot optional feature helpers for WebUI Settings."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from nanobot.optional_features import (
    OptionalFeatureError,
    enable_optional_feature,
    optional_features_payload,
)
from nanobot.webui.http_utils import query_first

QueryParams = dict[str, list[str]]


def nanobot_features_payload(*, config_path: Path | None = None) -> dict[str, Any]:
    if config_path is None:
        return optional_features_payload()

    from nanobot.config.loader import load_config

    return optional_features_payload(config=load_config(config_path))


def nanobot_feature_instance_target(query: QueryParams) -> str | None:
    """Preserve the difference between a global action and an explicit instance."""
    instance_id = query_first(query, "instance_id")
    if instance_id is None:
        return None
    return instance_id.strip() or None


def nanobot_features_action(
    action: str,
    query: QueryParams,
    *,
    allow_install: bool = True,
    config_path: Path | None = None,
) -> dict[str, Any]:
    name = (query_first(query, "name") or "").strip()
    instance_id = nanobot_feature_instance_target(query)
    if not name:
        raise OptionalFeatureError("missing feature name")
    if action == "enable":
        return enable_optional_feature(
            name,
            config_path=config_path,
            allow_install=allow_install,
            instance_id=instance_id,
        )
    raise OptionalFeatureError(f"unknown feature action '{action}'", status=404)
