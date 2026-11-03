"""
ARIA — Permission System
High-level permission checks combining sandbox + validator.
"""

from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from safety.sandbox import Sandbox
from safety.validator import SafetyValidator, ValidationResult, PermissionLevel


class PermissionManager:
    """Unified permission management for the agent."""

    def __init__(self):
        self.sandbox = Sandbox()
        self.validator = SafetyValidator(self.sandbox)

    def check_file(self, operation: str, path: str) -> ValidationResult:
        return self.validator.validate_file_operation(operation, path)

    def check_command(self, command: str) -> ValidationResult:
        return self.validator.validate_command(command)

    def check_script(self, script: str) -> ValidationResult:
        return self.validator.validate_script_execution(script)

    def check_pip(self, package: str) -> ValidationResult:
        return self.validator.validate_pip_install(package)

    def check_app(self, app: str) -> ValidationResult:
        return self.validator.validate_app_launch(app)

    @property
    def workspace(self):
        return self.sandbox.workspace
