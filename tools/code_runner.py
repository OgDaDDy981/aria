"""
ARIA — Multi-Language Code Runner & Compiler Tool (v5.0)
Supports Python, C (gcc), and C++ (g++) inside the workspace with AST/static validation,
compilation error capture, and automated test-case verification.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from config import SCRIPT_TIMEOUT_SECONDS, WORKSPACE_DIR
from memory.logger import logger
from safety.security import Sandbox, SecurityEngine
from tools.registry import ToolResult


class CodeRunnerTool:
    DESCRIPTION = (
        "Write, compile (for C/C++ via gcc/g++), execute, and run test cases for Python, C, or C++ programs."
    )
    CAPABILITIES = ["write_code", "compile_c_cpp", "execute_python", "run_test_cases"]
    SIDE_EFFECTS = "writes_code_and_runs_local_binary"
    VERIFICATION_CAPABILITIES = ["compiler_exit_code", "test_case_stdout_assertions"]
    SAFE_TO_RETRY = True
    ACTION_SPECS = {
        "": {"summary": "Write, compile, and run code in sandbox workspace", "required_params": ["code"], "side_effects": "local_code_exec", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
    }
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": ["code"],
        "properties": {
            "language": {
                "type": "string",
                "enum": ["python", "c", "cpp"],
                "description": "Programming language (default python).",
            },
            "code": {"type": "string", "description": "Complete source code to write and test."},
            "script_name": {"type": "string", "description": "Filename inside workspace (e.g. insertion_sort.c or script.py)."},
            "description": {"type": "string", "description": "Short task description."},
            "test_cases": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "stdin": {"type": "string"},
                        "expected_stdout": {"type": "string"},
                        "args": {"type": "array", "items": {"type": "string"}},
                    },
                },
                "description": "Optional list of test cases [{stdin, expected_stdout, args}].",
            },
            "stdin": {"type": "string", "description": "Optional standard input for a single run."},
            "args": {"type": "array", "items": {"type": "string"}, "description": "Optional CLI arguments."},
        },
    }

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox
        self.security = SecurityEngine(sandbox)

    def execute(self, params: dict[str, Any]) -> ToolResult:
        code = str(params.get("code") or "")
        if not code.strip():
            return ToolResult(success=False, error="No source code provided.")

        lang = str(params.get("language") or "").lower().strip()
        script_name = str(params.get("script_name") or "").strip()
        if not lang and script_name:
            ext = Path(script_name).suffix.lower()
            lang = {".c": "c", ".cpp": "cpp", ".cc": "cpp", ".py": "python"}.get(ext, "python")
        lang = lang or "python"

        if not script_name:
            ext_map = {"python": ".py", "c": ".c", "cpp": ".cpp"}
            script_name = f"aria_program{ext_map.get(lang, '.py')}"

        # Security validation
        if lang == "python":
            sec = self.security.validate_python_code(code)
        else:
            sec = self.security.validate_c_code(code)
        if not sec.allowed:
            return ToolResult(success=False, error=sec.reason)

        script_path = self.sandbox.resolve_safe_path(script_name, default_dir=WORKSPACE_DIR)
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(code, encoding="utf-8")

        if lang == "python":
            return self._run_python(script_path, params)
        return self._compile_and_run_c(script_path, lang, params)

    @staticmethod
    def _parse_args(raw: Any) -> list[str]:
        if isinstance(raw, str):
            s = raw.strip()
            if s.startswith("["):
                try:
                    raw = json.loads(s)
                except Exception:
                    return s.split()
            else:
                return s.split() if s else []
        if isinstance(raw, list):
            return [str(a) for a in raw]
        return []

    def _run_python(self, script_path: Path, params: dict[str, Any]) -> ToolResult:
        test_cases = params.get("test_cases") or []
        stdin_val = params.get("stdin")
        args = self._parse_args(params.get("args"))

        if test_cases:
            return self._execute_test_cases([sys.executable, str(script_path)], script_path, test_cases)

        try:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            res = subprocess.run(
                [sys.executable, str(script_path), *args],
                input=stdin_val,
                capture_output=True,
                text=True,
                timeout=SCRIPT_TIMEOUT_SECONDS,
                cwd=str(script_path.parent),
                env=env,
            )
            stdout = res.stdout.strip()
            stderr = res.stderr.strip()
            if res.returncode == 0:
                return ToolResult(
                    success=True,
                    output=stdout or "Python script exited with code 0 (no stdout).",
                    data={"file_path": str(script_path), "stdout": stdout, "stderr": stderr, "return_code": 0, "source_role": "executed_source"},
                    verified=True,
                    verification_summary=f"Executed {script_path.name} with exit code 0.",
                    source_role="executed_source",
                )
            return ToolResult(
                success=False,
                error=f"Runtime error (exit {res.returncode}): {stderr or stdout}",
                data={"file_path": str(script_path), "stdout": stdout, "stderr": stderr, "return_code": res.returncode, "source_role": "executed_source"},
                source_role="executed_source",
            )
        except subprocess.TimeoutExpired:
            return ToolResult(success=False, error=f"Script timed out after {SCRIPT_TIMEOUT_SECONDS}s")

    def _compile_and_run_c(self, src_path: Path, lang: str, params: dict[str, Any]) -> ToolResult:
        compiler = shutil.which("g++" if lang == "cpp" else "gcc")
        if not compiler:
            return ToolResult(
                success=False,
                error=f"Compiler '{'g++' if lang == 'cpp' else 'gcc'}' not found on PATH.",
                data={"file_path": str(src_path)},
            )

        exe_path = src_path.with_suffix(".exe" if os.name == "nt" else ".out")
        compile_cmd = [compiler, "-Wall", "-Wextra", "-O2", str(src_path), "-o", str(exe_path)]
        logger.info(f"Compiling {src_path.name} with {Path(compiler).name}", "CODE_RUNNER")
        try:
            comp = subprocess.run(
                compile_cmd,
                capture_output=True,
                text=True,
                timeout=30,
                cwd=str(src_path.parent),
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Compilation failed to start: {e}")

        if comp.returncode != 0:
            return ToolResult(
                success=False,
                error=f"Compilation failed (exit {comp.returncode}):\n{comp.stderr.strip()}",
                data={"file_path": str(src_path), "compiled": False, "compiler_stderr": comp.stderr.strip()},
            )

        test_cases = params.get("test_cases") or []
        if test_cases:
            res = self._execute_test_cases([str(exe_path)], src_path, test_cases)
            res.data["exe_path"] = str(exe_path)
            res.data["compiled"] = True
            res.data["compiler_warnings"] = comp.stderr.strip()
            return res

        stdin_val = params.get("stdin")
        args = self._parse_args(params.get("args"))
        try:
            run_res = subprocess.run(
                [str(exe_path), *args],
                input=stdin_val,
                capture_output=True,
                text=True,
                timeout=SCRIPT_TIMEOUT_SECONDS,
                cwd=str(src_path.parent),
            )
            stdout = run_res.stdout.strip()
            stderr = run_res.stderr.strip()
            if run_res.returncode == 0:
                return ToolResult(
                    success=True,
                    output=f"Compiled {src_path.name} -> {exe_path.name} (exit 0)\nOutput:\n{stdout or '(no output)'}",
                    data={
                        "file_path": str(src_path),
                        "exe_path": str(exe_path),
                        "compiled": True,
                        "compiler_warnings": comp.stderr.strip(),
                        "stdout": stdout,
                        "stderr": stderr,
                        "return_code": 0,
                        "source_role": "executed_source",
                    },
                    verified=True,
                    verification_summary=f"Compiled and ran {src_path.name} (exit 0).",
                    source_role="executed_source",
                )
            return ToolResult(
                success=False,
                error=f"Compiled binary exited with {run_res.returncode}: {stderr or stdout}",
                data={"file_path": str(src_path), "exe_path": str(exe_path), "compiled": True, "return_code": run_res.returncode, "source_role": "executed_source"},
                source_role="executed_source",
            )
        except subprocess.TimeoutExpired:
            return ToolResult(success=False, error=f"Execution timed out after {SCRIPT_TIMEOUT_SECONDS}s")

    def _execute_test_cases(self, cmd: list[str], src_path: Path, test_cases: Any) -> ToolResult:
        if isinstance(test_cases, str) and test_cases.strip().startswith("["):
            try:
                test_cases = json.loads(test_cases)
            except Exception:
                test_cases = []
        if not isinstance(test_cases, list):
            test_cases = []
        results = []
        passed = 0
        for idx, raw_tc in enumerate(test_cases, 1):
            tc = raw_tc if isinstance(raw_tc, dict) else {"stdin": str(raw_tc)}
            stdin_val = tc.get("stdin", "")
            expected = tc.get("expected_stdout")
            tc_args = [str(a) for a in (tc.get("args") or [])]
            try:
                res = subprocess.run(
                    [*cmd, *tc_args],
                    input=stdin_val,
                    capture_output=True,
                    text=True,
                    timeout=SCRIPT_TIMEOUT_SECONDS,
                    cwd=str(src_path.parent),
                )
                out = res.stdout.strip()
                err = res.stderr.strip()
                ok = res.returncode == 0
                if ok and expected is not None:
                    norm_out = re.sub(r"[ \t]+(\r?\n|$)", r"\1", out).strip()
                    norm_exp = re.sub(r"[ \t]+(\r?\n|$)", r"\1", str(expected)).strip()
                    ok = norm_exp in norm_out
                if ok:
                    passed += 1
                results.append({"case": idx, "passed": ok, "return_code": res.returncode, "stdout": out, "stderr": err})
            except subprocess.TimeoutExpired:
                results.append({"case": idx, "passed": False, "error": "timeout"})

        all_ok = passed == len(test_cases)
        summary_lines = [f"Test suite for {src_path.name}: {passed}/{len(test_cases)} passed"]
        for r in results:
            summary_lines.append(f"  Case {r['case']}: {'PASS' if r['passed'] else 'FAIL'} -> {r.get('stdout', r.get('error', ''))[:160]}")
        return ToolResult(
            success=all_ok,
            output="\n".join(summary_lines),
            error="" if all_ok else f"Only {passed}/{len(test_cases)} test cases passed.",
            data={"file_path": str(src_path), "passed": passed, "total": len(test_cases), "cases": results},
            verified=all_ok,
            verification_summary=f"Executed {len(test_cases)} test case(s): {passed}/{len(test_cases)} passed.",
        )
