"""Tool registry for dynamic tool management."""

from typing import Any

from wtbot.agent.tools.base import Tool


class ToolRegistry:
    """
    Registry for agent tools.

    Allows dynamic registration and execution of tools.
    """

    def __init__(self):
        self._tools: dict[str, Tool] = {}
        # Cache the assembled definitions so every LLM iteration returns the
        # exact same list object (and bytes).  Two reasons:
        #   1. Avoid rebuilding schemas on every iteration (cheap, but adds up).
        #   2. Prompt-cache providers (Anthropic, OpenRouter) require the
        #      tools array to be byte-identical between calls to stay cached;
        #      a freshly-built list could re-order dict keys and miss.
        self._definitions_cache: list[dict[str, Any]] | None = None

    def register(self, tool: Tool) -> None:
        """Register a tool."""
        self._tools[tool.name] = tool
        self._definitions_cache = None

    def unregister(self, name: str) -> None:
        """Unregister a tool by name."""
        if self._tools.pop(name, None) is not None:
            self._definitions_cache = None

    def get(self, name: str) -> Tool | None:
        """Get a tool by name."""
        return self._tools.get(name)

    def get_definitions(self) -> list[dict[str, Any]]:
        """Get all tool definitions in OpenAI format (cached after first call)."""
        if self._definitions_cache is None:
            self._definitions_cache = [tool.to_schema() for tool in self._tools.values()]
        return self._definitions_cache

    async def execute(self, name: str, params: dict[str, Any]) -> Any:
        """Execute a tool by name with given parameters."""
        _HINT = "\n\n[Analyze the error above and try a different approach.]"

        tool = self._tools.get(name)
        if not tool:
            return f"Error: Tool '{name}' not found. Available: {', '.join(self.tool_names)}"

        try:
            # Attempt to cast parameters to match schema types
            params = tool.cast_params(params)

            # Validate parameters
            errors = tool.validate_params(params)
            if errors:
                return f"Error: Invalid parameters for tool '{name}': " + "; ".join(errors) + _HINT
            result = await tool.execute(**params)
            if isinstance(result, str) and result.startswith("Error"):
                return result + _HINT
            return result
        except Exception as e:
            return f"Error executing {name}: {str(e)}" + _HINT

    @property
    def tool_names(self) -> list[str]:
        """Get list of registered tool names."""
        return list(self._tools.keys())

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools
