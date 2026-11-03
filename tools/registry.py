"""
ARIA — Tool Registry
Central registry mapping tool names to their implementations.
"""

from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from memory.logger import logger


class ToolResult:
    """Standard result from any tool execution."""
    def __init__(self, success: bool, output: str = "", error: str = "", data: dict | None = None, context_updates: dict | None = None):
        self.success = success
        self.output = output
        self.error = error
        self.data = data or {}
        self.context_updates = context_updates or {}

    def __str__(self):
        if self.success:
            return f"✅ {self.output}"
        return f"❌ {self.error}"


class ToolRegistry:
    """Registry of all available tools. Tools register themselves here."""

    def __init__(self):
        self._tools: dict[str, object] = {}

    def register(self, name: str, tool_instance):
        """Register a tool by name."""
        self._tools[name] = tool_instance
        logger.info(f"Registered tool: {name}", "TOOLS")

    def get_tool(self, name: str):
        """Get a tool instance by name."""
        return self._tools.get(name)

    def execute(self, tool_name: str, params: dict) -> ToolResult:
        """Execute a tool by name with given parameters."""
        tool = self._tools.get(tool_name)
        if not tool:
            return ToolResult(
                success=False,
                error=f"Unknown tool: '{tool_name}'. Available: {list(self._tools.keys())}"
            )

        try:
            logger.tool(tool_name, f"Executing with params: {_safe_params(params)}")
            result = tool.execute(params)
            if result.success:
                logger.tool(tool_name, f"Success: {result.output[:200]}")
            else:
                logger.tool(tool_name, f"Failed: {result.error}")
            return result
        except Exception as e:
            error_msg = f"Tool '{tool_name}' crashed: {str(e)}"
            logger.error(error_msg, f"TOOL:{tool_name}")
            return ToolResult(success=False, error=error_msg)

    def list_tools(self) -> list[str]:
        """Return names of all registered tools."""
        return list(self._tools.keys())

    def has_tool(self, name: str) -> bool:
        return name in self._tools


def _safe_params(params):
    """Sanitize params for logging (truncate long values, recurse into nested structures)."""
    if isinstance(params, dict):
        return {k: _safe_params(v) for k, v in params.items()}
    elif isinstance(params, list):
        return [_safe_params(item) for item in params]
    elif isinstance(params, str) and len(params) > 100:
        return params[:100] + "..."
    else:
        return params
