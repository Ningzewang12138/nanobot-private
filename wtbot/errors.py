"""Structured exception hierarchy for wtbot (F26).

Lower layers raise typed exceptions; upper layers catch and translate.
"""


class WtbotError(Exception):
    """Base exception for all wtbot errors."""


class ToolExecutionError(WtbotError):
    """A tool call failed during execution."""

    def __init__(self, tool_name: str, detail: str):
        self.tool_name = tool_name
        self.detail = detail
        super().__init__(f"{tool_name}: {detail}")


class ProviderError(WtbotError):
    """An LLM provider call failed."""

    def __init__(self, detail: str, *, recoverable: bool = False):
        self.detail = detail
        self.recoverable = recoverable
        super().__init__(detail)


class ConfigError(WtbotError):
    """Configuration is missing or invalid."""


class ProviderConfigError(ConfigError):
    """Provider configuration is invalid or missing required fields."""
