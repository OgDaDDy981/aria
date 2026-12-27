"""ARIA — Intent Authoritative TaskContract Builder (Phase 1 Modular)."""

from __future__ import annotations

import ast
import csv
import datetime
import operator
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from core.contracts import (
    DeliverableSpec,
    DeliverableType,
    IntentCategory,
    NamedEntity,
    OutcomeRequirement,
    PlanStepContract,
    ResponseMode,
    RouteConfidence,
    TaskContract,
    VISUAL_DELIVERABLE_TYPES,
    VisualizationFamily,
)
from core.intent_spans import (
    _BIN_OPS,
    _UNARY_OPS,
    safe_eval_math,
    _COMMON_FILE_EXTENSIONS,
    _COMMON_DOMAIN_TLDS,
    _PROTECTED_SPAN_RE,
    _classify_dotted_span,
    extract_protected_spans,
    mask_protected_spans,
    restore_protected_spans,
    normalize_informal_command,
    IntentDecision,
    DocumentRequestSpec,
)
from core.intent_routing import (
    _ACTION_VERBS_RE,
    _CHAT_PREFIX_RE,
    _SIMPLE_APP_OPEN_RE,
    _KNOWN_SIMPLE_APPS,
    _EXPLICIT_CODE_EXEC_RE,
    _EXPLICIT_WEB_MEDIA_RE,
    _TIME_RE,
    _SYSINFO_RE,
    _POLITE_OPENER_RE,
    _EXPLICIT_CODE_EXEC_STRICT_RE,
    _EDU_CODING_QA_RE,
    _CONSEQUENTIAL_FILE_OR_SYSTEM_RE,
    _EXPLANATORY_CLAUSE_RE,
    _NEGATION_LEAD_RE,
    _extract_clause_exclusions,
    _TYPO_NORMALIZATIONS,
    _apply_typo_replacements,
    _COMM_ACTION_RE,
    _UI_OPERATE_RE,
    _REVERSAL_ACTION_RE,
    _FILE_OPERATE_RE,
    _CONCEPTUAL_IDIOM_RE,
    analyze_command_semantics,
    _strip_polite_openers,
    _assess_routing_signals,
    _has_external_action_signal,
    classify_intent,
    _AMBIGUOUS_DOMAINS,
    detect_domain_ambiguity,
    _has_explicit_office_creation_intent,
    extract_requested_save_dir,
    detect_document_request,
    _WINDOWS_RESERVED_NAMES,
    _FILENAME_FILLER,
    generate_smart_filename,
    _KNOWN_BROWSER_NAMES,
    _KNOWN_SERVICE_PATTERNS,
    extract_named_entities,
    _extract_recipient_candidate,
    _extract_operation_details,
    _ANAPHORIC_REF_RE,
    _UNDERSPECIFIED_VISUAL_RE,
    _NO_CODE_RE,
    _CODE_REQ_RE,
    _CODE_ONLY_LEAD_RE,
    _EXPLICIT_SUBJECT_HINT_RE,
    _extract_subject_from_turn,
    _TOPIC_ACTION_STRIP_RE,
    _ANAPHORIC_FOLLOWUP_TOKENS,
    _GENERIC_ANAPHORIC_HEAD_NOUNS,
    _NON_SUBJECT_DELIVERY_RE,
    _has_explicit_new_subject,
    resolve_contextual_topic,
)
from core.intent_visual import (
    _EXPLICIT_FLOWCHART_RE,
    _EXPLICIT_DONUT_RE,
    _EXPLICIT_PIE_RE,
    _EXPLICIT_HISTOGRAM_RE,
    _EXPLICIT_SCATTER_RE,
    _EXPLICIT_BAR_RE,
    _EXPLICIT_LINE_CHART_RE,
    _EXPLICIT_LINE_GRAPH_RE,
    _PROBABILITY_DIST_RE,
    _EXPLICIT_STRUCT_DIAGRAM_RE,
    _EMPIRICAL_DATA_CUE_RE,
    _ILLUSTRATIVE_EXAMPLE_RE,
    _PROSE_AFTER_NUM_RE,
    _has_explicit_math_formula,
    _detect_explicit_chart_type,
    _extract_inline_dataset,
    _extract_required_labels_and_units,
    classify_deliverables,
    _extract_local_image_gallery,
    _to_clean_float,
    _read_tabular_rows,
    _build_chart_from_spreadsheet_attachment,
    _detect_structured_comparison,
    _extract_inline_math_expr,
    _extract_explicit_domain,
    _extract_explicit_multi_exprs,
    _build_interactive_math_widget,
    detect_canvas_request,
)


def extract_formatting_preference(raw: str) -> str:
    """Extract explicit response-formatting requirements without misinterpreting them as document sections."""
    s = (raw or "").strip()
    if not s:
        return ""
    patterns = [
        re.compile(
            r"(?:the\s+)?format\s+(?:will\s+be|should\s+be|must\s+be|is|:)\s*([^\n.?!]+?)"
            r"(?=\s*(?:\bsolve\s+(?:till|until|all|only|from)\b|\bfor\s+(?:tutorial|chapter|section)\b|[.?!]|$))",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:using|in|follow)\s+(?:the\s+|this\s+)?(?:following\s+)?format\s*:?\s*([^\n.?!]+)",
            re.IGNORECASE,
        ),
    ]
    for pat in patterns:
        m = pat.search(s)
        if m:
            cand = m.group(1).strip(" .,:;-")
            if len(cand) >= 4:
                return cand[:260]
    if re.search(r"\b(?:show\s+all\s+(?:the\s+)?(?:solving\s+)?steps|step[\s\-]?by[\s\-]?step)\b", s, re.IGNORECASE):
        return "Show complete step-by-step working"
    return ""


def is_document_followup(
    command: str,
    prior_doc: dict[str, Any] | None,
    has_attachments: bool = False,
) -> bool:
    """
    True ONLY when the user explicitly refers back to a previously attached document/task
    (or modifies its coverage/formatting/continuation), and NEVER on unrelated new educational topics.
    """
    if has_attachments:
        return bool(prior_doc and prior_doc.get("attachments"))
    if not prior_doc or not prior_doc.get("attachments"):
        return False
    cmd = (command or "").strip()
    if not cmd:
        return False
    low = cmd.lower()

    # Explicit document/attachment/continuation references
    explicit_doc_ref = bool(
        re.search(
            r"\b(?:attached|uploaded|this\s+(?:pdf|file|document|doc|sheet|tutorial|worksheet)|"
            r"that\s+(?:pdf|file|document|doc|sheet|tutorial|worksheet)|"
            r"the\s+(?:pdf|file|document|doc|sheet|tutorial|worksheet|rest\s+of\s+(?:the\s+)?(?:questions?|items?))|"
            r"remaining\s+(?:questions?|items?|problems?)|continue\s+(?:solving|missing|from)|"
            r"same\s+(?:format|document|file|pdf)|visible\s+part|partially\s+visible|readable\s+part)\b",
            low,
        )
    )
    if explicit_doc_ref:
        return True

    # Explicit section/question numbers matching the prior document task (e.g., "now solve question 5", "what about tutorial 7?")
    if re.search(r"\b(?:tutorial|chapter|worksheet|lab)\s*[:#]?\s*\d+\b", low) or re.search(
        r"\b(?:question|problem|exercise|q)\s*#?\s*\d+\b", low
    ):
        return True

    return False


# ── Unified Authoritative TaskContract Builder ────────────────────────────────

def build_task_contract(
    command: str,
    context_text: str = "",
    attachments: list[dict[str, Any]] | None = None,
    inference_manager: Any = None,
    requested_mode: str = "auto",
    context_bundle: dict[str, Any] | None = None,
    cancel_event: Any = None,
) -> TaskContract:
    """
    Build the authoritative TaskContract before tool selection or execution.
    Uses clause-level modality & negation analysis + deterministic extraction first
    (0 extra LLM overhead for clear requests), invoking at most one compact semantic-planning
    pass ONLY when requests are genuinely ambiguous or conflicting.
    """
    raw = (command or "").strip()
    sem = analyze_command_semantics(raw, has_attachments=bool(attachments))
    cmd = sem["normalized"]
    cmd_l = cmd.lower()
    aff = sem["affirmative_text"]
    aff_l = aff.lower()
    exclusions = list(sem["exclusions"])
    excl_set = set(exclusions)

    prior_doc = (context_bundle or {}).get("prior_document_context") if isinstance(context_bundle, dict) else None
    is_doc_fu = is_document_followup(raw, prior_doc, has_attachments=bool(attachments))
    eff_attachments = list(attachments or [])
    if not eff_attachments and is_doc_fu and isinstance(prior_doc, dict):
        eff_attachments = [
            {"name": a.get("name", ""), "path": a.get("path", "")}
            for a in (prior_doc.get("attachments") or [])
            if isinstance(a, dict) and a.get("path")
        ]

    has_att = bool(eff_attachments)
    if has_att and sem["action_mode"] != "analytical":
        sem = analyze_command_semantics(raw, has_attachments=True)
        cmd = sem["normalized"]
        cmd_l = cmd.lower()
        aff = sem["affirmative_text"]
        aff_l = aff.lower()
        exclusions = list(sem["exclusions"])
        excl_set = set(exclusions)

    mode_hint = str(requested_mode or "auto").strip().lower()
    if mode_hint not in ("auto", "quick", "explain", "create", "operate"):
        mode_hint = "auto"
    parse_cmd = cmd or raw
    entities = extract_named_entities(parse_cmd)
    sig = _assess_routing_signals(parse_cmd, sem, has_attachments=has_att, mode_hint=mode_hint)
    op_details = _extract_operation_details(parse_cmd, sem, sig, entities)
    literal_payloads = list(sem.get("literal_payloads") or [])
    protected_spans = list(sem.get("protected_spans") or [])
    decision = classify_intent(parse_cmd, has_attachments=has_att)
    resolved_topic = resolve_contextual_topic(parse_cmd, context_text, attachments=eff_attachments, context_bundle=context_bundle)
    deliverables, code_requested, clean_topic, code_only_visual = classify_deliverables(parse_cmd, resolved_topic, attachments=eff_attachments)
    if "source_code" in excl_set:
        code_requested = False

    # Preserve prior equation/parameters on anaphoric follow-ups when current turn lacks an explicit formula
    if resolved_topic and context_bundle and not (sig["has_comm"] or sig["has_domain_nav"] or sig["has_file_op"] or sig["has_app_control"]):
        anchors = list(context_bundle.get("structured_anchors") or [])
        for anc in reversed(anchors):
            if anc.get("is_bad"):
                continue
            eqs = anc.get("equations") or []
            if eqs:
                for d in deliverables:
                    if d.type in VISUAL_DELIVERABLE_TYPES and not d.equation_or_dataset:
                        d.equation_or_dataset = str(eqs[0])
                        break
                break

    # 1. Deterministic Time / Math / SysInfo / App Open
    if decision.kind == "deterministic_time":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Return current local date/time",
            subject="current time and date",
            requested_action="retrieve_time",
            action_mode="conversational",
            entities=entities,
            exclusions=exclusions,
            required_outcomes=[OutcomeRequirement("time_read", "Return current system time/date")],
            fast_path={"kind": "deterministic_time", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_math":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MATHEMATICAL_COMPUTATION,
            response_mode=ResponseMode.SHORT_ANSWER if mode_hint == "quick" else ResponseMode.MATH_SOLUTION,
            objective=f"Compute expression: {decision.payload.get('expression')}",
            subject=str(decision.payload.get("expression") or "arithmetic"),
            requested_action="evaluate_math",
            action_mode="analytical",
            entities=entities,
            exclusions=exclusions,
            constraints={"requested_mode": mode_hint, "concise_quick_mode": mode_hint == "quick"},
            required_outcomes=[OutcomeRequirement("math_eval", "Evaluate arithmetic accurately")],
            fast_path={"kind": "deterministic_math", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_undo":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.FILE_MANAGEMENT,
            response_mode=ResponseMode.ACTION_RESULT,
            objective="Revert latest logged file operation cleanly via Rollback Journal",
            subject="rollback latest file operation",
            requested_action="undo_rollback",
            action_mode="executable",
            exclusions=exclusions,
            allowed_tools=["file_manager"],
            forbidden_tools=["content_generator", "office_suite"],
            required_outcomes=[OutcomeRequirement("file_op", "Latest logged file operation restored via rollback journal")],
            fast_path={"kind": "deterministic_undo", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_routine":
        r_name = str(decision.payload.get("routine_name") or "").strip()
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.COMBINED_WORKFLOW,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Replay verified procedural routine '{r_name}'",
            subject=r_name,
            requested_action="replay_routine",
            action_mode="executable",
            exclusions=exclusions,
            allowed_tools=["file_manager", "desktop_automation", "browser_control", "office_suite", "code_runner", "visualizer", "system_info"],
            required_outcomes=[OutcomeRequirement("operation_verified", f"Routine '{r_name}' executed and verified")],
            fast_path={"kind": "deterministic_routine", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_sysinfo":
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=ResponseMode.SHORT_ANSWER,
            objective="Inspect local system and hardware telemetry",
            subject="system diagnostics",
            requested_action="inspect_system",
            action_mode="analytical",
            exclusions=exclusions,
            allowed_tools=["system_info"],
            forbidden_tools=["content_generator", "office_suite"],
            required_outcomes=[OutcomeRequirement("sysinfo", "Read local system info")],
            fast_path={"kind": "deterministic_sysinfo", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_app":
        app_name = decision.payload["app_name"]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DESKTOP_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Open application: {app_name}",
            subject=app_name,
            requested_action="open_application",
            action_mode="executable",
            application=app_name,
            entities=entities,
            exclusions=exclusions,
            constraints={"use_requested_application": True},
            allowed_tools=["desktop_automation"],
            forbidden_tools=["content_generator", "office_suite", "code_runner"],
            required_outcomes=[OutcomeRequirement("app_open", f"Application '{app_name}' opened & verified")],
            plan_steps=[
                PlanStepContract(1, f"Launch or focus {app_name}", tool="desktop_automation", purpose="Open target application", expected_result=f"{app_name} window or process active", required_params=["action", "app_name"]),
            ],
            fast_path={"kind": "deterministic_app", **decision.payload},
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_navigate":
        url_t = decision.payload["url"]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=f"Navigate browser to {url_t}",
            subject=url_t,
            target_resource=url_t,
            service=url_t,
            requested_action="navigate",
            action_mode="executable",
            entities=entities,
            protected_spans=protected_spans,
            exclusions=exclusions,
            allowed_tools=["browser_control"],
            forbidden_tools=["desktop_automation", "content_generator", "office_suite", "code_runner", "file_manager", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("site_loaded", f"Target page '{url_t}' loaded and verified")],
            plan_steps=[
                PlanStepContract(1, f"Navigate to {url_t}", tool="browser_control", purpose="Load target URL", expected_result=f"{url_t} loaded cleanly", required_params=["action", "url"]),
            ],
            fast_path={"kind": "deterministic_navigate", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_desktop_action":
        act = decision.payload["action"]
        app_n = str(decision.payload.get("app_name") or "")
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DESKTOP_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=app_n or "desktop windows",
            application=app_n,
            requested_action=act,
            action_mode="executable",
            entities=entities,
            exclusions=exclusions,
            allowed_tools=["desktop_automation"],
            forbidden_tools=["browser_control", "content_generator", "office_suite", "code_runner", "file_manager", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("desktop_action_verified", f"Desktop action '{act}' verified")],
            fast_path={"kind": "deterministic_desktop_action", **decision.payload},
            authorization_required=(act == "close_app"),
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_file_action":
        op_f = decision.payload["operation"]
        tgt_f = str(decision.payload.get("filename") or decision.payload.get("directory") or "")
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.FILE_MANAGEMENT,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=tgt_f or "local files",
            requested_action=op_f,
            action_mode="executable",
            entities=entities,
            protected_spans=protected_spans,
            exclusions=exclusions,
            allowed_tools=["file_manager"],
            forbidden_tools=["browser_control", "desktop_automation", "content_generator", "office_suite", "code_runner", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("file_op", f"File operation '{op_f}' verified")],
            fast_path={"kind": "deterministic_file_action", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr
    if decision.kind == "deterministic_code_run":
        lang_c = decision.payload["language"]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.CODE_EXECUTION,
            response_mode=ResponseMode.PROGRAMMING,
            objective=f"Execute {lang_c} snippet in sandboxed code_runner",
            subject=f"{lang_c} sandbox execution",
            requested_action="execute_code",
            action_mode="executable",
            code_requested=True,
            allowed_tools=["code_runner"],
            forbidden_tools=["browser_control", "desktop_automation", "content_generator", "office_suite", "file_manager", "system_info", "visualizer"],
            required_outcomes=[OutcomeRequirement("code_ran", "Code compiled and ran cleanly in sandbox")],
            fast_path={"kind": "deterministic_code_run", **decision.payload},
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 1b. Anaphoric Follow-Up Fast Resolvers ("plot its derivative", "export that as a PDF", "modify slide 3")
    if isinstance(context_bundle, dict) and aff_l:
        # Plot derivative of previous equation / function
        if re.search(r"\b(?:plot|graph|draw|show|visuali[sz]e)\b.*\b(?:its|the|that)\s+derivative\b|\bderivative\s+of\s+(?:that|it|the\s+(?:above|previous|prior)\s+(?:function|curve|equation|plot|graph))\b", cmd_l):
            prior_expr = ""
            prior_var = "x"
            for anc in reversed(list(context_bundle.get("structured_anchors") or [])):
                for eq in (anc.get("equations") or []):
                    eq_s = re.sub(r"[$`.\s]+$", "", str(eq or "")).strip()
                    if eq_s and not eq_s.startswith("template:"):
                        eq_rhs = re.sub(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*(?:\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\))?)\s*=\s*", "", eq_s).strip()
                        eq_rhs = re.sub(r"[$`.\s]+$", "", eq_rhs).strip()
                        m_var = re.search(r"\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*=", eq_s)
                        if m_var:
                            prior_var = m_var.group(1)
                        prior_expr = eq_rhs or eq_s
                        break
                if prior_expr:
                    break
            if prior_expr:
                try:
                    from core.canvas_schema import differentiate_math_expr
                    deriv_expr = differentiate_math_expr(prior_expr, variable=prior_var)
                    d_xmin, d_xmax = -6.0, 6.0
                    prior_anc = next(
                        (a for a in reversed(list(context_bundle.get("structured_anchors") or [])) if a.get("equations")),
                        {},
                    )
                    if isinstance(prior_anc, dict) and prior_anc.get("x_min") is not None and prior_anc.get("x_max") is not None:
                        try:
                            px0, px1 = float(prior_anc["x_min"]), float(prior_anc["x_max"])
                            if px1 > px0:
                                d_xmin, d_xmax = px0, px1
                        except Exception:
                            pass
                    else:
                        joined_expr = f"{prior_expr} {deriv_expr}".lower()
                        if "log(" in joined_expr or "ln(" in joined_expr:
                            d_xmin, d_xmax = 0.05, 10.0
                        elif "sqrt(" in joined_expr:
                            d_xmin, d_xmax = 0.0, 10.0
                    comp_deriv = {
                        "version": 1,
                        "type": "math_graph",
                        "title": f"Function & Derivative: f({prior_var}) = {prior_expr}",
                        "data": {
                            "title": f"Function & Derivative: f({prior_var}) = {prior_expr}",
                            "variable": prior_var,
                            "expressions": [
                                {"expr": prior_expr, "label": f"f({prior_var}) = {prior_expr}"},
                                {"expr": deriv_expr, "label": f"f'({prior_var}) = {deriv_expr}"},
                            ],
                            "x_min": d_xmin,
                            "x_max": d_xmax,
                            "samples": 360,
                            "discrete": False,
                            "x_label": prior_var,
                            "y_label": "y",
                            "source_mode": "deterministic_derivative",
                        },
                    }
                    ctr = TaskContract(
                        raw_command=raw,
                        normalized_command=cmd,
                        intent=IntentCategory.VISUALIZATION,
                        response_mode=ResponseMode.MATH_SOLUTION,
                        objective=f"Plot f({prior_var}) = {prior_expr} and its derivative f'({prior_var}) = {deriv_expr}",
                        topic=f"Derivative of {prior_expr}",
                        subject=f"Derivative of {prior_expr}",
                        requested_action="visualize_derivative",
                        action_mode="analytical",
                        deliverables=[DeliverableSpec(type=DeliverableType.MATHEMATICAL_GRAPH, required=True, equation_or_dataset=deriv_expr, detail="Original curve and symbolic/numeric derivative")],
                        allowed_tools=["visualizer"],
                        forbidden_tools=["office_suite", "desktop_automation", "browser_control", "code_runner"],
                        required_outcomes=[OutcomeRequirement("visual_rendered", "Derivative math graph rendered cleanly in ARIA Canvas")],
                        canvas_hint={"component": comp_deriv, "response_mode": ResponseMode.MATH_SOLUTION},
                        visualization={"family": "continuous_function", "exact_component_type": "math_graph", "subject": f"Derivative of {prior_expr}", "equation_or_dataset": deriv_expr},
                        resolved_context_topic=prior_expr,
                        route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
                    )
                    ctr.validate()
                    return ctr
                except Exception:
                    pass

        # Export prior substantive assistant reply/visual directly as PDF / DOCX / PPTX
        m_exp = re.search(
            r"\b(?:export|save|convert|turn|put)\s+(?:that|this|it|the\s+(?:above|previous|last)\s+(?:answer|response|output|explanation|summary|notes|result))\s+(?:to|into|as)\s+(?:a\s+)?(?P<fmt>pdf|docx?|word(?:\s+document)?|pptx?|powerpoint|presentation)\b",
            aff_l,
        )
        prior_txt = str(context_bundle.get("latest_assistant_output") or "").strip()
        if m_exp and prior_txt and not sig["has_domain_nav"] and not sig["has_comm"]:
            fmt_raw = m_exp.group("fmt").lower()
            doc_ext = "pdf" if "pdf" in fmt_raw else ("pptx" if ("ppt" in fmt_raw or "powerpoint" in fmt_raw or "presentation" in fmt_raw) else "docx")
            prior_topic = str(context_bundle.get("latest_assistant_topic") or context_bundle.get("last_valid_topic") or "ARIA Export").strip()
            prior_comps = list(context_bundle.get("latest_assistant_components") or [])
            prior_doc_ctx = context_bundle.get("prior_document_context") if isinstance(context_bundle.get("prior_document_context"), dict) else {}
            exp_save_dir = (
                extract_requested_save_dir(raw)
                or str(prior_doc_ctx.get("save_dir") or prior_doc_ctx.get("save_directory") or "").strip()
                or str(context_bundle.get("last_save_dir") or "").strip()
            )
            ctr = TaskContract(
                raw_command=raw,
                normalized_command=cmd,
                intent=IntentCategory.DOCUMENT_CREATION,
                response_mode=ResponseMode.ARTIFACT_RESULT,
                objective=f"Export previous response/content on '{prior_topic}' as verified {doc_ext.upper()} artifact",
                topic=prior_topic,
                subject=prior_topic,
                requested_action=f"export_{doc_ext}",
                action_mode="creative",
                deliverables=[DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail=f"{doc_ext.upper()} export")],
                allowed_tools=["office_suite"],
                forbidden_tools=["browser_control", "desktop_automation", "code_runner"],
                required_outcomes=[OutcomeRequirement("file_verified", f"Exported {doc_ext.upper()} verified on disk")],
                fast_path={
                    "kind": "direct_export_prior",
                    "doc_type": doc_ext,
                    "topic": prior_topic,
                    "content": prior_txt,
                    "components": prior_comps,
                    **({"save_dir": exp_save_dir} if exp_save_dir else {}),
                },
                constraints={"save_directory": exp_save_dir} if exp_save_dir else {},
                resolved_context_topic=prior_topic,
                route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            )
            ctr.validate()
            return ctr

        # Modify specific slide N on recent/named PPTX presentation
        m_mod_slide = re.search(r"\b(?:modify|edit|update|change|revise|replace)\s+slide\s+#?(?P<num>\d+)\b", aff_l)
        if m_mod_slide and not sig["has_domain_nav"] and not sig["has_comm"]:
            slide_num = int(m_mod_slide.group("num"))
            pptx_path = ""
            m_fname = re.search(
                r'(?:"([^"]+\.pptx)"|\'([^\']+\.pptx)\'|([A-Za-z0-9_.\-/\\:]+\.pptx)\b)',
                cmd,
                re.IGNORECASE,
            )
            if m_fname:
                pptx_path = (m_fname.group(1) or m_fname.group(2) or m_fname.group(3) or "").strip()
            if not pptx_path:
                for art in (context_bundle.get("referenced_artifacts") or []):
                    ap = str(art.get("path") or art.get("name") or "")
                    if ap.lower().endswith(".pptx"):
                        pptx_path = ap
                        break
            if pptx_path:
                ctr = TaskContract(
                    raw_command=raw,
                    normalized_command=cmd,
                    intent=IntentCategory.DOCUMENT_MODIFICATION,
                    response_mode=ResponseMode.ARTIFACT_RESULT,
                    objective=f"Modify slide {slide_num} in {Path(pptx_path).name}",
                    target_resource=pptx_path,
                    subject=f"Slide {slide_num} update",
                    requested_action="modify_pptx_slide",
                    action_mode="creative",
                    deliverables=[DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail="Updated PPTX file")],
                    allowed_tools=["office_suite", "content_generator"],
                    forbidden_tools=["browser_control", "desktop_automation", "code_runner"],
                    required_outcomes=[OutcomeRequirement("file_verified", f"Updated {Path(pptx_path).name} verified on disk")],
                    fast_path={"kind": "modify_pptx_slide", "slide_number": slide_num, "pptx_path": pptx_path, "instruction": raw},
                    resolved_context_topic=Path(pptx_path).stem,
                    route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
                )
                ctr.validate()
                return ctr

    # 2. Media Playback & Combined Browser-Media Operations (only on affirmative non-explanatory clauses!)
    is_media_action = bool(
        aff_l
        and "open_browser" not in excl_set
        and re.search(r"\b(?:play|watch|stream|pause|resume|mute|unmute|search)\b", aff_l)
        and (
            any(w in aff_l for w in ("youtube", "youtu.be", "spotify", "video", "music", "song", "podcast", "channel", "track"))
            or (bool(sig["domain_or_url_spans"]) and bool(re.search(r"\b(?:play|watch|stream|pause|resume)\b", aff_l)))
        )
    )
    if is_media_action and not any(w in aff_l for w in ("word", ".docx", ".pdf", "spreadsheet", "powerpoint")):
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = (
            next((e.raw_text for e in entities if e.entity_type == "service"), None)
            or next((e.raw_text for e in entities if e.entity_type in ("domain", "url")), None)
            or ("YouTube" if "youtube" in aff_l else "")
        )
        channel_ent = next((e for e in entities if e.entity_type == "youtube_channel"), None)
        title_ent = next((e for e in entities if e.entity_type == "media_title"), None)
        action_verb = "pause" if re.search(r"\bpause\b", aff_l) else ("resume" if re.search(r"\bresume\b", aff_l) else ("search" if re.search(r"\bsearch\b", aff_l) and not re.search(r"\bplay\b", aff_l) else "play"))
        target_label = (channel_ent.raw_text if channel_ent else (title_ent.raw_text if title_ent else ""))

        outcomes: list[OutcomeRequirement] = []
        plan: list[PlanStepContract] = []
        step_i = 1
        if app:
            outcomes.append(OutcomeRequirement("app_open", f"{app} opened"))
            plan.append(PlanStepContract(step_i, f"Launch or activate {app}", tool="desktop_automation", purpose="Open user-requested browser", expected_result=f"{app} window active"))
            step_i += 1
        if svc and (channel_ent or target_label):
            q_target = channel_ent.raw_text if channel_ent else target_label
            outcomes.append(OutcomeRequirement("site_loaded", f"{svc} loaded"))
            if channel_ent:
                outcomes.append(OutcomeRequirement("channel_identified", f"Requested channel '{channel_ent.raw_text}' identified"))
                outcomes.append(OutcomeRequirement("video_belongs_to_channel", f"Selected video belongs to '{channel_ent.raw_text}'"))
            plan.append(PlanStepContract(
                step_i,
                f"Open {svc} and search '{q_target}'",
                tool="browser_control",
                purpose="Navigate to target site, handle any consent popup, and submit query via search input",
                expected_result="Ranked interactive result refs [@eN] observed",
            ))
            step_i += 1
            plan.append(PlanStepContract(
                step_i,
                f"Open matching playable item for '{q_target}'" + (" and verify playback" if action_verb == "play" else ""),
                tool="browser_control",
                purpose="Click matching result ref (or channel/Videos tab if needed) until active <video>/<audio> player loads",
                expected_result="Playable media player page active" + (" and advancing" if action_verb == "play" else ""),
            ))
            step_i += 1
        elif svc:
            outcomes.append(OutcomeRequirement("site_loaded", f"{svc} loaded"))
            plan.append(PlanStepContract(step_i, f"Navigate to {svc} and inspect visible controls", tool="browser_control", purpose="Load target site and perceive interactive refs", expected_result=f"{svc} viewport controls observed"))
            step_i += 1
        elif target_label:
            plan.append(PlanStepContract(step_i, f"Select playable item '{target_label}'", tool="browser_control", purpose="Open playable item ref until player loads", expected_result="Playable media player active"))
            step_i += 1
        if action_verb == "play":
            outcomes.append(OutcomeRequirement("media_playing", "Active video playback started & verified"))
            if not (svc and (channel_ent or target_label)):
                plan.append(PlanStepContract(step_i, "Verify active media playback", tool="browser_control", purpose="Verify HTML5 player unpaused & advancing", expected_result="currentTime advancing"))
        elif action_verb == "pause":
            outcomes.append(OutcomeRequirement("media_paused", "Media playback paused"))
            plan.append(PlanStepContract(step_i, "Pause active media playback", tool="browser_control", purpose="Pause active media element", expected_result="player paused"))

        # Only use bare 1-step media fast-path when toggling an already-open player (no site/search target);
        # all multi-step web navigation/search/select tasks run through the perception-driven autonomous loop!
        is_bare_toggle = action_verb in ("pause", "resume") and not svc and not target_label and not sig["domain_or_url_spans"]
        fast_p = {"kind": "direct_media", "action": action_verb, "app": app, "service": svc, "channel": channel_ent.raw_text if channel_ent else "", "query": target_label} if is_bare_toggle else {}

        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MEDIA_PLAYBACK if action_verb in ("play", "pause", "resume") else IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=(
                f"{action_verb.title()} a video from requested channel '{target_label}' on {svc or 'browser'}"
                if channel_ent else f"{action_verb.title()} requested media '{target_label or svc}' on {svc or app or 'browser'}"
            ),
            subject=target_label or svc,
            target_resource=str(next((e.raw_text for e in entities if e.entity_type in ("url", "domain")), "") or svc or ""),
            requested_action=f"{action_verb}_media",
            action_mode="executable",
            application=app,
            service=svc,
            entities=entities,
            protected_spans=protected_spans,
            exclusions=exclusions,
            constraints={"use_requested_application": bool(app), "preserve_exact_entities": True, "action": action_verb, "target": target_label},
            allowed_tools=(["desktop_automation", "browser_control"] if app else ["browser_control"]),
            forbidden_tools=([] if app else ["desktop_automation"]) + ["content_generator", "office_suite", "code_runner", "file_manager"],
            required_outcomes=outcomes,
            plan_steps=plan,
            fast_path=fast_p,
        )
        ctr.validate()
        return ctr

    # 3. Document Creation & Modification (Direct pipeline; Create mode also catches implicit artifact briefs)
    doc_spec = detect_document_request(raw, has_attachments=has_att)
    if doc_spec is None and mode_hint == "create" and not has_att and aff_l and not sig["has_domain_nav"] and not sig["has_comm"] and not sig["has_exec"]:
        if re.search(r"\b(?:powerpoint|presentation|pptx?|slide\s*deck|slides)\b|\.(?:pptx?|ppt)\b", aff_l):
            doc_spec = detect_document_request(f"create a powerpoint presentation on {raw}", has_attachments=False)
        elif re.search(r"\b(?:word(?:\s+doc(?:ument)?)?|\.docx|pdf|notes|report|essay|summary|brief|guide|proposal|article|whitepaper)\b", aff_l) and not re.search(r"\b(?:excel|spreadsheet|\.xlsx)\b", aff_l):
            doc_spec = detect_document_request(f"create a {'pdf' if 'pdf' in aff_l else 'word document'} on {raw}", has_attachments=False)
    if doc_spec is not None:
        save_folder = getattr(doc_spec, "save_dir", "") or extract_requested_save_dir(raw)
        clean_title_str = getattr(doc_spec, "clean_title", "") or doc_spec.topic
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DOCUMENT_MODIFICATION if doc_spec.edit_active_word else IntentCategory.DOCUMENT_CREATION,
            response_mode=ResponseMode.ARTIFACT_RESULT,
            objective=f"{'Edit active Word document' if doc_spec.edit_active_word else 'Create and verify'} {doc_spec.doc_type.upper()} document on '{clean_title_str}'" + (f" saved in {save_folder}" if save_folder else ""),
            subject=clean_title_str,
            topic=clean_title_str,
            requested_action="modify_document" if doc_spec.edit_active_word else f"create_{doc_spec.doc_type}",
            action_mode="creative",
            application="Microsoft Word" if doc_spec.doc_type == "docx" and doc_spec.open_app else "",
            entities=entities,
            exclusions=exclusions,
            constraints={
                "requested_mode": mode_hint,
                "wants_visuals": bool(doc_spec.wants_visuals or "diagram" in aff_l or "chart" in aff_l or "graph" in aff_l),
                "clean_title": clean_title_str,
                "short_header": getattr(doc_spec, "short_header", "") or clean_title_str[:45],
                "filename_stem": getattr(doc_spec, "filename_stem", ""),
                **({"slide_count": doc_spec.slide_count} if getattr(doc_spec, "slide_count", None) else {}),
                **({"page_count": doc_spec.page_count} if getattr(doc_spec, "page_count", None) else {}),
                **({"speaker_count": doc_spec.speaker_count} if getattr(doc_spec, "speaker_count", None) else {}),
                **({"duration_minutes": doc_spec.duration_minutes} if getattr(doc_spec, "duration_minutes", None) else {}),
                **({"example_count": doc_spec.example_count} if getattr(doc_spec, "example_count", None) else {}),
                **({"save_directory": save_folder} if save_folder else {}),
            },
            deliverables=[DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail=f"{doc_spec.doc_type.upper()} artifact")],
            allowed_tools=["content_generator", "office_suite", "desktop_automation"],
            forbidden_tools=["browser_control", "code_runner"],
            required_outcomes=[
                OutcomeRequirement("content_generated", "Structured content generated and validated"),
                OutcomeRequirement("file_verified", f"Verified {doc_spec.doc_type.upper()} output on disk"),
            ],
            fast_path={"kind": "direct_document", "spec": doc_spec},
        )
        ctr.validate()
        return ctr

    # 4. Explicit or Contextual Visualization / Interactive Widget / Diagram / Flowchart Deliverables
    #    Guard: attached document problem-solving ("Solve ... show all steps ... PDF") NEVER gets hijacked by visualization
    is_doc_solve_request = bool(
        has_att
        and not _has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set)
        and (
            is_doc_fu
            or re.search(r"\b(?:solve|tutorial|questions?|problems?|exercises?|visible\s+part|partially\s+visible|summar(?:y|ize)|extract|read|answer)\b", cmd_l)
        )
        and not re.search(r"\b(?:plot|bar\s+chart|line\s+chart|pie\s+chart|donut\s+chart|scatter\s+plot|histogram|flowchart)\b", cmd_l)
    )
    has_visual_deliverable = (mode_hint != "quick") and (not is_doc_solve_request) and any(d.required and d.type in VISUAL_DELIVERABLE_TYPES for d in deliverables)
    canvas_req = None if (mode_hint == "quick" or code_only_visual or is_doc_solve_request) else detect_canvas_request(raw, resolved_topic, attachments=eff_attachments)
    is_desktop_doc_or_file = (
        _has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set)
        or bool(aff_l and re.search(r"\b(?:save\s+file|organize)\b", aff_l))
        or (bool(aff_l and re.search(r"\.xlsx\b", aff_l)) and not canvas_req and not has_att)
        or bool(sig["has_domain_nav"] or sig["has_comm"] or sig["has_exec"] or sig["has_file_op"])
    )
    if (canvas_req or has_visual_deliverable) and not code_only_visual and not is_desktop_doc_or_file and not is_doc_solve_request:
        comp = (canvas_req or {}).get("component") or (((canvas_req or {}).get("components") or [{}])[0])
        comp_type = comp.get("type", "")
        is_interactive = "interactive" in comp_type or any(d.type == DeliverableType.INTERACTIVE_WIDGET for d in deliverables)
        if canvas_req and "response_mode" in canvas_req:
            rmode = canvas_req["response_mode"]
        elif is_interactive:
            rmode = ResponseMode.INTERACTIVE_EXPLANATION
        elif any(d.type in (DeliverableType.FLOWCHART, DeliverableType.DIAGRAM) for d in deliverables):
            rmode = ResponseMode.DIAGRAM_EXPLANATION
        elif any(d.type == DeliverableType.COMPARISON for d in deliverables):
            rmode = ResponseMode.COMPARISON
        elif any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables) or len(deliverables) > 1:
            rmode = ResponseMode.MIXED_RICH
        else:
            rmode = ResponseMode.CHART_EXPLANATION

        req_outcomes = [
            OutcomeRequirement("visual_rendered", f"Validated {comp.get('title') or comp_type or 'visualization'} rendered in ARIA Canvas"),
        ]
        att_sources: list[dict[str, Any]] = []
        if has_att:
            for att in (eff_attachments or [])[:8]:
                ap = str(att.get("path") or "").strip()
                aname = str(att.get("name") or (Path(ap).name if ap else "attachment")).strip()
                att_sources.append({
                    "kind": "attached_file",
                    "name": aname,
                    "path": ap,
                    "status": "pending_extraction",
                    "role": "input_source",
                })
            req_outcomes.append(OutcomeRequirement("source_accessed", "Attached document(s) extracted and grounded"))
        if code_requested:
            req_outcomes.append(OutcomeRequirement("source_code_included", "Explicitly requested source code included cleanly"))
        if any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables):
            req_outcomes.append(OutcomeRequirement("explanation_delivered", "Structured Markdown explanation delivered"))

        allowed = ["visualizer"] + (["code_runner"] if (code_requested and "execute_code" not in excl_set and re.search(r"\b(?:run|compile|execute)\b", aff_l)) else [])
        forbidden = ["office_suite", "desktop_automation", "content_generator"] + ([] if "code_runner" in allowed else ["code_runner"])
        subj = comp.get("title") or clean_topic or raw[:90]
        primary_dv = next((d for d in deliverables if d.required and d.type in VISUAL_DELIVERABLE_TYPES), None)
        vis_contract = {
            "family": primary_dv.visualization_family if primary_dv else "",
            "exact_component_type": (comp_type or (primary_dv.exact_component_type if primary_dv else "")),
            "subject": (primary_dv.subject if primary_dv and primary_dv.subject else subj),
            "equation_or_dataset": primary_dv.equation_or_dataset if primary_dv else "",
            "required_labels_units": dict(primary_dv.required_labels_units or {}) if primary_dv else {},
            "interactivity_required": bool(primary_dv.interactivity_required) if primary_dv else is_interactive,
            "source_provenance": primary_dv.source_provenance if primary_dv else "local_knowledge",
            "necessity": primary_dv.necessity if primary_dv else "explicit",
        }
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.INTERACTIVE_EXPLANATION if is_interactive else IntentCategory.VISUALIZATION,
            response_mode=rmode,
            objective=f"Explain and render visual deliverable for '{subj}'" if any(d.type == DeliverableType.MARKDOWN and d.required for d in deliverables) else f"Render validated visual deliverable for '{subj}'",
            topic=clean_topic,
            subject=subj,
            requested_action="visualize",
            action_mode="analytical",
            entities=entities,
            exclusions=exclusions,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            constraints={
                "code_requested": code_requested,
                "suppress_unsolicited_plotting_code": not code_requested,
                "preserve_context_topic": bool(resolved_topic),
                "grounded_in_attachments": has_att,
            },
            allowed_tools=allowed,
            forbidden_tools=forbidden,
            required_outcomes=req_outcomes,
            canvas_hint=canvas_req or {},
            visualization=vis_contract,
            sources=att_sources,
        )
        ctr.validate()
        return ctr

    # 5. Pure Knowledge Explanation / Comparison / Tutorial / Educational Coding (Direct Streaming Chat, 0 external tools)
    has_exec = sig["has_exec"]
    has_any_operational_signal = bool(
        has_exec
        or sig["has_comm"]
        or sig["has_ui_op"]
        or sig["has_domain_nav"]
        or sig["has_web_media"]
        or sig["has_file_op"]
        or sig["has_office"]
        or sig["has_app_control"]
        or sig["has_setting_op"]
        or sig["domain_or_url_spans"]
    )
    if (
        (decision.kind == "chat" or (code_only_visual and not has_exec) or (mode_hint == "quick" and not has_any_operational_signal and not has_att))
        and not has_any_operational_signal
        and not has_att
        and mode_hint != "operate"
    ):
        rmode = ResponseMode.DETAILED_EXPLANATION
        intent_cat = IntentCategory.KNOWLEDGE_EXPLANATION
        if (
            code_only_visual
            or code_requested
            or _EDU_CODING_QA_RE.search(cmd)
            or re.search(
                r"(?:\bwrite\s+a\s+(?:python|java)\b"
                r"|\bwrite\s+a\s+c\+\+(?=\s|$|[.,!?])"
                r"|\bwrite\s+a\s+c\b(?:\s+(?:program|code|function|script|loop|algorithm))?"
                r"|\balgorithm\b|\bcode\s+example\b|\bpython\s+code\b"
                r"|\bfunction\s+in\s+(?:python|c\+\+|c|java|javascript|js|typescript|ts|go|rust|sql|bash|powershell)(?=\s|$|[.,!?]))",
                cmd_l,
            )
        ):
            rmode = ResponseMode.PROGRAMMING
            intent_cat = IntentCategory.CODE_GENERATION
        elif any(w in cmd_l for w in ("compare", "versus", " vs ", "difference between")):
            rmode = ResponseMode.COMPARISON
        elif any(w in cmd_l for w in ("teach me", "step-by-step", "step by step", "from zero", "tutorial")):
            rmode = ResponseMode.TUTORIAL
        elif any(w in cmd_l for w in ("solve ", "integral", "derivative", "equation", "formula")):
            rmode = ResponseMode.MATH_SOLUTION
        elif (
            (len(cmd.split()) <= 5 and bool(re.search(r"\b(?:hi|hello|hey|thanks|thank\s+you|who\s+are\s+you)\b", cmd_l)))
            or re.search(
                r"^(?:hi|hello|hey)(?:[\s,!]+aria\b)?[\s,!.]*(?:how\s+can\s+you\s+help|what\s+can\s+you\s+do|who\s+are\s+you)\b"
                r"|\b(?:how\s+can\s+you\s+help\s+me|what\s+can\s+you\s+do\s+for\s+me)\b",
                cmd_l,
            )
        ):
            rmode = ResponseMode.SHORT_ANSWER
            intent_cat = IntentCategory.GENERAL_CONVERSATION

        if mode_hint == "quick":
            rmode = ResponseMode.SHORT_ANSWER
        elif mode_hint == "explain":
            if rmode == ResponseMode.SHORT_ANSWER:
                rmode = ResponseMode.DETAILED_EXPLANATION
            intent_cat = IntentCategory.KNOWLEDGE_EXPLANATION if intent_cat == IntentCategory.GENERAL_CONVERSATION else intent_cat
        elif mode_hint == "create":
            if intent_cat == IntentCategory.KNOWLEDGE_EXPLANATION and not code_requested:
                rmode = ResponseMode.MIXED_RICH

        vis_meta = (
            {
                "family": "",
                "exact_component_type": "",
                "subject": clean_topic,
                "equation_or_dataset": "",
                "required_labels_units": {},
                "interactivity_required": False,
                "source_provenance": "local_knowledge",
                "necessity": "educational",
            }
            if (intent_cat in (IntentCategory.KNOWLEDGE_EXPLANATION, IntentCategory.MATHEMATICAL_COMPUTATION) and not code_requested and rmode != ResponseMode.SHORT_ANSWER and mode_hint != "quick")
            else {}
        )

        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=intent_cat,
            response_mode=rmode,
            objective=f"Answer and explain concisely & clearly: {raw}",
            topic=clean_topic,
            subject=clean_topic or raw[:80],
            requested_action="explain" if intent_cat != IntentCategory.CODE_GENERATION else "generate_code",
            action_mode="conversational" if intent_cat == IntentCategory.GENERAL_CONVERSATION else "explanatory",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            exclusions=exclusions,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            constraints={
                "requested_mode": mode_hint,
                "concise_quick_mode": mode_hint == "quick",
                **(
                    {"explanation_style": "first_principles"}
                    if mode_hint == "explain"
                    else {}
                ),
            },
            allowed_tools=[],
            forbidden_tools=[
                "code_runner",
                "browser_control",
                "desktop_automation",
                "file_manager",
                "office_suite",
                "content_generator",
                "visualizer",
            ],
            required_outcomes=[
                OutcomeRequirement("answer_streamed", "Relevant formatted answer delivered"),
                *(
                    [OutcomeRequirement("source_code_included", "Requested source code block included cleanly")]
                    if code_requested
                    else []
                ),
            ],
            visualization=vis_meta,
        )
        ctr.validate()
        return ctr

    # 6. Code Execution & Compilation Tasks (single or compound e.g. create + compile + open result)
    if has_exec and not _has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set) and not sig["has_comm"] and not sig["has_domain_nav"]:
        wants_open_res = bool(re.search(r"\b(?:open|launch|show|display)\s+(?:the\s+|its\s+)?(?:result|output|app|window|file|executable|program)\b", aff_l))
        exec_tools = ["code_runner"] + (["file_manager"] if (sig["has_file_op"] or has_att) else []) + (["desktop_automation"] if wants_open_res else [])
        exec_outcomes = [
            OutcomeRequirement("code_ran", "Code compiled/executed via code_runner"),
            OutcomeRequirement("tests_passed", "Tests verified without errors"),
        ]
        if wants_open_res:
            exec_outcomes.append(OutcomeRequirement("desktop_action_verified", "Result opened/verified"))
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.COMBINED_WORKFLOW if wants_open_res else (IntentCategory.DEBUGGING if "debug" in aff_l or "fix " in aff_l else IntentCategory.CODE_EXECUTION),
            response_mode=ResponseMode.PROGRAMMING,
            objective=raw,
            subject=clean_topic or "code execution",
            requested_action="execute_code",
            action_mode="executable",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=[DeliverableSpec(type=DeliverableType.ACTION, required=True, detail="Verified compilation/execution output")] + deliverables,
            code_requested=True,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC if not wants_open_res else RouteConfidence.SEMANTIC_REQUIRED,
            allowed_tools=exec_tools,
            forbidden_tools=[t for t in ("browser_control", "content_generator", "office_suite", "visualizer") if t not in exec_tools],
            required_outcomes=exec_outcomes,
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 7. Clear Standalone File Management / Search Tasks (only when not mixed with browser/comm/office)
    if (
        aff_l
        and any(
            w in aff_l
            for w in (
                "organize", "duplicate", "zip ", "unzip ", "rename file",
                "downloads folder", "list files", "clean up",
                "find file", "find all file", "search file", "search my file", "locate file", "find my ",
            )
        )
        and not _EXPLICIT_WEB_MEDIA_RE.search(aff)
        and not sig["has_domain_nav"]
        and not sig["has_comm"]
        and not sig["has_office"]
    ):
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.FILE_MANAGEMENT,
            response_mode=ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=clean_topic or "local files",
            requested_action="manage_files",
            action_mode="executable",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=deliverables,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            allowed_tools=["file_manager"],
            forbidden_tools=["browser_control", "content_generator", "code_runner"],
            required_outcomes=[OutcomeRequirement("file_op", "File operation completed safely with approval where required")],
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 8. Simple Web Research or Simple Browser Launch (non-communication, non-compound, non-form-fill)
    has_simple_browser_or_research = bool(
        aff_l
        and "open_browser" not in excl_set
        and not sig["has_comm"]
        and not sig["is_compound"]
        and not sig["quoted_spans"]
        and not re.search(r"\b(?:fill|type|submit|post|publish|login|sign\s+in|click|select|message|reply|comment|delete|purchase|buy)\b", aff_l)
        and (
            _EXPLICIT_WEB_MEDIA_RE.search(aff)
            or re.search(
                r"(?:\b(?:open|launch|start|close)\s+(?:the\s+|my\s+)?(?:chrome|google\s+chrome|edge|microsoft\s+edge|firefox|browser)\b"
                r"|\b(?:search\s+(?:the\s+)?web|search\s+online|research\s+online|look\s+up\s+online)\b)",
                aff_l,
            )
            or (sig["domain_or_url_spans"] and re.search(r"\b(?:summarize|summary|extract|read|what\s+does)\b", aff_l))
        )
    )
    if has_simple_browser_or_research:
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = next((e.raw_text for e in entities if e.entity_type == "service"), "")
        is_research = any(w in aff_l for w in ("research", "find out", "look up", "summarize", "latest", "extract", "read ")) and not re.search(r"\b(?:open|launch|start)\s+(?:in\s+browser|chrome|edge|firefox|browser)\b", aff_l)
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.WEB_RESEARCH if is_research else IntentCategory.BROWSER_OPERATION,
            response_mode=ResponseMode.RESEARCH_REPORT if is_research else ResponseMode.ACTION_RESULT,
            objective=raw,
            subject=svc or app or "web browser",
            target_resource=svc or app or "web browser",
            requested_action="web_research" if is_research else "open_browser",
            action_mode="executable",
            application=app,
            service=svc,
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=deliverables,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            allowed_tools=["browser_control"] + (["desktop_automation"] if app else []) + (["content_generator", "office_suite"] if is_research and _has_explicit_office_creation_intent(aff_l, exclusions=excl_set) else []),
            forbidden_tools=(["code_runner"] + ([] if app else ["desktop_automation"])) if is_research else (["content_generator", "office_suite", "code_runner"] + ([] if app else ["desktop_automation"])),
            required_outcomes=[
                *([] if not app else [OutcomeRequirement("app_open", f"{app} opened")]),
                OutcomeRequirement("browser_verified", "Target page loaded or research retrieved"),
            ],
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 8b. Attached Document Analysis / Problem-Solving / Summarization (ONLY when not creating Office docs or running external browser/comm/code tools)
    if (
        has_att
        and not _has_explicit_office_creation_intent(aff_l, has_attachments=True, exclusions=excl_set)
        and not sig["has_domain_nav"]
        and not sig["has_comm"]
        and not sig["has_exec"]
    ):
        att_sources: list[dict[str, Any]] = []
        for att in (eff_attachments or [])[:8]:
            ap = str(att.get("path") or "").strip()
            aname = str(att.get("name") or (Path(ap).name if ap else "attachment")).strip()
            att_sources.append({
                "kind": "attached_file",
                "name": aname,
                "path": ap,
                "status": "pending_extraction",
                "role": "input_source",
            })

        from core.document_intel import _extract_section_requests
        formatting_pref = extract_formatting_preference(raw)
        explicit_secs = _extract_section_requests(cmd)
        target_sections = [f"{k.title()} {v.upper() if len(v) == 1 else v}" for k, v in explicit_secs]
        partial_visible = bool(re.search(r"\b(?:visible\s+part|partially\s+visible|readable\s+part|readable\s+only|what\s+is\s+visible)\b", cmd_l))
        follow_up_merged = False
        ref_msgs: list[int] = []
        prior_obj = ""

        if is_doc_fu and isinstance(prior_doc, dict):
            follow_up_merged = True
            if prior_doc.get("message_id") is not None:
                try:
                    ref_msgs.append(int(prior_doc["message_id"]))
                except (TypeError, ValueError):
                    pass
            prior_scope = prior_doc.get("scope") if isinstance(prior_doc.get("scope"), dict) else {}
            prior_cov = prior_doc.get("coverage") if isinstance(prior_doc.get("coverage"), dict) else {}
            if not target_sections:
                prior_secs = prior_scope.get("target_sections") or prior_cov.get("target_sections") or []
                if not prior_secs and prior_doc.get("command"):
                    prior_secs = [
                        f"{k.title()} {v.upper() if len(v) == 1 else v}"
                        for k, v in _extract_section_requests(str(prior_doc["command"]))
                    ]
                target_sections = list(prior_secs)
            if not formatting_pref:
                formatting_pref = str(prior_doc.get("formatting") or "") or extract_formatting_preference(str(prior_doc.get("command") or ""))
            prior_obj = str(prior_doc.get("objective") or "")

        scope_obj = {
            "target_sections": target_sections,
            "partial_visible_only": partial_visible,
            "follow_up_merged": follow_up_merged,
        }
        has_math_solve = bool(
            re.search(r"\b(?:solve|calculate|derive|formula|prove|tutorial|question|problem|equation)\b", cmd_l)
            or (follow_up_merged and re.search(r"\b(?:solve|formula|derive|question)\b", str((prior_doc or {}).get("command") or ""), re.I))
        )
        doc_delivs = [
            d for d in deliverables
            if d.type in (DeliverableType.MARKDOWN, DeliverableType.MATHEMATICS, DeliverableType.SOURCE_CODE)
        ] or [
            DeliverableSpec(type=DeliverableType.MARKDOWN, required=True, detail="Structured grounded response from attached document")
        ]
        if has_math_solve and not any(d.type == DeliverableType.MATHEMATICS for d in doc_delivs):
            doc_delivs.append(DeliverableSpec(type=DeliverableType.MATHEMATICS, required=True, detail="LaTeX formulas and step-by-step derivations"))
        rmode = ResponseMode.MATH_SOLUTION if has_math_solve else ResponseMode.DETAILED_EXPLANATION
        eff_obj = (
            f"Analyze attached document(s) ({', '.join(target_sections)}) and solve readable questions"
            if (follow_up_merged and target_sections)
            else (prior_obj if (follow_up_merged and prior_obj and len(raw.split()) <= 16) else f"Analyze attached document(s) and fulfill request accurately: {raw}")
        )
        if partial_visible:
            eff_obj += " (readable/visible portion only)"

        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.MATHEMATICAL_COMPUTATION if has_math_solve else IntentCategory.INFORMATION_RETRIEVAL,
            response_mode=rmode,
            objective=eff_obj,
            topic=clean_topic or (att_sources[0]["name"] if att_sources else ""),
            subject=", ".join(target_sections) or (att_sources[0]["name"] if att_sources else clean_topic),
            requested_action="solve_document" if has_math_solve else "analyze_document",
            action_mode="analytical",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            exclusions=exclusions,
            deliverables=doc_delivs,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            constraints={
                "grounded_in_attachments": True,
                "preserve_response_format": bool(formatting_pref),
                "partial_coverage_authorized": partial_visible,
            },
            allowed_tools=["file_manager"] + (["code_runner"] if code_requested else []),
            forbidden_tools=["office_suite", "content_generator", "browser_control", "desktop_automation"] + ([] if code_requested else ["code_runner"]),
            required_outcomes=[
                OutcomeRequirement("source_accessed", "Attached document(s) extracted and grounded"),
                OutcomeRequirement("document_covered", "All requested sections/questions in attached document(s) covered"),
                OutcomeRequirement("explanation_delivered", "Complete formatted solution delivered from grounded source"),
            ],
            sources=att_sources,
            relevant_sources=att_sources,
            referenced_messages=ref_msgs,
            scope=scope_obj,
            formatting=formatting_pref,
        )
        ctr.validate()
        return ctr

    # 9. PowerPoint / Excel / Document Creation (including compound attached-PDF-to-presentation!)
    create_mode_office = bool(
        mode_hint == "create"
        and not has_att
        and aff_l
        and "create_document" not in excl_set
        and re.search(r"\b(?:powerpoint|presentation|pptx?|slide\s*deck|slides|excel|spreadsheet|\.xlsx|workbook|tracker)\b|\.(?:pptx?|ppt)\b", aff_l)
    )
    if (_has_explicit_office_creation_intent(aff_l, has_attachments=has_att, exclusions=excl_set) or create_mode_office) and not sig["has_domain_nav"] and not sig["has_comm"]:
        from core.doc_formatting import build_validated_document_metadata, extract_document_numerics

        save_folder = extract_requested_save_dir(raw)
        num_meta = extract_document_numerics(raw)
        inferred_dt = (
            "pptx"
            if re.search(r"\b(?:powerpoint|presentation|pptx?|slide\s*deck|pitch\s*deck|slides)\b|\.(?:pptx?|ppt)\b", aff_l)
            else ("pdf" if re.search(r"\bpdf\b|\.pdf\b", aff_l) else ("xlsx" if re.search(r"\b(?:excel|spreadsheet|workbook|\.xlsx)\b", aff_l) else "docx"))
        )
        doc_meta = build_validated_document_metadata(raw, doc_type=inferred_dt, style="slides" if inferred_dt == "pptx" else "report", save_dir=save_folder)
        att_sources = [
            {
                "kind": "attached_file",
                "name": str(att.get("name") or Path(str(att.get("path") or "attachment")).name).strip(),
                "path": str(att.get("path") or "").strip(),
                "status": "pending_extraction",
                "role": "input_source",
            }
            for att in (eff_attachments or [])[:8]
        ] if has_att else []
        req_outs = [OutcomeRequirement("file_verified", "Requested deliverable saved & verified on disk")]
        if has_att:
            req_outs.insert(0, OutcomeRequirement("source_accessed", "Attached input source extracted and grounded"))
        explicit_vis_doc = bool(
            re.search(
                r"\b(?:chart|graph|plot|diagram|flowchart|visuali[sz]e|visualization|widget|histogram|scatter|pie\s+chart|bar\s+chart|line\s+chart)\b",
                aff_l,
            )
        )
        doc_deliverables = [
            d for d in deliverables
            if d.type != DeliverableType.DOCUMENT and (explicit_vis_doc or d.type not in VISUAL_DELIVERABLE_TYPES)
        ] + [DeliverableSpec(type=DeliverableType.DOCUMENT, required=True, detail="Office/PDF file")]
        ctr = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=IntentCategory.DOCUMENT_CREATION if not has_att else IntentCategory.COMBINED_WORKFLOW,
            response_mode=ResponseMode.ARTIFACT_RESULT,
            objective=f"Create verified {inferred_dt.upper()} document on '{doc_meta.clean_title}'" + (f" saved in {save_folder}" if save_folder else ""),
            subject=doc_meta.clean_title,
            topic=doc_meta.clean_title,
            requested_action="create_artifact",
            action_mode="creative",
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=doc_deliverables,
            route_confidence=RouteConfidence.HIGH_DETERMINISTIC,
            constraints={
                "grounded_in_attachments": has_att,
                "clean_title": doc_meta.clean_title,
                "short_header": doc_meta.short_header,
                "filename_stem": doc_meta.filename_stem,
                **({"slide_count": num_meta["slide_count"]} if num_meta.get("slide_count") is not None else {}),
                **({"page_count": num_meta["page_count"]} if num_meta.get("page_count") is not None else {}),
                **({"speaker_count": num_meta["speaker_count"]} if num_meta.get("speaker_count") is not None else {}),
                **({"duration_minutes": num_meta["duration_minutes"]} if num_meta.get("duration_minutes") is not None else {}),
                **({"example_count": num_meta["example_count"]} if num_meta.get("example_count") is not None else {}),
                **({"save_directory": save_folder} if save_folder else {}),
            },
            allowed_tools=["content_generator", "office_suite", "file_manager", "desktop_automation"],
            forbidden_tools=["code_runner"],
            required_outcomes=req_outs,
            sources=att_sources,
            relevant_sources=att_sources,
            authorization_required=True,
        )
        ctr.validate()
        return ctr

    # 10. Confidence-Aware Semantic Routing (Tier 2: Semantic Required | Tier 3: Genuine Ambiguity / Clarification)
    known_tools = {
        "visualizer",
        "file_manager",
        "office_suite",
        "content_generator",
        "code_runner",
        "browser_control",
        "desktop_automation",
        "system_info",
    }

    # Tier 3 early check: critical missing target/payload in an operational communication request
    if sig["has_comm"] and not has_att:
        missing_bits: list[str] = []
        if not op_details.get("service") and not op_details.get("target_app"):
            missing_bits.append("target application or website")
        if not op_details.get("recipient"):
            missing_bits.append("recipient or chat name")
        if not op_details.get("message_payload"):
            missing_bits.append("message content")
        # Require clarification when target is missing with another field, OR recipient is missing,
        # OR both recipient and message content are missing (e.g. "Send a message on WhatsApp").
        # Allow compose/draft requests that specify a recipient without a verbatim body (e.g. "write a birthday invitation email to ...").
        is_compose_req = bool(re.search(r"\b(?:write|draft|compose|generate|create)\b", aff_l))
        if (len(missing_bits) >= 2 and not op_details.get("service")) or (
            not op_details.get("recipient")
            and (not op_details.get("message_payload") or not is_compose_req)
        ) or (not op_details.get("message_payload") and not is_compose_req):
            ctr = TaskContract(
                raw_command=raw,
                normalized_command=cmd,
                intent=IntentCategory.COMMUNICATION,
                response_mode=ResponseMode.CLARIFICATION,
                objective=f"Clarify missing operational parameters before messaging: {raw}",
                subject="messaging clarification",
                requested_action="clarify_parameters",
                action_mode="preparation",
                entities=entities,
                literal_payloads=literal_payloads,
                protected_spans=protected_spans,
                operation_details=op_details,
                exclusions=exclusions,
                ambiguities=missing_bits,
                route_confidence=RouteConfidence.CLARIFICATION_OR_UNSUPPORTED,
                allowed_tools=[],
                forbidden_tools=sorted(known_tools),
                required_outcomes=[OutcomeRequirement("clarification_requested", f"Ask user to specify {', '.join(missing_bits)}")],
            )
            ctr.validate()
            return ctr

    def _build_deterministic_operational_fallback(route_conf: str = RouteConfidence.SEMANTIC_REQUIRED) -> TaskContract:
        """Build a generalized, verified, least-privilege operational contract without hardcoding sites or examples."""
        tools_needed: list[str] = []
        outcomes: list[OutcomeRequirement] = []
        steps: list[PlanStepContract] = []
        chosen_intent = IntentCategory.DESKTOP_OPERATION
        chosen_mode = ResponseMode.ACTION_RESULT
        action_mode = "preparation" if sem.get("preparation_only") else "executable"
        app = next((e.raw_text for e in entities if e.entity_type == "application"), "")
        svc = (
            op_details.get("service")
            or next((e.raw_text for e in entities if e.entity_type == "service"), None)
            or next((e.raw_text for e in entities if e.entity_type in ("domain", "url")), "")
        )
        target_res = str(svc or app or "")

        if sig["has_comm"] or sig["has_domain_nav"] or sig["domain_or_url_spans"] or sig["has_web_media"]:
            is_readonly_web = (
                not sig["has_comm"]
                and not sig["has_web_media"]
                and not sig["has_office"]
                and not sig["has_file_op"]
                and not re.search(r"\b(?:open\s+in\s+(?:the\s+)?browser|click|fill|type|play|pause|scroll|submit|login|log\s+in|watch)\b", aff_l)
                and re.search(r"\b(?:summarize|summary|extract|read|what\s+(?:is|are|does)|research|look\s+up|find\s+out|overview)\b", aff_l)
            )
            if sig["has_comm"]:
                chosen_intent = IntentCategory.COMMUNICATION
            elif is_readonly_web:
                chosen_intent = IntentCategory.WEB_RESEARCH
                chosen_mode = ResponseMode.RESEARCH_REPORT
            else:
                chosen_intent = IntentCategory.BROWSER_OPERATION
            if sig["has_office"] or (sig["has_file_op"] and re.search(r"\b(?:save|write|export|download)\b", aff_l)):
                chosen_intent = IntentCategory.COMBINED_WORKFLOW
            if "open_browser" not in excl_set:
                tools_needed.append("browser_control")
            has_desktop_target = bool(app or (not sig["domain_or_url_spans"] and not svc))
            if has_desktop_target:
                if "open_app" not in excl_set:
                    tools_needed.append("desktop_automation")
            if sig["has_office"] and "create_document" not in excl_set:
                tools_needed.extend(["content_generator", "office_suite"])
            if sig["has_file_op"] or has_att:
                tools_needed.append("file_manager")
            if sig["has_visual"] and not code_only_visual:
                tools_needed.append("visualizer")

            step_n = 1
            if svc or sig["domain_or_url_spans"]:
                outcomes.append(OutcomeRequirement("site_loaded", f"Verified target page/origin '{svc}' loaded"))
                steps.append(PlanStepContract(step_n, f"Navigate to {svc}", tool="browser_control", purpose="Load target site and inspect state", expected_result=f"{svc} loaded cleanly"))
                step_n += 1
            if sig["has_comm"]:
                rec = op_details.get("recipient") or "requested recipient"
                outcomes.append(OutcomeRequirement("target_disambiguated", f"Verified target conversation/recipient '{rec}' selected"))
                steps.append(PlanStepContract(step_n, f"Locate and disambiguate '{rec}'", tool=tools_needed[0] if tools_needed else "browser_control", purpose="Locate exact recipient", expected_result="Matching conversation open"))
                step_n += 1
                if op_details.get("message_payload") or literal_payloads:
                    outcomes.append(OutcomeRequirement("message_prepared", "Exact user message prepared in composer"))
                if op_details.get("transmit_requested", True) and not sem.get("preparation_only"):
                    outcomes.append(OutcomeRequirement("message_sent", f"Authorized message sent and observed for '{rec}'"))
                else:
                    outcomes.append(OutcomeRequirement("no_prohibited_action", "Message not sent per user restriction"))
            elif chosen_intent == IntentCategory.COMBINED_WORKFLOW:
                if "office_suite" in tools_needed:
                    outcomes.append(OutcomeRequirement("file_verified", "Saved output artifact verified on disk"))
                if "file_manager" in tools_needed:
                    outcomes.append(OutcomeRequirement("file_op", "Local file operation verified"))
                outcomes.append(OutcomeRequirement("browser_action_verified", "Browser inspection/navigation verified"))
            else:
                outcomes.append(OutcomeRequirement("browser_action_verified", f"Requested browser operation verified on {svc or 'page'}"))

        elif sig["has_file_op"] or has_att:
            chosen_intent = IntentCategory.COMBINED_WORKFLOW if (sig["has_office"] or sig["has_exec"] or sig["has_visual"]) else IntentCategory.FILE_MANAGEMENT
            tools_needed = ["file_manager"]
            if sig["has_office"] and "create_document" not in excl_set:
                tools_needed.extend(["content_generator", "office_suite"])
            needs_escape_code = sig["has_exec"] or bool(
                re.search(r"\b(?:csv|json|xml|yaml|batch|bulk|transform|convert\s+images?|resize|merge|aggregate|parse|filter\s+rows|powershell|automate)\b", aff_l)
            )
            if needs_escape_code and "execute_code" not in excl_set:
                tools_needed.append("code_runner")
            if sig["has_visual"] and not code_only_visual:
                tools_needed.append("visualizer")
            outcomes.append(OutcomeRequirement("file_op" if not has_att else "source_accessed", "File operation or source grounding verified"))

        elif sig["has_app_control"] or sig["has_setting_op"] or sig["has_ui_op"] or sig["operate_mode"]:
            chosen_intent = IntentCategory.DESKTOP_OPERATION
            needs_sys = bool(re.search(r"\b(?:cpu|ram|gpu|vram|disk|storage|battery|hardware|specs|diagnostics)\b", aff_l))
            needs_escape = bool(re.search(r"\b(?:csv|json|batch|bulk|powershell|python|script|process\s+files|transform|convert)\b", aff_l)) and "execute_code" not in excl_set
            tools_needed = ["desktop_automation"] + (["system_info"] if needs_sys else []) + (["code_runner", "file_manager"] if needs_escape else [])
            if sig["has_ui_op"] and "open_browser" not in excl_set and not app and sig["domain_or_url_spans"]:
                tools_needed.append("browser_control")
            outcomes.append(OutcomeRequirement("desktop_action_verified", "Requested desktop/UI operation verified"))

        elif re.search(r"\b(?:csv|json|batch|bulk|powershell|python|script|transform|aggregate|compute|calculate|extract)\b", aff_l) and "execute_code" not in excl_set:
            # Universal Escape Hatch: custom data/file/computational tasks lacking a dedicated tool use sandboxed code_runner
            chosen_intent = IntentCategory.CODE_EXECUTION
            tools_needed = ["code_runner", "file_manager"]
            outcomes.append(OutcomeRequirement("code_ran", "Sandboxed script executed and verified on disk/stdout"))

        tools_needed = list(dict.fromkeys(t for t in tools_needed if t in known_tools))
        if not tools_needed:
            return TaskContract(
                raw_command=raw,
                normalized_command=cmd,
                intent=IntentCategory.GENERAL_CONVERSATION,
                response_mode=ResponseMode.CLARIFICATION,
                objective=raw,
                subject=clean_topic or raw[:80],
                requested_action="clarify_or_report_limitation",
                action_mode="preparation",
                entities=entities,
                literal_payloads=literal_payloads,
                protected_spans=protected_spans,
                operation_details=op_details,
                exclusions=exclusions,
                ambiguities=["Unable to identify a concrete authorized action or target from the request."],
                route_confidence=RouteConfidence.CLARIFICATION_OR_UNSUPPORTED,
                allowed_tools=[],
                forbidden_tools=sorted(known_tools),
                required_outcomes=[OutcomeRequirement("clarification_requested", "Clarify target or limitation honestly")],
            )

        ctr_fb = TaskContract(
            raw_command=raw,
            normalized_command=cmd,
            intent=chosen_intent,
            response_mode=chosen_mode,
            objective=raw,
            topic=clean_topic or target_res,
            subject=target_res or clean_topic or raw[:80],
            requested_action=op_details.get("kind") or chosen_intent,
            action_mode=action_mode,
            application=app,
            service=str(svc),
            target_resource=target_res,
            entities=entities,
            literal_payloads=literal_payloads,
            protected_spans=protected_spans,
            operation_details=op_details,
            exclusions=exclusions,
            deliverables=deliverables,
            code_requested=code_requested,
            resolved_context_topic=resolved_topic,
            route_confidence=route_conf,
            constraints={
                "requested_mode": mode_hint,
                "grounded_in_attachments": has_att,
                "prepare_only": bool(sem.get("preparation_only")),
                "do_not_send": "send_message" in excl_set,
                "do_not_overwrite": "do_not_overwrite" in excl_set,
            },
            allowed_tools=tools_needed,
            forbidden_tools=sorted(t for t in known_tools if t not in set(tools_needed)),
            required_outcomes=outcomes,
            plan_steps=steps,
            authorization_required=True,
        )
        ctr_fb.validate()
        return ctr_fb

    _VALID_INTENT_TOOLS: dict[str, tuple[list[str], str]] = {
        IntentCategory.GENERAL_CONVERSATION: ([], ResponseMode.SHORT_ANSWER),
        IntentCategory.KNOWLEDGE_EXPLANATION: ([], ResponseMode.DETAILED_EXPLANATION),
        IntentCategory.MATHEMATICAL_COMPUTATION: (["code_runner"], ResponseMode.MATH_SOLUTION),
        IntentCategory.INFORMATION_RETRIEVAL: (["file_manager", "system_info", "browser_control"], ResponseMode.SHORT_ANSWER),
        IntentCategory.DATA_ANALYSIS: (["code_runner", "file_manager", "visualizer"], ResponseMode.MIXED_RICH),
        IntentCategory.DEBUGGING: (["code_runner", "file_manager"], ResponseMode.PROGRAMMING),
        IntentCategory.CODE_GENERATION: ([], ResponseMode.PROGRAMMING),
        IntentCategory.VISUALIZATION: (["visualizer"], ResponseMode.MIXED_RICH),
        IntentCategory.INTERACTIVE_EXPLANATION: (["visualizer"], ResponseMode.INTERACTIVE_EXPLANATION),
        IntentCategory.FILE_MANAGEMENT: (["file_manager"], ResponseMode.ACTION_RESULT),
        IntentCategory.DOCUMENT_CREATION: (["content_generator", "office_suite", "file_manager"], ResponseMode.ARTIFACT_RESULT),
        IntentCategory.DOCUMENT_MODIFICATION: (["office_suite", "file_manager", "desktop_automation"], ResponseMode.ARTIFACT_RESULT),
        IntentCategory.CODE_EXECUTION: (["code_runner"], ResponseMode.PROGRAMMING),
        IntentCategory.BROWSER_OPERATION: (["browser_control"], ResponseMode.ACTION_RESULT),
        IntentCategory.COMMUNICATION: (["browser_control", "desktop_automation"], ResponseMode.ACTION_RESULT),
        IntentCategory.WEB_RESEARCH: (["browser_control"], ResponseMode.RESEARCH_REPORT),
        IntentCategory.MEDIA_PLAYBACK: (["browser_control"], ResponseMode.ACTION_RESULT),
        IntentCategory.DESKTOP_OPERATION: (["desktop_automation"], ResponseMode.ACTION_RESULT),
        IntentCategory.COMBINED_WORKFLOW: (["browser_control", "desktop_automation", "file_manager", "office_suite", "content_generator", "code_runner", "visualizer"], ResponseMode.ACTION_RESULT),
    }

    # Fast Tier-1 deterministic path when ALL critical operational communication slots are explicitly supplied without conflicts
    if (
        sig["has_comm"]
        and (sig["domain_or_url_spans"] or op_details.get("service"))
        and op_details.get("recipient")
        and op_details.get("message_payload")
        and not sig["has_office"]
        and not sig["has_exec"]
        and not sig["has_visual"]
        and not sig["has_file_op"]
        and (not sem.get("explanatory_text", "").strip() or bool(sem.get("preparation_only")))
    ):
        return _build_deterministic_operational_fallback(RouteConfidence.HIGH_DETERMINISTIC)

    # Fast Tier-1 path for unambiguous single-domain browser UI sequences with explicit URL/domain
    if (
        sig["domain_or_url_spans"]
        and sig["has_ui_op"]
        and not sig["has_setting_op"]
        and not sig["has_office"]
        and not sig["has_exec"]
        and not sig["has_visual"]
        and not sig["has_file_op"]
        and not sig["has_app_control"]
        and not re.search(r"\b(?:stuff|things?|whatever|something|figure\s+out)\b", aff_l)
        and not sem.get("explanatory_text", "").strip()
    ):
        return _build_deterministic_operational_fallback(RouteConfidence.HIGH_DETERMINISTIC)

    if inference_manager is not None:
        try:
            from models.base_client import parse_llm_json_response

            cap_summary = (
                "Tools: browser_control(navigate,get_state,click,fill,press,search_and_select,media_control,download_file,extract_page,search_extract); "
                "desktop_automation(open_app,close_app,list_windows,focus_window,arrange_window,inspect_controls,click_control,type_text,shortcut,capture_and_read,whatsapp_message); "
                "file_manager(list,read,read_pdf,create,write,copy,move,rename,delete,organize_preview,organize_apply,archive_*); "
                "office_suite(docx,xlsx,pptx,pdf); content_generator; code_runner(python,c,cpp,powershell); visualizer; system_info."
            )
            _CONTRACT_SCHEMA = {
                "type": "object",
                "required": ["intent", "action_mode", "allowed_tools"],
                "properties": {
                    "intent": {"type": "string"},
                    "action_mode": {"type": "string"},
                    "target_resource": {"type": "string"},
                    "subject": {"type": "string"},
                    "objective": {"type": "string"},
                    "exclusions": {"type": "array", "items": {"type": "string"}},
                    "allowed_tools": {"type": "array", "items": {"type": "string"}},
                    "deliverables": {"type": "array", "items": {"type": "string"}},
                    "required_outcomes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                                "name": {"type": "string"},
                            },
                        },
                    },
                    "ambiguities": {"type": "array", "items": {"type": "string"}},
                },
            }
            prompt = (
                "Resolve the user's semantic intent into a structured operational plan without altering protected literals or overriding negations.\n"
                f"Request: {raw}\n"
                f"Protected Literals: domains/urls={[sp['raw'] for sp in protected_spans if sp['kind'] in ('domain','url')]}, "
                f"paths={[sp['raw'] for sp in protected_spans if sp['kind'] in ('file_path','filename')]}, "
                f"payloads={[p['value'] for p in literal_payloads]}\n"
                f"Extracted Operation Hints: {op_details}\n"
                f"Detected Exclusions: {exclusions}\n"
                f"{cap_summary}\n"
                'JSON schema: {"intent":"general_conversation|knowledge_explanation|code_generation|file_management|document_creation|document_modification|code_execution|browser_operation|communication|web_research|desktop_operation|combined_workflow|visualization","action_mode":"conversational|explanatory|analytical|creative|executable|preparation","target_resource":"...","subject":"...","objective":"...","exclusions":[],"allowed_tools":["tool1"],"deliverables":["markdown|file|source_code|action|mathematical_graph"],"required_outcomes":[{"key":"site_loaded|target_disambiguated|message_prepared|message_sent|browser_action_verified|desktop_action_verified|file_op|file_verified|code_ran|visual_rendered|source_accessed|no_prohibited_action","name":"..."}],"ambiguities":[]}'
            )
            _sys_plan_prompt = (
                "Classify user intent semantically: distinguish explaining how to do something from asking to execute it; "
                "honor negations/exclusions (e.g. 'don't send it' => preparation mode + exclusion send_message); "
                "preserve domains, recipients, paths, and quoted payloads verbatim; never mark executable tasks complete on prose alone."
            )
            _gj_kwargs: dict[str, Any] = {
                "prompt": prompt,
                "system_prompt": _sys_plan_prompt,
                "max_tokens": 320,
                "json_schema": _CONTRACT_SCHEMA,
            }
            if cancel_event is not None:
                _gj_kwargs["cancel_event"] = cancel_event
            try:
                jr_raw = inference_manager.generate_json(**_gj_kwargs)
            except TypeError:
                _gj_kwargs.pop("json_schema", None)
                try:
                    jr_raw = inference_manager.generate_json(**_gj_kwargs)
                except TypeError:
                    _gj_kwargs.pop("cancel_event", None)
                    jr_raw = inference_manager.generate_json(**_gj_kwargs)
            if isinstance(jr_raw, str):
                from models.base_client import LLMResponse
                jr_raw = LLMResponse(text=jr_raw, model="json", provider="local", success=True)
            jr = parse_llm_json_response(jr_raw)
            parsed = jr.parsed if (jr.success and isinstance(jr.parsed, dict)) else None
            if parsed:
                c_intent = str(parsed.get("intent") or "").strip().lower()
                # Deterministic override: planner cannot downgrade an explicit operational request into tool-free explanation!
                explicit_op_evidence = bool(
                    sig["has_comm"] or sig["has_domain_nav"] or sig["domain_or_url_spans"]
                    or sig["has_file_op"] or sig["has_exec"] or sig["has_office"]
                )
                if c_intent in (IntentCategory.GENERAL_CONVERSATION, IntentCategory.KNOWLEDGE_EXPLANATION, IntentCategory.CODE_GENERATION) and explicit_op_evidence:
                    return _build_deterministic_operational_fallback()

                if c_intent in _VALID_INTENT_TOOLS:
                    default_tools, c_mode = _VALID_INTENT_TOOLS[c_intent]
                    raw_tools = parsed.get("allowed_tools")
                    p_excl = [str(x).strip().lower() for x in (parsed.get("exclusions") or []) if str(x).strip()]
                    merged_excl = list(dict.fromkeys(exclusions + p_excl))
                    if c_intent in (
                        IntentCategory.GENERAL_CONVERSATION,
                        IntentCategory.KNOWLEDGE_EXPLANATION,
                        IntentCategory.CODE_GENERATION,
                    ):
                        c_allowed: list[str] = []
                    elif isinstance(raw_tools, list) and raw_tools:
                        req_t = [str(t).strip() for t in raw_tools if str(t).strip() in known_tools]
                        scoped_pool = set(default_tools) or known_tools
                        c_allowed = [t for t in req_t if t in scoped_pool] or list(default_tools)
                    else:
                        c_allowed = list(default_tools)

                    # Ensure compound or domain/comm signals retain required tools deterministically
                    if (sig["has_comm"] or sig["domain_or_url_spans"]) and "open_browser" not in merged_excl and "browser_control" not in c_allowed and c_intent != IntentCategory.FILE_MANAGEMENT:
                        c_allowed.append("browser_control")
                    if sig["has_comm"] and not sig["domain_or_url_spans"] and "desktop_automation" not in c_allowed and "open_app" not in merged_excl:
                        c_allowed.append("desktop_automation")
                    # Strip redundant desktop_automation when explicit web URL/domain handles web/communication cleanly
                    app_ent_chk = next((e.raw_text for e in entities if e.entity_type == "application"), "")
                    if (sig["domain_or_url_spans"] or c_intent in (IntentCategory.BROWSER_OPERATION, IntentCategory.WEB_RESEARCH)) and not app_ent_chk:
                        c_allowed = [t for t in c_allowed if t != "desktop_automation"] or ["browser_control"]
                    if c_intent == IntentCategory.DESKTOP_OPERATION and not re.search(r"\b(?:cpu|ram|gpu|vram|disk|storage|battery|hardware|specs|diagnostics)\b", aff_l):
                        c_allowed = [t for t in c_allowed if t != "system_info"] or ["desktop_automation"]

                    c_delivs = list(deliverables)
                    raw_delivs = parsed.get("deliverables")
                    if isinstance(raw_delivs, list) and raw_delivs:
                        deliv_alias = {"file": DeliverableType.DOCUMENT, "code_execution": DeliverableType.ACTION}
                        valid_deliv_types = {
                            DeliverableType.MARKDOWN,
                            DeliverableType.SOURCE_CODE,
                            DeliverableType.ACTION,
                            DeliverableType.DOCUMENT,
                            DeliverableType.MATHEMATICAL_GRAPH,
                            DeliverableType.INTERACTIVE_WIDGET,
                            DeliverableType.DATA_CHART,
                            DeliverableType.DIAGRAM,
                            DeliverableType.FLOWCHART,
                        }
                        existing_by_type = {d.type: d for d in deliverables}
                        mapped_delivs = []
                        seen_dt: set[str] = set()
                        for dt in raw_delivs:
                            canon_dt = deliv_alias.get(str(dt).strip().lower(), str(dt).strip())
                            if canon_dt in valid_deliv_types and canon_dt not in seen_dt:
                                seen_dt.add(canon_dt)
                                if canon_dt in existing_by_type:
                                    mapped_delivs.append(existing_by_type[canon_dt])
                                else:
                                    mapped_delivs.append(DeliverableSpec(type=canon_dt, required=True, detail="Classified deliverable"))
                        for orig_d in deliverables:
                            if orig_d.required and orig_d.type not in seen_dt:
                                mapped_delivs.append(orig_d)
                                seen_dt.add(orig_d.type)
                        if mapped_delivs:
                            c_delivs = mapped_delivs

                    c_forbidden = sorted(t for t in known_tools if t not in set(c_allowed))
                    # Preserve full immutable objective if planner returned a shortened summary
                    p_obj = str(parsed.get("objective") or "").strip()
                    c_obj = raw if (not p_obj or len(p_obj) < len(raw) * 0.65) else p_obj
                    c_subj = str(parsed.get("subject") or op_details.get("service") or clean_topic or raw[:80])[:100]
                    c_target_res = str(parsed.get("target_resource") or op_details.get("service") or next((e.raw_text for e in entities if e.entity_type in ("domain", "url", "application")), "")).strip()
                    c_amode = str(parsed.get("action_mode") or ("preparation" if sem.get("preparation_only") else ("explanatory" if not c_allowed else "executable"))).lower()
                    if sem.get("preparation_only"):
                        c_amode = "preparation"

                    # Deterministic validation of planner-proposed outcomes (NEVER accept explanation_delivered alone for executable tasks!)
                    c_outcomes: list[OutcomeRequirement] = []
                    seen_okeys: set[str] = set()
                    raw_p_outs = parsed.get("required_outcomes")
                    if isinstance(raw_p_outs, list):
                        for item in raw_p_outs:
                            if isinstance(item, dict) and item.get("key"):
                                ok_k = str(item["key"]).strip().lower()
                                if ok_k in ("answer_streamed", "explanation_delivered") and c_allowed:
                                    continue
                                if ok_k not in seen_okeys:
                                    seen_okeys.add(ok_k)
                                    c_outcomes.append(OutcomeRequirement(ok_k, str(item.get("name") or ok_k)))

                    if any(d.required and d.type in VISUAL_DELIVERABLE_TYPES for d in c_delivs) and "visual_rendered" not in seen_okeys:
                        c_outcomes.append(OutcomeRequirement("visual_rendered", "Validated visual component rendered cleanly in ARIA Canvas"))
                        seen_okeys.add("visual_rendered")
                    if (any(d.required and d.type == DeliverableType.DOCUMENT for d in c_delivs) or "office_suite" in c_allowed) and "file_verified" not in seen_okeys:
                        c_outcomes.append(OutcomeRequirement("file_verified", "Requested output artifact saved and verified on disk"))
                        seen_okeys.add("file_verified")
                    if (has_att or "file_manager" in c_allowed) and "source_accessed" not in seen_okeys and "file_op" not in seen_okeys:
                        key_fm = "source_accessed" if has_att else "file_op"
                        c_outcomes.append(OutcomeRequirement(key_fm, "File operation or source grounding verified"))
                        seen_okeys.add(key_fm)
                    if "code_runner" in c_allowed and "code_ran" not in seen_okeys:
                        c_outcomes.append(OutcomeRequirement("code_ran", "Code compiled/executed cleanly"))
                        seen_okeys.add("code_ran")
                    if sig["has_comm"]:
                        if (c_target_res or sig["domain_or_url_spans"]) and "site_loaded" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("site_loaded", f"Target site '{c_target_res}' loaded"))
                            seen_okeys.add("site_loaded")
                        if op_details.get("recipient") and "target_disambiguated" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("target_disambiguated", f"Target '{op_details['recipient']}' identified"))
                            seen_okeys.add("target_disambiguated")
                        if (op_details.get("message_payload") or literal_payloads) and "message_prepared" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("message_prepared", "Exact message payload prepared"))
                            seen_okeys.add("message_prepared")
                        if op_details.get("transmit_requested", True) and not ("send_message" in merged_excl) and "message_sent" not in seen_okeys:
                            c_outcomes.append(OutcomeRequirement("message_sent", "Outgoing message sent and observed"))
                            seen_okeys.add("message_sent")
                    if not c_outcomes:
                        if not c_allowed:
                            c_outcomes.append(OutcomeRequirement("answer_streamed", "Relevant formatted response delivered"))
                        elif "browser_control" in c_allowed:
                            c_outcomes.append(OutcomeRequirement("browser_action_verified", "Requested browser outcome verified"))
                        elif "desktop_automation" in c_allowed:
                            c_outcomes.append(OutcomeRequirement("desktop_action_verified", "Requested desktop outcome verified"))
                        else:
                            c_outcomes.append(OutcomeRequirement("operation_verified", "Requested operational outcome verified"))
                    if (
                        "desktop_automation" in c_allowed
                        and "post_launch_action_verified" not in seen_okeys
                        and (
                            re.search(r"\b(?:and|then)\s+(?:write|compose|draft|send|reply|type|fill|submit|search|click|play|create|delete|sign\s+in|log\s*in)\b", aff_l)
                            or any(e.entity_type in ("email", "recipient") for e in entities)
                        )
                    ):
                        c_outcomes.append(OutcomeRequirement("post_launch_action_verified", "Follow-up action inside target app/website verified (not just app launch)"))
                        seen_okeys.add("post_launch_action_verified")

                    primary_c_dv = next((d for d in c_delivs if d.required and d.type in VISUAL_DELIVERABLE_TYPES), None)
                    c_vis = (
                        {
                            "family": primary_c_dv.visualization_family,
                            "exact_component_type": primary_c_dv.exact_component_type,
                            "subject": primary_c_dv.subject or clean_topic,
                            "equation_or_dataset": primary_c_dv.equation_or_dataset,
                            "required_labels_units": dict(primary_c_dv.required_labels_units or {}),
                            "interactivity_required": bool(primary_c_dv.interactivity_required),
                            "source_provenance": primary_c_dv.source_provenance,
                            "necessity": primary_c_dv.necessity,
                        }
                        if primary_c_dv
                        else {}
                    )
                    app_ent = next((e.raw_text for e in entities if e.entity_type == "application"), "")
                    svc_ent = str(op_details.get("service") or c_target_res or "")
                    ctr = TaskContract(
                        raw_command=raw,
                        normalized_command=cmd,
                        intent=c_intent,
                        response_mode=c_mode,
                        objective=c_obj,
                        topic=clean_topic or c_subj,
                        subject=c_subj,
                        application=app_ent,
                        service=svc_ent,
                        target_resource=c_target_res,
                        requested_action=op_details.get("kind") or c_intent,
                        action_mode=c_amode,
                        entities=entities,
                        literal_payloads=literal_payloads,
                        protected_spans=protected_spans,
                        operation_details=op_details,
                        exclusions=merged_excl,
                        deliverables=c_delivs,
                        code_requested=(code_requested or (c_intent == IntentCategory.CODE_GENERATION)) and ("source_code" not in merged_excl),
                        resolved_context_topic=resolved_topic,
                        route_confidence=RouteConfidence.SEMANTIC_REQUIRED,
                        constraints={
                            "requested_mode": mode_hint,
                            "grounded_in_attachments": has_att,
                            "prepare_only": bool(sem.get("preparation_only") or "send_message" in merged_excl),
                            "do_not_send": "send_message" in merged_excl,
                            "do_not_overwrite": "do_not_overwrite" in merged_excl,
                        },
                        allowed_tools=c_allowed,
                        forbidden_tools=c_forbidden,
                        required_outcomes=c_outcomes,
                        visualization=c_vis,
                        formatting=extract_formatting_preference(raw),
                        authorization_required=bool(c_allowed),
                    )
                    ctr.validate()
                    return ctr
        except Exception as exc:
            try:
                from memory.logger import logger
                logger.debug(f"Semantic contract planning fallback: {exc}", "INTENT")
            except Exception:
                pass

    return _build_deterministic_operational_fallback()
