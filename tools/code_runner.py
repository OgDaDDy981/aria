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
import threading
import time
from pathlib import Path
from typing import Any

from config import SCRIPT_TIMEOUT_SECONDS, WORKSPACE_DIR
from core.lifecycle import lifecycle_manager
from memory.logger import logger
from safety.security import PermissionLevel, Sandbox, SecurityEngine, SideEffectCategory
from tools.registry import ToolResult

_SENSITIVE_ENV_SUBSTRS = (
    "API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL",
    "PRIVATE_KEY", "ACCESS_KEY", "OPENAI", "ANTHROPIC", "GEMINI",
    "HUGGINGFACE", "HF_", "AWS_", "AZURE_", "GITHUB_", "GOOGLE_APPLICATION",
)


def _sanitized_child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    src = env if env is not None else os.environ
    cleaned = {
        k: v for k, v in src.items()
        if not any(tok in str(k).upper() for tok in _SENSITIVE_ENV_SUBSTRS)
    }
    cleaned.setdefault("OLLAMA_NO_CLOUD", "1")
    cleaned["PYTHONIOENCODING"] = "utf-8"
    return cleaned


def _run_tracked_subprocess(
    cmd: list[str],
    *,
    cwd: str,
    timeout: float,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    name: str = "sandbox_exec",
) -> subprocess.CompletedProcess[str]:
    """Run a child command via Popen + communicate() with watcher thread (zero >64KB pipe deadlock)."""
    if lifecycle_manager.is_shutting_down:
        raise RuntimeError("ARIA is shutting down.")
    merged_env = _sanitized_child_env(env)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=merged_env,
        creationflags=flags,
        shell=False,
    )
    lifecycle_manager.register_process(proc, name, category="sandbox", dependency_key="code_runner")
    done_ev = threading.Event()
    shutdown_killed = threading.Event()

    def _watch_shutdown() -> None:
        while not done_ev.wait(0.05):
            if lifecycle_manager.is_shutting_down:
                shutdown_killed.set()
                try:
                    lifecycle_manager.stop_process(proc.pid, wait_s=1.0, respect_lease=False)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return

    watcher = threading.Thread(target=_watch_shutdown, daemon=True, name=f"watch:{name}")
    watcher.start()
    eff_timeout = max(0.5, float(timeout or 10.0))
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=eff_timeout)
        if shutdown_killed.is_set():
            raise RuntimeError("Cancelled due to ARIA shutdown.")
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout or "", stderr or "")
    except subprocess.TimeoutExpired:
        try:
            lifecycle_manager.stop_process(proc.pid, wait_s=1.5, respect_lease=False)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        raise
    finally:
        done_ev.set()
        watcher.join(timeout=0.5)
        lifecycle_manager.unregister_process(proc)


class CodeRunnerTool:
    DESCRIPTION = "Run Python, C, C++, or PowerShell code (`code` or `script_name`)."
    CAPABILITIES = ["write_code", "compile_c_cpp", "execute_python", "execute_powershell", "run_test_cases", "data_processing"]
    SIDE_EFFECTS = "writes_code_and_runs_local_binary"
    VERIFICATION_CAPABILITIES = ["compiler_exit_code", "test_case_stdout_assertions", "created_files_on_disk"]
    SAFE_TO_RETRY = True
    ACTION_SPECS = {
        "": {"summary": "Write, compile, and run code in sandbox workspace", "any_of_params": [["code", "script_name"]], "effect_category": SideEffectCategory.CODE_EXEC, "side_effects": "local_code_exec", "risk_level": "low", "permission_level": "auto", "safe_to_retry": True, "idempotency": "safe_idempotent"},
    }
    PARAMETERS_SCHEMA = {
        "type": "object",
        "required": [],
        "properties": {
            "language": {"type": "string", "enum": ["python", "c", "cpp", "powershell"]},
            "code": {"type": "string", "description": "Raw Python/C/C++/PowerShell source code (omit only if compiling an existing `script_name` file). NEVER pass shell gcc commands."},
            "script_name": {"type": "string", "description": "File path or workspace filename (e.g. e2e_fact.c, script.py, batch.ps1)."},
            "working_dir": {"type": "string", "description": "Optional sandbox working directory (Documents, Desktop, Downloads, workspace)."},
            "target_paths": {"type": "array", "items": {"type": "string"}, "description": "Optional files to snapshot for Undo before script execution."},
            "description": {"type": "string"},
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
            },
            "stdin": {"type": "string"},
            "args": {"type": "array", "items": {"type": "string"}},
        },
    }

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox
        self.security = SecurityEngine(sandbox)

    def execute(self, params: dict[str, Any]) -> ToolResult:
        if lifecycle_manager.is_shutting_down:
            return ToolResult(success=False, error="ARIA is shutting down.")
        with lifecycle_manager.dependency_lease("code_runner", owner="sandbox_exec"):
            return self._execute_locked(params)

    def _execute_locked(self, params: dict[str, Any]) -> ToolResult:
        code = str(params.get("code") or "")
        lang = str(params.get("language") or "").lower().strip()
        script_name = str(params.get("script_name") or "").strip()
        max_inspect_bytes = 1_048_576  # 1 MB hard cap to guarantee full static inspection
        if not code.strip() and script_name:
            raw_cand = self.sandbox._resolve_raw_path(script_name, default_dir=WORKSPACE_DIR)
            ok_raw, err_raw = self.sandbox.validate_path(str(raw_cand), "read")
            if not ok_raw:
                return ToolResult(success=False, error=err_raw, data={"sandbox_mode": "static_ast_only"})
            if raw_cand.exists() and raw_cand.is_file():
                try:
                    if raw_cand.stat().st_size > max_inspect_bytes:
                        return ToolResult(
                            success=False,
                            error=f"Script '{raw_cand.name}' exceeds maximum static inspection size (1 MB).",
                            data={"sandbox_mode": "static_ast_only"},
                        )
                    code = raw_cand.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    return ToolResult(success=False, error=f"Unable to read script '{raw_cand.name}': {exc}", data={"sandbox_mode": "static_ast_only"})
        if not code.strip():
            return ToolResult(success=False, error="No source code provided (pass 'code' or existing 'script_name').", data={"sandbox_mode": "static_ast_only"})
        if len(code.encode("utf-8", errors="ignore")) > max_inspect_bytes:
            return ToolResult(success=False, error="Source code exceeds maximum static inspection size (1 MB).", data={"sandbox_mode": "static_ast_only"})
        if not lang and script_name:
            ext = Path(script_name).suffix.lower()
            lang = {".c": "c", ".cpp": "cpp", ".cc": "cpp", ".py": "python", ".ps1": "powershell"}.get(ext, "python")
        lang = lang or "python"

        if not script_name:
            ext_map = {"python": ".py", "c": ".c", "cpp": ".cpp", "powershell": ".ps1"}
            script_name = f"aria_program{ext_map.get(lang, '.py')}"

        if lang in ("c", "cpp", "c++") and re.match(r"^\s*(?:gcc|g\+\+|clang(?:\+\+)?|\./[\w.\-]+)\s+", code, re.I) and "#include" not in code:
            return ToolResult(
                success=False,
                error=(
                    "Invalid C/C++ source: 'code' looks like a shell compiler invocation rather than C/C++ source code. "
                    "Pass the actual C/C++ source code in 'code' and target file in 'script_name'; code_runner compiles and executes it automatically."
                ),
            )

        # Security validation
        if lang == "powershell":
            sec = self.security.validate_powershell_code(code)
        elif lang == "python":
            sec = self.security.validate_python_code(code)
        else:
            sec = self.security.validate_c_code(code)
        if not sec.allowed:
            return ToolResult(success=False, error=sec.reason)
        if sec.permission == PermissionLevel.ASK:
            tmeta = params.get("_trusted_meta") if isinstance(params.get("_trusted_meta"), dict) else {}
            if not (tmeta.get("approved") or tmeta.get("user_approved") or tmeta.get("permission_approved")):
                return ToolResult(
                    success=False,
                    error=f"Explicit user approval required before running script: {sec.reason}",
                    data={
                        "requires_approval": True,
                        "permission": PermissionLevel.ASK,
                        "risk_level": getattr(sec, "risk_level", "medium"),
                    },
                )

        cwd_param = str(params.get("working_dir") or "").strip()
        run_cwd = self.sandbox.resolve_safe_path(cwd_param, default_dir=WORKSPACE_DIR) if cwd_param else WORKSPACE_DIR
        ok_cwd, err_cwd = self.sandbox.validate_path(str(run_cwd), "write")
        if not ok_cwd:
            return ToolResult(success=False, error=err_cwd)
        run_cwd.mkdir(parents=True, exist_ok=True)

        # Pre-change rollback snapshots for declared target_paths so Undo restores safely
        from safety.rollback import snapshot_before_overwrite
        raw_targets = params.get("target_paths") or []
        snap_count = 0
        for tp in (raw_targets if isinstance(raw_targets, list) else []):
            tp_p = self.sandbox.resolve_safe_path(str(tp), default_dir=run_cwd)
            ok_tp, err_tp = self.sandbox.validate_path(str(tp_p), "write")
            if not ok_tp:
                return ToolResult(success=False, error=err_tp)
            if snapshot_before_overwrite(tp_p, op_type="overwrite", detail=f"Pre-script snapshot ({script_name})"):
                snap_count += 1

        script_path = self.sandbox.resolve_safe_path(script_name, default_dir=WORKSPACE_DIR)
        ok_sp, err_sp = self.sandbox.validate_path(str(script_path), "write")
        if not ok_sp:
            return ToolResult(success=False, error=err_sp)
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(code, encoding="utf-8")

        if lang == "powershell":
            return self._run_powershell(script_path, params, run_cwd=run_cwd, snapshots=snap_count)
        if lang == "python":
            return self._run_python(script_path, params, run_cwd=run_cwd, snapshots=snap_count)
        return self._compile_and_run_c(script_path, lang, params, run_cwd=run_cwd)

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

    def _run_python(self, script_path: Path, params: dict[str, Any], *, run_cwd: Path | None = None, snapshots: int = 0) -> ToolResult:
        test_cases = params.get("test_cases") or []
        stdin_val = params.get("stdin")
        args = self._parse_args(params.get("args"))
        cwd = run_cwd or script_path.parent
        before_files = {p.name: p.stat().st_mtime_ns for p in cwd.iterdir() if p.is_file()} if cwd.exists() else {}

        if test_cases:
            return self._execute_test_cases([sys.executable, str(script_path)], script_path, test_cases, cwd=cwd)

        try:
            env = _sanitized_child_env()
            res = _run_tracked_subprocess(
                [sys.executable, str(script_path), *args],
                input_text=stdin_val,
                timeout=SCRIPT_TIMEOUT_SECONDS,
                cwd=str(cwd),
                env=env,
                name=f"python:{script_path.name}",
            )
            stdout = res.stdout.strip()
            stderr = res.stderr.strip()
            changed_files = [
                str(p) for p in cwd.iterdir()
                if p.is_file() and (p.name not in before_files or p.stat().st_mtime_ns != before_files[p.name])
            ] if cwd.exists() else []
            if res.returncode == 0:
                return ToolResult(
                    success=True,
                    output=stdout or "Python script exited with code 0 (no stdout).",
                    data={
                        "file_path": str(script_path),
                        "stdout": stdout,
                        "stderr": stderr,
                        "return_code": 0,
                        "changed_files": changed_files,
                        "rollback_snapshots": snapshots,
                        "source_role": "executed_source",
                        "sandbox_mode": "static_ast_only",
                    },
                    verified=True,
                    verification_summary=f"Executed {script_path.name} with exit code 0.",
                    source_role="executed_source",
                )
            return ToolResult(
                success=False,
                error=f"Runtime error (exit {res.returncode}): {stderr or stdout}",
                data={"file_path": str(script_path), "stdout": stdout, "stderr": stderr, "return_code": res.returncode, "source_role": "executed_source", "sandbox_mode": "static_ast_only"},
                source_role="executed_source",
            )
        except subprocess.TimeoutExpired:
            return ToolResult(success=False, error=f"Script timed out after {SCRIPT_TIMEOUT_SECONDS}s")
        except (RuntimeError, OSError) as e:
            return ToolResult(success=False, error=f"Python execution failed: {e}")

    def _run_powershell(self, script_path: Path, params: dict[str, Any], *, run_cwd: Path | None = None, snapshots: int = 0) -> ToolResult:
        ps_exe = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
        if not ps_exe:
            return ToolResult(success=False, error="PowerShell executable not found on host.")
        cwd = run_cwd or script_path.parent
        before_files = {p.name: p.stat().st_mtime_ns for p in cwd.iterdir() if p.is_file()} if cwd.exists() else {}
        args = self._parse_args(params.get("args"))
        try:
            res = _run_tracked_subprocess(
                [ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script_path), *args],
                input_text=params.get("stdin"),
                timeout=SCRIPT_TIMEOUT_SECONDS,
                cwd=str(cwd),
                name=f"powershell:{script_path.name}",
            )
            stdout = res.stdout.strip()
            stderr = res.stderr.strip()
            changed_files = [
                str(p) for p in cwd.iterdir()
                if p.is_file() and (p.name not in before_files or p.stat().st_mtime_ns != before_files[p.name])
            ] if cwd.exists() else []
            if res.returncode == 0:
                return ToolResult(
                    success=True,
                    output=stdout or f"PowerShell script '{script_path.name}' exited with code 0.",
                    data={
                        "file_path": str(script_path),
                        "stdout": stdout,
                        "stderr": stderr,
                        "return_code": 0,
                        "changed_files": changed_files,
                        "rollback_snapshots": snapshots,
                        "source_role": "executed_source",
                        "sandbox_mode": "static_ast_only",
                    },
                    verified=True,
                    verification_summary=f"Executed {script_path.name} cleanly (exit 0).",
                    source_role="executed_source",
                )
            return ToolResult(
                success=False,
                error=f"PowerShell failed (exit {res.returncode}): {stderr or stdout}",
                data={"file_path": str(script_path), "stdout": stdout, "stderr": stderr, "return_code": res.returncode, "sandbox_mode": "static_ast_only"},
            )
        except subprocess.TimeoutExpired:
            return ToolResult(success=False, error=f"PowerShell script timed out after {SCRIPT_TIMEOUT_SECONDS}s")
        except (RuntimeError, OSError) as e:
            return ToolResult(success=False, error=f"PowerShell execution failed: {e}")

    def _compile_and_run_c(self, src_path: Path, lang: str, params: dict[str, Any], *, run_cwd: Path | None = None) -> ToolResult:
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
            comp = _run_tracked_subprocess(
                compile_cmd,
                timeout=30,
                cwd=str(src_path.parent),
                name=f"compile:{src_path.name}",
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Compilation failed to start: {e}")

        if comp.returncode != 0:
            return ToolResult(
                success=False,
                error=f"Compilation failed (exit {comp.returncode}):\n{comp.stderr.strip()}",
                data={"file_path": str(src_path), "compiled": False, "compiler_stderr": comp.stderr.strip()},
            )

        cwd = run_cwd or src_path.parent
        test_cases = params.get("test_cases") or []
        if test_cases:
            res = self._execute_test_cases([str(exe_path)], src_path, test_cases, cwd=cwd)
            res.data["exe_path"] = str(exe_path)
            res.data["compiled"] = True
            res.data["compiler_warnings"] = comp.stderr.strip()
            return res

        stdin_val = params.get("stdin")
        args = self._parse_args(params.get("args"))
        try:
            run_res = _run_tracked_subprocess(
                [str(exe_path), *args],
                input_text=stdin_val,
                timeout=SCRIPT_TIMEOUT_SECONDS,
                cwd=str(cwd),
                name=f"bin:{exe_path.name}",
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
                        "sandbox_mode": "static_ast_only",
                    },
                    verified=True,
                    verification_summary=f"Compiled and ran {src_path.name} (exit 0).",
                    source_role="executed_source",
                )
            return ToolResult(
                success=False,
                error=f"Compiled binary exited with {run_res.returncode}: {stderr or stdout}",
                data={"file_path": str(src_path), "exe_path": str(exe_path), "compiled": True, "return_code": run_res.returncode, "source_role": "executed_source", "sandbox_mode": "static_ast_only"},
                source_role="executed_source",
            )
        except subprocess.TimeoutExpired:
            return ToolResult(success=False, error=f"Execution timed out after {SCRIPT_TIMEOUT_SECONDS}s")
        except (RuntimeError, OSError) as e:
            return ToolResult(success=False, error=f"Binary execution failed: {e}")

    def _execute_test_cases(self, cmd: list[str], src_path: Path, test_cases: Any, *, cwd: Path | None = None) -> ToolResult:
        if isinstance(test_cases, str):
            stripped = test_cases.strip()
            if not stripped.startswith("["):
                return ToolResult(success=False, error="Invalid test_cases JSON array.")
            try:
                test_cases = json.loads(stripped)
            except Exception as exc:
                return ToolResult(success=False, error=f"Corrupt test_cases JSON: {exc}")
        if not isinstance(test_cases, list) or not test_cases:
            return ToolResult(success=False, error="Empty or invalid test_cases list.")
        run_dir = cwd or src_path.parent
        results = []
        passed = 0
        for idx, raw_tc in enumerate(test_cases, 1):
            tc = raw_tc if isinstance(raw_tc, dict) else {"stdin": str(raw_tc)}
            stdin_val = tc.get("stdin", "")
            expected = tc.get("expected_stdout")
            tc_args = [str(a) for a in (tc.get("args") or [])]
            try:
                res = _run_tracked_subprocess(
                    [*cmd, *tc_args],
                    input_text=stdin_val,
                    timeout=SCRIPT_TIMEOUT_SECONDS,
                    cwd=str(run_dir),
                    name=f"testcase:{src_path.name}#{idx}",
                )
                out = res.stdout.strip()
                err = res.stderr.strip()
                ok = res.returncode == 0
                if ok and expected is not None:
                    norm_out = re.sub(r"[ \t]+(\r?\n|$)", r"\1", out.replace("\r\n", "\n")).strip()
                    norm_exp = re.sub(r"[ \t]+(\r?\n|$)", r"\1", str(expected).replace("\r\n", "\n")).strip()
                    ok = norm_out == norm_exp
                if ok:
                    passed += 1
                results.append({"case": idx, "passed": ok, "return_code": res.returncode, "stdout": out, "stderr": err})
            except subprocess.TimeoutExpired:
                results.append({"case": idx, "passed": False, "error": "timeout"})
            except (RuntimeError, OSError) as exc:
                results.append({"case": idx, "passed": False, "error": str(exc)})

        all_ok = passed == len(test_cases)
        summary_lines = [f"Test suite for {src_path.name}: {passed}/{len(test_cases)} passed"]
        for r in results:
            summary_lines.append(f"  Case {r['case']}: {'PASS' if r['passed'] else 'FAIL'} -> {r.get('stdout', r.get('error', ''))[:160]}")
        return ToolResult(
            success=all_ok,
            output="\n".join(summary_lines),
            error="" if all_ok else f"Only {passed}/{len(test_cases)} test cases passed.",
            data={"file_path": str(src_path), "passed": passed, "total": len(test_cases), "cases": results, "sandbox_mode": "static_ast_only"},
            verified=all_ok,
            verification_summary=f"Executed {len(test_cases)} test case(s): {passed}/{len(test_cases)} passed.",
        )
