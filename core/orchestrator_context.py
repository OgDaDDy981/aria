"""ARIA Orchestrator Context Isolation, Compaction, Routines & Telemetry Mixin (Phase 1 Modular)."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from config import DOCUMENTS_DIR, REACT_MAX_CONSECUTIVE_ERRORS, REACT_MAX_ITERATIONS, SCREENSHOT_TEMP_DIR
from core.canvas_schema import (
    COMPONENT_REGISTRY,
    get_component_capabilities,
    normalize_component_type,
    parse_mermaid_pie_spec,
    parse_mermaid_to_flowchart_spec,
    validate_response_blocks,
    validate_visual_component,
)
from core.content_validator import ContentValidator, sanitize_model_output
from core.contracts import (
    DeliverableType,
    FailureCategory,
    IntentCategory,
    OutcomeStatus,
    ResponseMode,
    RouteConfidence,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
    VisualizationFamily,
)
from core.intent import (
    DocumentRequestSpec,
    IntentDecision,
    build_task_contract,
    classify_intent,
    detect_document_request,
    detect_domain_ambiguity,
    generate_smart_filename,
    is_document_followup,
    normalize_informal_command,
)
from core.orchestrator_types import (
    CHAT_SYSTEM_PROMPT,
    ORCHESTRATOR_SYSTEM_PROMPT,
    ExecutionResult,
    _ExecutionContext,
    _friendly_error_summary,
    _orch_db_proxy as db,
)
from core.prompts import EXECUTION_ORCHESTRATOR_PROMPT, build_chat_system_prompt
from core.recovery import RecoveryEngine, classify_failure
from core.task_manager import TaskState
from core.verifier import (
    VerificationEngine,
    VerificationReport,
    _component_has_valid_payload,
    verify_visual_contract_alignment,
)
from memory.logger import logger
from models.base_client import LLMResponse
from safety.secrets import redact_secrets, redact_structured
from safety.security import AuthorizationLedger, PermissionLevel, SecurityEngine, SideEffectCategory, classify_action_effect
from tools.registry import ToolRegistry, ToolResult


class OrchestratorContextMixin:
    """ARIA Orchestrator Context Isolation, Compaction, Routines & Telemetry Mixin (Phase 1 Modular)."""

    @classmethod
    def _attachment_context_preview(cls, attachments: list[dict[str, Any]]) -> str:
        """Backward-compatible wrapper returning structured extracted document grounding text."""
        return cls._extract_attachment_bundle(attachments).get("context_text", "")


    @staticmethod
    def _classify_llm_failure(resp: Any) -> str:
        """Classify LLMResponse failures or length truncations into standard FailureCategory values."""
        if resp is None:
            return FailureCategory.MODEL_INFERENCE
        if getattr(resp, "user_cancelled", False):
            return ""
        if not getattr(resp, "success", True):
            err_low = str(getattr(resp, "error", "") or "").lower()
            if "timeout" in err_low or "timed out" in err_low:
                return FailureCategory.INFERENCE_TIMEOUT
            if any(k in err_low for k in ("context", "num_ctx", "token limit", "exceeds", "too long", "overflow")):
                return FailureCategory.CONTEXT_OVERFLOW
            return FailureCategory.MODEL_INFERENCE
        if bool(getattr(resp, "truncated", False) or getattr(resp, "done_reason", "") == "length"):
            return FailureCategory.GENERATION_TRUNCATED
        return ""


    def _inference_profile_dict(
        self,
        task_demand: str = "normal",
        ctx_override: Optional[int] = None,
    ) -> dict[str, Any]:
        """Extract the profile dict from `inference.get_profile_config()` (handles optional tier args safely)."""
        try:
            fn = getattr(self.inference, "get_profile_config", None)
            if not callable(fn):
                return {}
            import inspect
            sig = inspect.signature(fn)
            kw: dict[str, Any] = {}
            if "task_demand" in sig.parameters:
                kw["task_demand"] = task_demand
            if "ctx_override" in sig.parameters and ctx_override is not None:
                kw["ctx_override"] = ctx_override
            res = fn(**kw)
            if isinstance(res, tuple):
                for item in res:
                    if isinstance(item, dict):
                        return dict(item)
                return {}
            return dict(res) if isinstance(res, dict) else {}
        except Exception:
            return {}


    @staticmethod
    def _push_activity(ctx: _ExecutionContext, emit: Callable[[dict[str, Any]], None], label: str, status: str = "completed", detail: str = "") -> None:
        item = {"label": label, "status": status, "detail": detail, "timestamp": round(time.time(), 2)}
        if ctx.activity and ctx.activity[-1]["label"] == label and ctx.activity[-1]["status"] == "running":
            ctx.activity[-1] = item
        else:
            ctx.activity.append(item)
        emit({"type": "activity_update", "latest": item, "items": list(ctx.activity)})


    @staticmethod
    def _is_trace_enabled() -> bool:
        import os

        if os.environ.get("ARIA_TRACE_PIPELINE", "").strip().lower() in ("1", "true", "yes"):
            return True
        try:
            return bool(db.get_pref("trace_pipeline", False))
        except Exception:
            return False


    @classmethod
    def _write_diagnostic_trace(cls, event: dict[str, Any]) -> None:
        """Opt-in bounded, redacted local pipeline diagnostics (disabled by default)."""
        if not cls._is_trace_enabled():
            return
        try:
            from config import LOGS_DIR
            from memory.logger import redact_sensitive

            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            trace_file = LOGS_DIR / "pipeline_trace.jsonl"
            if trace_file.exists() and trace_file.stat().st_size > 1_048_576:
                backup = LOGS_DIR / "pipeline_trace.1.jsonl"
                trace_file.replace(backup)
            sanitized = redact_sensitive(json.dumps(event, default=str, ensure_ascii=False))
            with trace_file.open("a", encoding="utf-8") as fh:
                fh.write(sanitized[:8000] + "\n")
        except Exception:
            pass


    @staticmethod
    def _should_consume_clarification(reply: str, choices: list[str]) -> bool:
        """Accept a clarification reply when it answers choices OR supplies free-text detail for open clarifications."""
        s = (reply or "").strip()
        if not s:
            return False
        low = s.lower()
        if re.search(r"\b(?:cancel|nevermind|never\s+mind|stop|ignore\s+that|forget\s+it)\b", low):
            return False
        if not choices:
            if s.endswith("?"):
                return False
            if re.fullmatch(r"(?:hi|hello|hey|yo|thanks|thank\s+you|bye|goodbye)[!. ]*", low):
                return False
            if re.match(r"^(?:open|launch|play|calculate|delete|uninstall|shutdown)\s+\S+", low):
                return False
            return True
        if s.isascii() and s.isdigit() and 1 <= int(s) <= len(choices):
            return True
        clar_stop = {
            "this", "that", "with", "from", "what", "which", "about", "into", "your",
            "have", "will", "would", "could", "should", "then", "than", "them", "they",
            "there", "here", "option", "choice", "love", "like", "want", "need",
        }
        reply_words = {w for w in re.findall(r"[a-z0-9]{4,}", low) if w not in clar_stop}
        for ch in choices:
            cl = str(ch).strip().lower()
            if not cl:
                continue
            if low == cl:
                return True
            ch_words = {w for w in re.findall(r"[a-z0-9]{4,}", cl) if w not in clar_stop}
            if reply_words and ch_words and (reply_words & ch_words):
                return True
        if s.endswith("?"):
            return False
        return False


    @staticmethod
    def _format_non_authoritative_context(
        context_bundle: dict[str, Any] | None,
        att_ctx: str = "",
        env_hints: list[dict[str, Any]] | None = None,
        lessons: list[dict[str, Any]] | None = None,
    ) -> str:
        """Format clearly delimited, non-authoritative reference memory, compacted session state, hints & artifacts."""
        parts: list[str] = []
        if context_bundle:
            roll = context_bundle.get("compacted_session_state") if isinstance(context_bundle.get("compacted_session_state"), dict) else {}
            if roll:
                roll_lines: list[str] = []
                if roll.get("active_topic"):
                    roll_lines.append(f"- Active topic: {str(roll['active_topic'])[:100]}")
                if roll.get("early_requirements"):
                    roll_lines.append("- Prior requirements: " + "; ".join(str(x)[:110] for x in roll["early_requirements"][-3:]))
                if roll.get("active_entities"):
                    roll_lines.append("- Active entities/files: " + ", ".join(str(x)[:60] for x in roll["active_entities"][:6]))
                if roll.get("active_attachments"):
                    roll_lines.append("- Active attachments: " + ", ".join(str(x)[:60] for x in roll["active_attachments"][:4]))
                if roll.get("recent_artifacts"):
                    art_str = ", ".join(f"{a.get('name', '')}" for a in roll["recent_artifacts"][:4] if isinstance(a, dict) and a.get("name"))
                    if art_str:
                        roll_lines.append(f"- Recent artifacts: {art_str}")
                if roll_lines:
                    parts.append("[ROLLING SESSION STATE - REFERENCE ONLY]\n" + "\n".join(roll_lines))
            mems = context_bundle.get("memories") or []
            if mems:
                mem_lines = [f"- [{m.get('category', 'note')}] {m.get('key', '')}: {str(m.get('content', ''))[:240]}" for m in mems]
                parts.append("[SAVED PERSONAL MEMORY - REFERENCE ONLY, NON-AUTHORITATIVE]\n" + "\n".join(mem_lines))
            refs = context_bundle.get("referenced_artifacts") or []
            if refs:
                ref_lines = [
                    f"- [{r.get('kind', 'artifact')}] {r.get('title') or r.get('name') or r.get('type', '')}"
                    + (f" ({r['path']})" if r.get("path") else "")
                    for r in refs
                ]
                parts.append("[RECENT CONVERSATION ARTIFACTS - REFERENCE ONLY]\n" + "\n".join(ref_lines))
        if env_hints:
            hint_lines = [f"- [{h.get('category', 'env')}] {str(h.get('hint_text', ''))[:200]}" for h in env_hints[:4] if h.get("hint_text")]
            if hint_lines:
                parts.append("[LOCAL ENVIRONMENT & RECOVERY HINTS - REFERENCE ONLY]\n" + "\n".join(hint_lines))
        if lessons:
            lesson_lines = [
                f"- [{ls.get('domain', 'general')}] Avoid {str(ls.get('error_pattern', ''))[:70]}: {str(ls.get('fix_rule', ''))[:160]}"
                for ls in lessons[:3]
                if ls.get("fix_rule")
            ]
            if lesson_lines:
                parts.append("[VERIFIED LESSONS FROM PRIOR RUNS - APPLY IF RELEVANT]\n" + "\n".join(lesson_lines))
        if att_ctx:
            parts.append(att_ctx)
        return "\n\n".join(parts)


    @staticmethod
    def _render_context_snippet_from_bundle(bundle: dict[str, Any] | None) -> str:
        """Render clean reference snippet from an already-fetched context bundle without re-querying DB."""
        if not isinstance(bundle, dict):
            return ""
        parts: list[str] = []
        relevant = bundle.get("memories") or []
        if relevant:
            mem_lines = [f"- [{m.get('category', 'note')}] {m.get('key', '')}: {str(m.get('content', ''))[:240]}" for m in relevant]
            parts.append("SAVED PERSONAL MEMORY:\n" + "\n".join(mem_lines))
        refs = bundle.get("referenced_artifacts") or []
        if refs:
            ref_lines = [
                f"- [{r.get('kind', 'artifact')}] {r.get('title') or r.get('name') or r.get('type', '')}"
                + (f" ({r['type']})" if r.get("type") else "")
                for r in refs
            ]
            parts.append("REFERENCED CONVERSATION ARTIFACTS:\n" + "\n".join(ref_lines))
        hist = bundle.get("history_messages") or []
        if hist:
            msg_lines = []
            for m in hist:
                t_hint = f" [Topic: {m['topic']}]" if m.get("topic") else ""
                msg_lines.append(f"{str(m.get('role', 'user')).upper()}{t_hint}: {m.get('content', '')}")
            parts.append("THREAD HISTORY:\n" + "\n".join(msg_lines))
        return "\n\n".join(parts)


    @staticmethod
    def _isolate_context_for_contract(
        command: str,
        contract: TaskContract,
        context_bundle: dict[str, Any] | None,
        *,
        attachments_inherited: bool = False,
        clarification_consumed: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, str]], list[dict[str, Any]]]:
        """
        Separate persistent conversation history from the active task's relevant context.
        Returns (isolated_bundle, scoped_history_messages, context_references).
        Never deletes persistent history; prevents cross-topic leakage (e.g. math explanation into browser automation).
        """
        bundle = dict(context_bundle or {})
        raw_hist = list(bundle.get("history_messages") or [])
        raw_refs = list(bundle.get("referenced_artifacts") or [])
        raw_mems = list(bundle.get("memories") or [])
        prior_doc = bundle.get("prior_document_context") if isinstance(bundle.get("prior_document_context"), dict) else {}

        cmd = (command or "").strip()
        cmd_l = cmd.lower()

        is_troubleshooting = bool(
            re.search(
                r"\b(?:retry|try\s+again|why\s+did\s+(?:that|it|the\s+task|that\s+previous\s+task)\s+fail|"
                r"what\s+went\s+wrong|fix\s+(?:the\s+)?(?:error|failure|crash)|"
                r"debug\s+(?:previous|last|earlier)|troubleshoot)\b",
                cmd_l,
            )
        )
        references_prior = bool(
            contract.resolved_context_topic
            or clarification_consumed
            or re.search(
                r"\b(?:above|previous|prior|earlier|that\s+(?:graph|chart|plot|diagram|file|document|doc|pdf|script|code|message|chat|tab|window)|last\s+(?:response|output|file|pdf|chart|message)|same\s+(?:topic|file|chat|chart))\b",
                cmd_l,
            )
        )

        op_stopwords = {
            "the", "and", "for", "with", "that", "this", "from", "into", "onto", "about", "what", "how", "why",
            "when", "where", "which", "please", "can", "you", "could", "would", "open", "launch", "start",
            "send", "msg", "message", "chat", "named", "names", "called", "will", "here", "make", "create",
            "write", "type", "click", "press", "save", "read", "run", "compile", "tell", "give", "show",
            "explain", "file", "app", "site", "web", "browser", "desktop", "window", "tab", "aria", "then",
            "dont", "don't", "not", "only", "prepare", "type", "draft", "now", "just",
        }

        def _extract_tokens(text: str) -> set[str]:
            toks = set()
            for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9_.\-]{2,}", (text or "").lower()):
                if t not in op_stopwords:
                    toks.add(t)
                    if "." in t:
                        for part in t.split("."):
                            if len(part) >= 3 and part not in op_stopwords:
                                toks.add(part)
            return toks

        is_operational = (
            contract.action_mode in ("executable", "preparation")
            or contract.intent in (
                IntentCategory.COMMUNICATION,
                IntentCategory.BROWSER_OPERATION,
                IntentCategory.DESKTOP_OPERATION,
                IntentCategory.FILE_MANAGEMENT,
                IntentCategory.CODE_EXECUTION,
                IntentCategory.MEDIA_PLAYBACK,
                IntentCategory.WEB_RESEARCH,
                IntentCategory.COMBINED_WORKFLOW,
            )
        )

        refs_recorded: list[dict[str, Any]] = []

        # Case 1: Inherited PDF / document follow-up after intervening unrelated tasks
        if attachments_inherited and prior_doc and not references_prior:
            p_tid = str(prior_doc.get("task_id") or "")
            doc_tokens = _extract_tokens(
                " ".join(
                    [str(prior_doc.get("command") or ""), str(prior_doc.get("topic") or "")]
                    + [str(a.get("name") or "") for a in (prior_doc.get("attachments") or [])]
                )
            )
            kept_hist = []
            for m in raw_hist:
                mtok = _extract_tokens(f"{m.get('topic', '')} {m.get('content', '')}")
                same_doc_task = bool(p_tid and str(m.get("task_id") or "") == p_tid)
                same_att = bool(m.get("attachments"))
                if same_doc_task or same_att or len(mtok & doc_tokens) >= 2:
                    kept_hist.append(m)
            kept_refs = [r for r in raw_refs if (_extract_tokens(f"{r.get('title', '')} {r.get('name', '')}") & doc_tokens)]
            kept_mems = [m for m in raw_mems if (_extract_tokens(f"{m.get('key', '')} {m.get('content', '')}") & doc_tokens)]
            bundle["history_messages"] = kept_hist
            bundle["referenced_artifacts"] = kept_refs
            bundle["memories"] = kept_mems
            refs_recorded.append({
                "kind": "document_continuity",
                "task_id": p_tid,
                "kept_turns": len(kept_hist),
                "dropped_turns": max(0, len(raw_hist) - len(kept_hist)),
            })
            return bundle, [{"role": m["role"], "content": m["content"]} for m in kept_hist], refs_recorded

        # Case 2: Standalone operational task without anaphoric/troubleshooting references -> strict target isolation
        if is_operational and not references_prior and not is_troubleshooting:
            from urllib.parse import urlparse
            target_tokens: set[str] = set()
            exact_targets: set[str] = set()
            structured_vals = [
                str(contract.target_resource or ""),
                str(contract.service or ""),
                str(contract.application or ""),
            ] + [
                str(e.raw_text or "")
                for e in (contract.entities or [])
                if e.entity_type in ("domain", "url", "service", "application", "recipient", "file_path", "filename")
            ]
            for val in structured_vals:
                v_clean = val.strip().lower()
                if not v_clean:
                    continue
                exact_targets.add(v_clean)
                if v_clean.startswith(("http://", "https://")):
                    p = urlparse(v_clean)
                    if p.netloc:
                        exact_targets.add(p.netloc)
                    for seg in (p.path or "").split("/"):
                        if len(seg) >= 3 and seg not in op_stopwords:
                            target_tokens.add(seg)
                else:
                    target_tokens |= {t for t in _extract_tokens(v_clean) if t not in {"http", "https", "www", "127"}}

            kept_hist = []
            for m in raw_hist:
                hdr_txt = " ".join(
                    [str(m.get("topic") or "")]
                    + [str(a.get("name") or "") for a in (m.get("attachments") or []) if isinstance(a, dict)]
                )
                content_l = str(m.get("content") or "").lower()
                # Direct match ONLY if exact URL/domain/target appears on word boundaries OR topic/attachment shares structured operational target
                exact_hit = any(
                    len(et) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(et)}(?![a-z0-9])", content_l)
                    for et in exact_targets
                )
                hdr_toks = _extract_tokens(hdr_txt)
                if exact_hit or (target_tokens and (hdr_toks & target_tokens)):
                    kept_hist.append(m)
            kept_refs = [
                r for r in raw_refs
                if (target_tokens or exact_targets)
                and (
                    (_extract_tokens(f"{r.get('title', '')} {r.get('name', '')} {r.get('topic', '')}") & target_tokens)
                    or any(
                        len(et) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(et)}(?![a-z0-9])", f"{r.get('title', '')} {r.get('name', '')}".lower())
                        for et in exact_targets
                    )
                )
            ]
            kept_mems = [
                m for m in raw_mems
                if (target_tokens or exact_targets)
                and (
                    (_extract_tokens(f"{m.get('key', '')} {m.get('content', '')}") & target_tokens)
                    or any(
                        len(et) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(et)}(?![a-z0-9])", f"{m.get('key', '')} {m.get('content', '')}".lower())
                        for et in exact_targets
                    )
                )
            ]
            bundle["history_messages"] = kept_hist
            bundle["referenced_artifacts"] = kept_refs
            bundle["memories"] = kept_mems
            bundle["compacted_session_state"] = {}
            refs_recorded.append({
                "kind": "operational_topic_isolated",
                "kept_turns": len(kept_hist),
                "dropped_turns": max(0, len(raw_hist) - len(kept_hist)),
            })
            return bundle, [{"role": m["role"], "content": m["content"]} for m in kept_hist], refs_recorded

        # Case 3: Pure conversational / knowledge / visual topic switch
        if not references_prior and not is_troubleshooting and raw_hist:
            cmd_tokens = _extract_tokens(f"{contract.topic} {contract.subject} {cmd}")
            last_topic = str(bundle.get("last_valid_topic") or bundle.get("latest_assistant_topic") or "").strip()
            last_tokens = _extract_tokens(last_topic)
            if not last_tokens and raw_hist:
                last_tokens = _extract_tokens(str(raw_hist[-1].get("content") or "")[:300])
            topic_switched = bool(
                cmd_tokens and last_tokens and not (cmd_tokens & last_tokens) and len(cmd.split()) >= 4
            )
            if topic_switched:
                kept_hist = [
                    m for m in raw_hist[-6:]
                    if (_extract_tokens(f"{m.get('topic', '')} {m.get('content', '')}") & cmd_tokens)
                ]
                kept_refs = [
                    r for r in raw_refs
                    if (_extract_tokens(f"{r.get('title', '')} {r.get('name', '')} {r.get('topic', '')}") & cmd_tokens)
                ]
                bundle["history_messages"] = kept_hist
                bundle["referenced_artifacts"] = kept_refs
                bundle["compacted_session_state"] = {}
                refs_recorded.append({
                    "kind": "chat_topic_switched",
                    "kept_turns": len(kept_hist),
                    "dropped_turns": max(0, len(raw_hist) - len(kept_hist)),
                })
                return bundle, [{"role": m["role"], "content": m["content"]} for m in kept_hist], refs_recorded

        refs_recorded.append({
            "kind": "thread_retained",
            "kept_turns": len(raw_hist),
            "dropped_turns": 0,
        })
        return bundle, [{"role": m["role"], "content": m["content"]} for m in raw_hist], refs_recorded


    @staticmethod
    def _update_op_context(ctx: _ExecutionContext, tool_name: str, params: dict[str, Any], res: ToolResult) -> None:
        """Update structured runtime observation state from latest tool output cleanly."""
        data = res.data if isinstance(res.data, dict) else {}
        ctx_upd = res.context_updates if isinstance(res.context_updates, dict) else {}
        prev_el_map = dict(ctx.op_context.get("interactive_elements") or {}) if isinstance(ctx.op_context.get("interactive_elements"), dict) else {}
        prev_url = str(ctx.op_context.get("url") or "")
        new_url = str(data.get("current_url") or ctx_upd.get("current_url") or data.get("url") or ctx_upd.get("url") or "")
        if new_url and prev_url and new_url != prev_url:
            for stale_k in ("active_chat_header", "verified_target", "recipient", "staged_payload", "message_prepared", "page_is_messaging_or_form", "focused_is_composer", "focused_is_form", "focused_is_search", "focused_known"):
                ctx.op_context.pop(stale_k, None)
        for k in ("current_url", "page_state", "url", "origin", "title"):
            v = data.get(k) or ctx_upd.get(k)
            if v:
                if k in ("current_url", "url"):
                    ctx.op_context["url"] = str(v)
                    ctx.op_context["current_url"] = str(v)
                    try:
                        from urllib.parse import urlparse
                        parsed = urlparse(str(v))
                        if parsed.scheme and parsed.netloc:
                            ctx.op_context["origin"] = f"{parsed.scheme}://{parsed.netloc}".lower()
                    except Exception:
                        pass
                else:
                    ctx.op_context[k] = v
        if tool_name == "desktop_automation":
            if params.get("app_name"):
                ctx.op_context["app_name"] = str(params["app_name"])
            if data.get("window_title"):
                ctx.op_context["window_title"] = str(data["window_title"])
            if params.get("recipient"):
                ctx.op_context["recipient"] = str(params["recipient"])
            if isinstance(data.get("elements"), list):
                d_map: dict[str, dict[str, Any]] = {}
                labeled_d = 0
                for el in data["elements"]:
                    if isinstance(el, dict) and el.get("id"):
                        did = str(el["id"]).lstrip("@")
                        d_map[did] = el
                        d_map[f"@{did}"] = el
                        if str(el.get("name") or "").strip() and not str(el.get("name") or "").startswith("("):
                            labeled_d += 1
                if d_map:
                    ctx.op_context["desktop_controls"] = d_map
                ctx.op_context["last_labeled_desktop_refs"] = int(data.get("labeled_control_count") if data.get("labeled_control_count") is not None else labeled_d)
        if data.get("chat_state") and isinstance(data["chat_state"], dict):
            cs = data["chat_state"]
            hdr = cs.get("active_header") or cs.get("header")
            if hdr:
                ctx.op_context["active_chat_header"] = str(hdr)
                ctx.op_context["verified_target"] = str(hdr)
                ctx.op_context["page_is_messaging_or_form"] = True
            if cs.get("selected_chat"):
                ctx.op_context["recipient"] = str(cs["selected_chat"])
        if isinstance(data.get("interactive_elements"), list):
            el_map: dict[str, dict[str, Any]] = {}
            has_send_or_submit = False
            has_textbox = False
            labeled_b = 0
            for el in data["interactive_elements"]:
                if isinstance(el, dict) and el.get("id"):
                    eid = str(el["id"]).lstrip("@")
                    el_map[eid] = el
                    el_map[f"@{eid}"] = el
                    if eid.startswith("e") and eid[1:].isdigit():
                        el_map[f"el-{eid[1:]}"] = el
                    elif eid.startswith("el-") and eid[3:].isdigit():
                        el_map[f"e{eid[3:]}"] = el
                    ename = str(el.get("name") or "").lower()
                    if str(el.get("name") or "").strip() and not str(el.get("name") or "").startswith("("):
                        labeled_b += 1
                    erole = str(el.get("role") or "").lower()
                    if any(w in ename for w in ("send", "submit", "post", "publish", "reply")):
                        has_send_or_submit = True
                    if erole == "textbox" or el.get("editable"):
                        has_textbox = True
            ctx.op_context["interactive_elements"] = el_map
            ctx.op_context["last_labeled_browser_refs"] = labeled_b
            if has_send_or_submit and has_textbox:
                ctx.op_context["page_is_messaging_or_form"] = True
        if isinstance(data.get("media_state"), dict):
            ms_ctx = dict(data["media_state"])
            ctx.op_context["media_state"] = ms_ctx
            ctx.op_context["has_active_player"] = bool(ms_ctx.get("has_media"))
        elif "has_active_player" in data:
            ctx.op_context["has_active_player"] = bool(data["has_active_player"])
        if data.get("page_kind"):
            ctx.op_context["page_kind"] = str(data["page_kind"])
        if isinstance(data.get("post_click_delta"), dict):
            ctx.op_context["last_post_click_delta"] = dict(data["post_click_delta"])
        if tool_name == "browser_control" and data.get("dead_click"):
            u_dead = str(data.get("url_before") or data.get("url") or ctx.op_context.get("url") or "")
            raw_ref = str(data.get("target_ref") or params.get("element_id") or params.get("ref") or "").strip().strip("[]").lstrip("@")
            if raw_ref.startswith("el-") and raw_ref[3:].isdigit():
                raw_ref = "e" + raw_ref[3:]
            if u_dead and raw_ref:
                dead_map = ctx.op_context.setdefault("dead_browser_refs", {})
                if isinstance(dead_map, dict):
                    dead_map.setdefault(u_dead, set()).add(raw_ref)
        if isinstance(data.get("marks"), list) or isinstance(data.get("som_marks"), list):
            ctx.op_context["som_marks"] = list(data.get("marks") or data.get("som_marks") or [])
        foc = data.get("focused")
        if isinstance(foc, dict) and (foc.get("role") or foc.get("tag") or foc.get("id") or foc.get("name")):
            ctx.op_context["focused_known"] = True
            is_search = bool(foc.get("is_search"))
            is_edit = bool(foc.get("is_editable"))
            fname = str(foc.get("name") or "").lower()
            ctx.op_context["focused_is_search"] = is_search
            ctx.op_context["focused_is_form"] = is_edit and not is_search
            ctx.op_context["focused_is_composer"] = is_edit and not is_search and (
                bool(ctx.op_context.get("page_is_messaging_or_form"))
                or any(w in fname for w in ("message", "chat", "reply", "comment", "post", "composer"))
            )
        if tool_name == "browser_control":
            b_act = str(params.get("action") or "").lower()
            ref_k = str(data.get("target_ref") or params.get("element_id") or params.get("ref") or "").strip().strip("[]").lstrip("@")
            tgt_meta = prev_el_map.get(ref_k) if ref_k and isinstance(prev_el_map.get(ref_k), dict) else {}
            if not tgt_meta and ref_k:
                cur_el_map = ctx.op_context.get("interactive_elements") if isinstance(ctx.op_context.get("interactive_elements"), dict) else {}
                tgt_meta = cur_el_map.get(ref_k) if isinstance(cur_el_map.get(ref_k), dict) else {}
            tgt_ckind = str(tgt_meta.get("control_kind") or "").lower()
            tgt_role = str(tgt_meta.get("role") or params.get("role") or "").lower()
            tgt_name = str(tgt_meta.get("name") or params.get("name") or "").lower()
            acted_search = bool(
                res.success
                and b_act in ("fill", "fill_ref", "type", "type_and_submit", "click", "click_ref")
                and (
                    tgt_ckind == "searchbox"
                    or tgt_role in ("searchbox", "combobox")
                    or ("search" in tgt_name and not any(w in tgt_name for w in ("message", "chat", "send", "password")))
                )
            )
            if acted_search:
                ctx.op_context["focused_known"] = True
                ctx.op_context["focused_is_search"] = True
                ctx.op_context["focused_is_form"] = False
                ctx.op_context["focused_is_composer"] = False
            elif res.success and b_act in ("fill", "fill_ref", "type", "type_and_submit") and params.get("value"):
                ctx.op_context["staged_payload"] = str(params["value"])
                if data.get("readback_matched") or data.get("evidence_level") in ("input_accepted", "app_state_achieved"):
                    ctx.op_context["message_prepared"] = True
        if data.get("auth_required") or (isinstance(data.get("auth_state"), dict) and any(data["auth_state"].get(k) for k in ("has_login_form", "has_2fa", "has_captcha", "session_expired"))):
            ctx.op_context["auth_state"] = dict(data.get("auth_state") or {})
            ctx.op_context["auth_required"] = True
        elif res.success and data.get("auth_state") and not any((data["auth_state"] or {}).get(k) for k in ("has_login_form", "has_2fa", "has_captcha", "session_expired")):
            ctx.op_context["auth_required"] = False
            ctx.op_context["auth_state"] = dict(data.get("auth_state") or {})


    def _call_structured_chat(
        self,
        *,
        messages: list[dict[str, Any]],
        system_prompt: str,
        max_tokens: int,
        on_token: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        ctx: Optional[_ExecutionContext] = None,
        complex_reasoning: bool = False,
        requested_mode: str = "auto",
    ) -> LLMResponse:
        """Send structured multi-turn system/user/assistant messages cleanly, with legacy fallback for test fakes."""
        self._write_diagnostic_trace(
            {
                "task_id": ctx.task_id if ctx else "",
                "conversation_id": ctx.conversation_id if ctx else "",
                "stage": "structured_chat_dispatch",
                "message_roles": [m.get("role") for m in messages],
                "system_chars": len(system_prompt or ""),
                "last_user_preview": str((messages[-1] if messages else {}).get("content") or "")[:240],
            }
        )
        chat_fn = getattr(self.inference, "chat", None)
        if callable(chat_fn):
            import inspect
            sig = inspect.signature(chat_fn)
            has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            extra_kw: dict[str, Any] = {}
            cand = {
                "complex_reasoning": complex_reasoning,
                "requested_mode": requested_mode,
                "task_demand": ctx.task_demand if ctx else "normal",
                "num_ctx_override": ctx.locked_num_ctx if ctx else None,
            }
            for k, v in cand.items():
                if v is not None and (has_kw or k in sig.parameters):
                    extra_kw[k] = v
            return chat_fn(
                messages=messages,
                system_prompt=system_prompt,
                max_tokens=max_tokens,
                on_token=on_token,
                cancel_event=cancel_event,
                **extra_kw,
            )
        # Fallback for minimal unit-test mocks implementing only generate()
        hist_lines = []
        for m in messages[:-1]:
            hist_lines.append(f"{str(m.get('role', '')).upper()}: {str(m.get('content', ''))}")
        last_u = str((messages[-1] if messages else {}).get("content") or "")
        flat_prompt = ("\n".join(hist_lines) + "\n\nUSER: " + last_u) if hist_lines else last_u
        return self.inference.generate(
            prompt=flat_prompt,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            on_token=on_token,
            cancel_event=cancel_event,
        )


    @staticmethod
    def _friendly_step_label(tool_name: str, params: dict[str, Any]) -> str:
        if tool_name == "content_generator":
            return f"Preparing {params.get('style', 'structured')} content..."
        if tool_name == "office_suite":
            dt = str(params.get("doc_type", "document")).upper()
            return f"Creating and verifying {dt} file..."
        if tool_name == "code_runner":
            return f"Writing, compiling, and testing {params.get('script_name', 'program')}..."
        if tool_name == "file_manager":
            op = str(params.get("operation", "manage")).replace("_", " ")
            return f"Running file operation ({op})..."
        if tool_name == "browser_control":
            return f"Running web action ({params.get('action', 'browse')})..."
        if tool_name == "visualizer":
            return f"Rendering visualization ({params.get('action', 'plot')})..."
        if tool_name == "desktop_automation":
            return f"Controlling desktop app ({params.get('action', 'action')})..."
        return f"Executing {tool_name}..."


    @staticmethod
    def _build_deterministic_outline(command: str) -> list[dict[str, str]]:
        """Instant 0-LLM preview outline for the Execution Inspector."""
        cmd_l = (command or "").lower()
        steps: list[dict[str, str]] = []
        if any(k in cmd_l for k in ("search", "research", "online", "web")):
            steps.append({"step": len(steps) + 1, "title": "Search and extract relevant web sources", "tool": "browser_control"})
        is_reading_source = bool(
            re.search(r"\b(?:read\s+|attached|uploaded|from\s+(?:the\s+|this\s+|that\s+)?pdf|summarize\s+(?:the\s+|this\s+)?pdf|extract\s+from)\b", cmd_l)
        )
        if is_reading_source:
            steps.append({"step": len(steps) + 1, "title": "Read source file contents", "tool": "file_manager"})
        if any(k in cmd_l for k in ("word", ".docx", "pdf", "powerpoint", ".pptx", "notes", "report", "slides")):
            steps.append({"step": len(steps) + 1, "title": "Generate structured content", "tool": "content_generator"})
            steps.append({"step": len(steps) + 1, "title": "Create and verify Office/PDF deliverable", "tool": "office_suite"})
        if any(k in cmd_l for k in ("excel", ".xlsx", "spreadsheet")):
            steps.append({"step": len(steps) + 1, "title": "Create spreadsheet with formulas/charts", "tool": "office_suite"})
        if any(k in cmd_l for k in ("c program", "c++", "python", "compile")):
            steps.append({"step": len(steps) + 1, "title": "Write, compile, and run test cases", "tool": "code_runner"})
        if "organize" in cmd_l:
            steps.append({"step": len(steps) + 1, "title": "Preview file organization plan", "tool": "file_manager"})
            steps.append({"step": len(steps) + 1, "title": "Apply approved moves and verify bytes", "tool": "file_manager"})
        if not steps:
            steps.append({"step": 1, "title": "Execute requested desktop tools", "tool": "orchestrator"})
        return steps


    @staticmethod
    def _compact_tool_history(messages: list[dict[str, Any]], keep_last: int = 1) -> list[dict[str, Any]]:
        """
        Fold intermediate bulky tool observations older than the latest `keep_last` tool turns
        into concise 1-line factual summaries preserving key URLs, file paths, element counts, and diffs.
        """
        if not messages:
            return []
        tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        if len(tool_indices) <= keep_last:
            return [dict(m) for m in messages]
        compact_indices = set(tool_indices[:-keep_last] if keep_last > 0 else tool_indices)
        out: list[dict[str, Any]] = []
        for idx, m in enumerate(messages):
            mc = dict(m)
            if idx in compact_indices:
                txt = str(mc.get("content") or "")
                if len(txt) > 160 or "\n" in txt:
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    url_m = re.search(r"https?://[^\s|]+", txt)
                    file_m = re.search(r"[A-Za-z]:\\[^\n|]+|/[^\s|]+\.\w{2,5}", txt)
                    core_bits = []
                    if lines:
                        core_bits.append(lines[0][:110])
                    if url_m and url_m.group(0) not in (lines[0] if lines else ""):
                        core_bits.append(f"url={url_m.group(0)[:70]}")
                    if file_m and file_m.group(0) not in (lines[0] if lines else ""):
                        core_bits.append(f"path={file_m.group(0)[:70]}")
                    if len(lines) > 1 and len(" | ".join(core_bits)) < 140:
                        core_bits.append(lines[1][:70])
                    mc["content"] = "[Folded step obs] " + " | ".join(core_bits)[:180]
            out.append(mc)
        return out


    @staticmethod
    def _trim_messages(messages: list[dict[str, Any]], token_budget: int = 3400) -> list[dict[str, Any]]:
        """Token-aware message trimmer preserving system anchors, protected instructions/questions, and tool pairs."""
        if not messages:
            return []

        def _strip_flags(m: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in m.items() if k not in ("_protected", "_truncatable")}

        def _toks(m: dict[str, Any]) -> int:
            return max(8, (len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) + 3) // 4)

        def _safe_clip_content(text: str, max_chars: int, *, preserve_tail: bool = False) -> str:
            if len(text) <= max_chars:
                return text
            if preserve_tail and max_chars >= 360:
                # Preserve top objective/formatting header AND bottom active questions/constraints
                head_chars = max(140, int(max_chars * 0.42))
                tail_chars = max(160, max_chars - head_chars - 44)
                head_sl = text[:head_chars]
                tail_sl = text[-tail_chars:]
                nl_h = head_sl.rfind("\n")
                if nl_h > head_chars // 2:
                    head_sl = head_sl[:nl_h].rstrip()
                nl_t = tail_sl.find("\n")
                if nl_t != -1 and nl_t < len(tail_sl) // 3:
                    tail_sl = tail_sl[nl_t + 1:].lstrip()
                return f"{head_sl}\n[...middle reference context trimmed for token budget...]\n{tail_sl}"
            sl = text[:max_chars]
            if sl.count("$$") % 2 == 1:
                idx = sl.rfind("$$")
                if idx > max_chars // 3:
                    return sl[:idx].rstrip() + "\n[...]"
            if sl.count("```") % 2 == 1:
                idx = sl.rfind("```")
                if idx > max_chars // 3:
                    return sl[:idx].rstrip() + "\n[...]"
            nl = sl.rfind("\n")
            if nl > max_chars // 2:
                return sl[:nl].rstrip() + "\n[...]"
            return sl.rstrip() + "..."

        budget = max(320, int(token_budget or 3400))
        if sum(_toks(m) for m in messages) <= budget:
            return [_strip_flags(m) for m in messages]

        # Keep explicit leading system prompt(s) if present; otherwise head is empty so latest turns fit cleanly
        head_len = 0
        while head_len < len(messages) and messages[head_len].get("role") == "system":
            head_len += 1
        head = [_strip_flags(m) for m in messages[:head_len]]
        tail = messages[head_len:]
        if not tail and head:
            tail = [dict(messages[head_len - 1])]
            head = head[:-1]

        # Group tool_call assistant turns with their immediate tool result messages so pairs stay intact
        groups: list[list[dict[str, Any]]] = []
        i = 0
        while i < len(tail):
            cur = dict(tail[i])
            if cur.get("role") == "assistant" and cur.get("tool_calls"):
                grp = [cur]
                j = i + 1
                while j < len(tail) and tail[j].get("role") == "tool":
                    grp.append(dict(tail[j]))
                    j += 1
                groups.append(grp)
                i = j
            else:
                groups.append([cur])
                i += 1

        head_toks = sum(_toks(m) for m in head)
        # Drop _truncatable historical turns (oldest first) BEFORE touching protected or latest messages
        total_now = head_toks + sum(_toks(m) for g in groups for m in g)
        if total_now > budget and len(groups) > 1:
            filtered: list[list[dict[str, Any]]] = []
            last_idx = len(groups) - 1
            for idx_g, grp in enumerate(groups):
                is_trunc = idx_g < last_idx and all(bool(m.get("_truncatable")) and not bool(m.get("_protected")) for m in grp)
                if total_now > budget and is_trunc:
                    total_now -= sum(_toks(m) for m in grp)
                    continue
                filtered.append(grp)
            groups = filtered

        # Walk from newest to oldest, always preserving protected / latest group (middle-clipping if needed)
        kept_rev: list[dict[str, Any]] = []
        used = head_toks
        for idx_g, grp in enumerate(reversed(groups)):
            g_toks = sum(_toks(m) for m in grp)
            is_prot = idx_g == 0 or any(bool(m.get("_protected")) for m in grp)
            if is_prot:
                if used + g_toks > budget:
                    avail_toks = max(180, budget - used)
                    max_chars_last = max(600, avail_toks * 3)
                    clipped_grp = []
                    for m in grp:
                        mc = dict(m)
                        if isinstance(mc.get("content"), str) and len(mc["content"]) > max_chars_last:
                            mc["content"] = _safe_clip_content(
                                mc["content"],
                                max_chars_last,
                                preserve_tail=bool(mc.get("_protected")),
                            )
                        clipped_grp.append(_strip_flags(mc))
                    grp = clipped_grp
                    g_toks = sum(_toks(m) for m in grp)
                else:
                    grp = [_strip_flags(m) for m in grp]
                kept_rev = grp + kept_rev
                used += g_toks
                continue
            if used + g_toks > budget:
                break
            kept_rev = [_strip_flags(m) for m in grp] + kept_rev
            used += g_toks

        return head + kept_rev


    @staticmethod
    def _try_parse_json_tool(raw: str) -> dict[str, Any] | None:
        try:
            data = json.loads(raw.strip())
            if isinstance(data, dict) and data.get("tool_name"):
                return {"tool_name": str(data["tool_name"]), "tool_params": data.get("tool_params") or {}}
        except Exception:
            pass
        return None


    @classmethod
    def _substitute_routine_params(cls, obj: Any, params: dict[str, str]) -> Any:
        if isinstance(obj, str):
            out = obj
            for k, v in params.items():
                out = out.replace("{" + str(k) + "}", str(v))
            return out
        if isinstance(obj, dict):
            return {k: cls._substitute_routine_params(v, params) for k, v in obj.items()}
        if isinstance(obj, list):
            return [cls._substitute_routine_params(x, params) for x in obj]
        return obj


    def _try_execute_procedural_routine(
        self,
        command: str,
        match: dict[str, Any],
        ctx: _ExecutionContext,
        contract: TaskContract,
        rec_engine: RecoveryEngine,
        emit: Callable[[dict[str, Any]], None],
    ) -> tuple[bool, ExecutionResult | None, list[dict[str, Any]]]:
        """Replay a saved verified procedural routine through SecurityEngine and VerificationEngine."""
        wf = match.get("workflow") or {}
        steps = [s for s in (wf.get("steps") or []) if isinstance(s, dict) and s.get("tool_name")]
        if not steps:
            return False, None, []
        bind_params = dict(match.get("params") or {})
        wf_name = str(wf.get("name") or "Saved Routine")
        wf_id = str(wf.get("id") or "")
        emit({"type": "task_stage", "stage": "executing", "message": f"Replaying verified routine: {wf_name} ({len(steps)} steps)..."})
        self._push_activity(ctx, emit, f"Replaying routine '{wf_name}'", "running")

        step_records: list[dict[str, Any]] = []
        for idx, tmpl in enumerate(steps, start=1):
            if ctx.cancel_event.is_set() or not self._wait_if_paused(ctx, emit):
                return True, self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit), step_records
            t_name = str(tmpl.get("tool_name") or "").strip()
            t_args = self._substitute_routine_params(dict(tmpl.get("params") or {}), bind_params)
            lbl = self._friendly_step_label(t_name, t_args)
            self._push_activity(ctx, emit, lbl, "running")
            actual_tool, t_res, status_code, exec_params, dur_ms = self._execute_validated_tool(
                ctx=ctx,
                step_num=idx,
                tool_name=t_name,
                raw_args=t_args,
                emit=emit,
                iteration=idx,
                rec_engine=rec_engine,
                check_contract=True,
            )
            if status_code == "cancelled":
                return True, self._finalize_result(command, ctx, step_records, "", cancelled=True, emit=emit), step_records
            if status_code in ("security_blocked", "permission_denied"):
                rec = {"step_number": idx, "tool_name": actual_tool, "params": exec_params, "success": False, "output": "", "error": t_res.error, "duration_ms": dur_ms, "data": t_res.data or {}, "verified": False}
                step_records.append(rec)
                if hasattr(db, "record_routine_run") and wf_id:
                    db.record_routine_run(wf_id, verified_success=False)
                return True, self._finalize_result(command, ctx, step_records, t_res.error, emit=emit, explicit_error=t_res.error), step_records
            rec = {
                "step_number": idx, "tool_name": actual_tool, "params": exec_params,
                "success": t_res.success, "output": t_res.output or "", "error": t_res.error or "",
                "duration_ms": dur_ms, "data": t_res.data or {}, "verified": t_res.verified,
            }
            step_records.append(rec)
            emit({"type": "tool_call", "step": idx, "tool": actual_tool, "params": exec_params, "iteration": idx})
            emit({"type": "tool_result", "step": idx, "tool": actual_tool, "success": t_res.success, "output": (t_res.output or "")[:600], "error": t_res.error or "", "duration_ms": dur_ms, "verified": t_res.verified})
            self._push_activity(ctx, emit, lbl, "completed" if t_res.success else "failed", t_res.error)
            if not t_res.success:
                # Diverged at runtime -> hand off cleanly to autonomous loop from live state
                if hasattr(db, "record_routine_run") and wf_id:
                    db.record_routine_run(wf_id, verified_success=False)
                return False, None, step_records

        ctx.routine_replayed_id = wf_id
        vrep = self.verifier.verify_task(
            command, step_records, task_id=ctx.task_id, conversation_id=ctx.conversation_id, contract=contract, components=list(ctx.components), final_output=""
        )
        if vrep.verified:
            if hasattr(db, "record_routine_run") and wf_id:
                db.record_routine_run(wf_id, verified_success=True)
            self._push_activity(ctx, emit, f"Routine '{wf_name}' completed & verified", "completed")
            last_out = next((s["output"] for s in reversed(step_records) if s.get("output")), f"Completed verified routine '{wf_name}'.")
            return True, self._finalize_result(command, ctx, step_records, last_out, emit=emit, timings={"inference_calls": 0, "routine_replayed": wf_name}), step_records
        return False, None, step_records


    @staticmethod
    def _maybe_learn_procedural_routine(command: str, ctx: _ExecutionContext, step_records: list[dict[str, Any]], overall_ok: bool) -> None:
        """Auto-save reusable multi-step verified operational workflows without storing sensitive values."""
        if not overall_ok or ctx.routine_replayed_id or ctx.paused_for_auth or not hasattr(db, "save_routine"):
            return
        if len(step_records) < 2 or len(step_records) > 8:
            return
        if not all(s.get("success") for s in step_records):
            return
        safe_tools = {"file_manager", "desktop_automation", "office_suite", "code_runner", "browser_control"}
        if any(s.get("tool_name") not in safe_tools for s in step_records):
            return
        # Never persist credential inputs, passwords, ephemeral test URLs, or dynamic DOM-ref click recipes
        cmd_l = (command or "").lower()
        if any(tok in cmd_l for tok in ("127.0.0.1", "localhost", ".local")):
            return
        for s in step_records:
            p = s.get("params") or {}
            tname = str(s.get("tool_name") or "")
            act = str(p.get("action") or p.get("operation") or "").lower()
            try:
                p_ser = json.dumps(p, default=str).lower()
            except Exception:
                return
            if act in ("whatsapp_message", "send_whatsapp", "type_password") or re.search(
                r"password|token|api_key|apikey|secret|bearer|cookie|\botp\b|\bpin\b",
                p_ser,
            ):
                return
            if not s.get("verified"):
                return
            if tname in ("browser_control", "desktop_automation") and (
                act in (
                    "click", "click_ref", "fill", "fill_ref", "type_text", "type_and_submit",
                    "shortcut", "hotkey", "press", "press_key", "drag", "scroll", "hover",
                    "set_text", "open_result_and_verify", "search_on_page", "som_click",
                )
                or p.get("element_id")
                or p.get("ref")
            ):
                return
        # Must include at least 2 concrete non-trivial actions
        saved_steps = []
        for s in step_records:
            clean_p = {
                k: v for k, v in (s.get("params") or {}).items()
                if not str(k).startswith("_") and (k != "content" or len(str(v)) <= 600)
            }
            saved_steps.append({"tool_name": s.get("tool_name"), "params": clean_p})
        title_src = re.sub(r"\s+", " ", (command or "").strip())
        if len(title_src) < 8:
            return
        r_name = (title_src[:52] + "…") if len(title_src) > 52 else title_src
        try:
            db.save_routine(
                name=r_name,
                description=f"Auto-learned verified {len(saved_steps)}-step routine",
                command_template=title_src[:360],
                steps=saved_steps,
                params_schema=[],
                trigger_pattern=title_src[:360],
                auto_learned=True,
            )
        except Exception:
            pass


