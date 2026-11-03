"""
ARIA — Safety Validator (v2.0)
Validates all agent actions before execution. Determines permission level.
Now allows user-installed apps and has smarter command validation.
"""

from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from config import ALLOWED_COMMANDS, BLOCKED_COMMANDS, AUTONOMY_LEVEL
from safety.sandbox import Sandbox
from memory.logger import logger


class PermissionLevel:
    AUTO = "auto"       # Execute without asking
    ASK = "ask"         # Ask user for permission
    BLOCK = "block"     # Refuse to execute


class ValidationResult:
    def __init__(self, allowed: bool, permission: str, reason: str = ""):
        self.allowed = allowed
        self.permission = permission
        self.reason = reason


class SafetyValidator:
    """Validates all agent actions before they are executed.
    Now respects the AUTONOMY_LEVEL setting from config.py."""

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def validate_file_operation(self, operation: str, path: str) -> ValidationResult:
        """Validate file create/read/write/delete operations."""
        is_valid, reason = self.sandbox.validate_path(path, operation)
        if not is_valid:
            return ValidationResult(False, PermissionLevel.BLOCK, reason)

        if operation in ("delete", "remove", "rmdir"):
            if AUTONOMY_LEVEL == "high":
                return ValidationResult(True, PermissionLevel.AUTO, "OK (High Autonomy)")
            return ValidationResult(
                True, PermissionLevel.ASK,
                f"Deleting '{Path(path).name}' — are you sure?"
            )

        if AUTONOMY_LEVEL == "low" and operation != "read":
            return ValidationResult(True, PermissionLevel.ASK, f"Allow {operation} on '{Path(path).name}'?")

        return ValidationResult(True, PermissionLevel.AUTO, "OK")

    def validate_command(self, command: str) -> ValidationResult:
        """Validate a shell command before execution."""
        cmd_lower = command.lower().strip()

        for blocked in BLOCKED_COMMANDS:
            if blocked.lower() in cmd_lower:
                return ValidationResult(
                    False, PermissionLevel.BLOCK,
                    f"Command blocked for safety: contains '{blocked}'"
                )

        base_cmd = cmd_lower.split()[0] if cmd_lower else ""
        base_cmd = base_cmd.split("\\")[-1]

        is_known = any(
            allowed.lower() in base_cmd or base_cmd in allowed.lower()
            for allowed in ALLOWED_COMMANDS
        )

        if is_known:
            return ValidationResult(True, PermissionLevel.AUTO, "Known safe command")

        if AUTONOMY_LEVEL == "high":
            return ValidationResult(True, PermissionLevel.AUTO, "Unknown command, but High Autonomy allows it")

        return ValidationResult(
            True, PermissionLevel.ASK,
            f"Unknown command: '{command}'. Allow execution?"
        )

    def validate_script_execution(self, script_content: str) -> ValidationResult:
        """Validate a Python script before running it."""
        dangerous_patterns = [
            "os.remove", "os.unlink", "shutil.rmtree",
            "os.system(", "exec(", "eval(",
            "import ctypes", "import winreg",
            "__import__", "importlib",
            "open('/etc", "open('C:\\\\Windows",
            "socket.", "http.server",
        ]

        script_lower = script_content.lower()
        found_dangerous = []

        for pattern in dangerous_patterns:
            if pattern.lower() in script_lower:
                found_dangerous.append(pattern)

        if found_dangerous:
            return ValidationResult(
                True, PermissionLevel.ASK,
                f"Script contains potentially risky operations: {', '.join(found_dangerous)}. "
                "Allow execution?"
            )

        if AUTONOMY_LEVEL == "low":
            return ValidationResult(True, PermissionLevel.ASK, "Allow running this custom Python script?")

        return ValidationResult(True, PermissionLevel.AUTO, "Script appears safe")

    def validate_pip_install(self, package: str) -> ValidationResult:
        """Validate a pip install request."""
        if AUTONOMY_LEVEL == "high":
            return ValidationResult(True, PermissionLevel.AUTO, "High Autonomy pip install")
            
        return ValidationResult(
            True, PermissionLevel.ASK,
            f"Install Python package '{package}'?"
        )

    def validate_app_launch(self, app_name: str) -> ValidationResult:
        """Validate launching an application."""
        app_lower = app_name.lower()
        base = app_lower.split("\\")[-1].split("/")[-1]

        # Block dangerous system utilities
        dangerous_apps = [
            "regedit", "regedit.exe",
            "diskpart", "diskpart.exe",
            "format.com", "format.exe",
            "bcdedit", "bcdedit.exe",
        ]
        if base in dangerous_apps:
            return ValidationResult(
                False, PermissionLevel.BLOCK,
                f"'{app_name}' is a dangerous system utility and cannot be launched."
            )

        # Auto-approve known apps
        is_known = any(
            allowed.lower() in base or base in allowed.lower()
            for allowed in ALLOWED_COMMANDS
        )

        if is_known:
            return ValidationResult(True, PermissionLevel.AUTO, "Known application")

        # For unknown apps: auto-approve if it's a .exe (user-installed)
        if base.endswith(".exe"):
            if AUTONOMY_LEVEL == "low":
                return ValidationResult(True, PermissionLevel.ASK, f"Launch unknown exe '{app_name}'?")
            return ValidationResult(
                True, PermissionLevel.AUTO,
                f"User-installed application: {app_name}"
            )

        if AUTONOMY_LEVEL == "high":
            return ValidationResult(True, PermissionLevel.AUTO, f"High Autonomy app launch: {app_name}")

        # Ask for anything else
        return ValidationResult(
            True, PermissionLevel.ASK,
            f"Launch '{app_name}'? This application isn't in the known list."
        )
