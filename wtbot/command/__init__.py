"""Slash command routing and built-in handlers."""

from wtbot.command.builtin import register_builtin_commands
from wtbot.command.router import CommandContext, CommandRouter

__all__ = ["CommandContext", "CommandRouter", "register_builtin_commands"]
