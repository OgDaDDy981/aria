"""
ARIA — Task Contract, Named Entity & Outcome Verification Schema (v6.0)
Defines the authoritative representation of a user request across intent
recognition, named entity preservation, constrained tool routing, execution
activity tracking, and objective-based verification.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any


class IntentCategory:
    GENERAL_CONVERSATION = "general_conversation"
    KNOWLEDGE_EXPLANATION = "knowledge_explanation"
    MATHEMATICAL_COMPUTATION = "mathematical_computation"
    INFORMATION_RETRIEVAL = "information_retrieval"
    WEB_RESEARCH = "web_research"
    DESKTOP_OPERATION = "desktop_operation"
    BROWSER_OPERATION = "browser_operation"
    COMMUNICATION = "communication"
    MEDIA_PLAYBACK = "media_playback"
    FILE_MANAGEMENT = "file_management"
    DOCUMENT_CREATION = "document_creation"
    DOCUMENT_MODIFICATION = "document_modification"
    CODE_GENERATION = "code_generation"
    CODE_EXECUTION = "code_execution"
    DEBUGGING = "debugging"
    DATA_ANALYSIS = "data_analysis"
    VISUALIZATION = "visualization"
    INTERACTIVE_EXPLANATION = "interactive_explanation"
    COMBINED_WORKFLOW = "combined_workflow"


class RouteConfidence:
    HIGH_DETERMINISTIC = "high_deterministic"
    SEMANTIC_REQUIRED = "semantic_required"
    CLARIFICATION_OR_UNSUPPORTED = "clarification_or_unsupported"


class ResponseMode:
    SHORT_ANSWER = "short_conversational_answer"
    DETAILED_EXPLANATION = "detailed_explanation"
    TUTORIAL = "step_by_step_tutorial"
    COMPARISON = "comparison"
    MATH_SOLUTION = "mathematical_solution"
    PROGRAMMING = "programming_response"
    RESEARCH_REPORT = "research_report"
    ACTION_RESULT = "action_completion"
    ARTIFACT_RESULT = "artifact_completion"
    ERROR_RECOVERY = "error_and_recovery"
    CHART_EXPLANATION = "chart_based_explanation"
    DIAGRAM_EXPLANATION = "diagram_based_explanation"
    INTERACTIVE_EXPLANATION = "interactive_explanation"
    MIXED_RICH = "mixed_rich_response"
    CLARIFICATION = "clarification"


class OutcomeStatus:
    PENDING = "pending"
    VERIFIED = "verified"
    PARTIAL = "partial"
    FAILED = "failed"
    UNVERIFIED = "unverified"
    NOT_APPLICABLE = "not_applicable"


class SourceRole:
    INPUT_SOURCE = "input_source"
    READ_ONLY = "read_only"
    CREATED_ARTIFACT = "created_artifact"
    MODIFIED_ARTIFACT = "modified_artifact"
    EXECUTED_SOURCE = "executed_source"
    TEMP_FILE = "temp_file"


class FailureCategory:
    INTENT = "intent"
    CONTEXT = "context"
    ATTACHMENT = "attachment"
    FILE_ACCESS = "file_access"
    SOURCE = "source"
    EXTRACTION = "extraction"
    SCOPE_RESOLUTION = "scope_unresolved"
    MODEL_INFERENCE = "model_inference"
    INFERENCE_TIMEOUT = "inference_timeout"
    CONTEXT_OVERFLOW = "context_overflow"
    GENERATION = "generation"
    GENERATION_TRUNCATED = "generation_truncated"
    PERSISTENCE = "persistence"
    STREAMING = "streaming"
    SCHEMA = "schema"
    MATH = "math"
    RENDER = "render"
    VERIFY = "verify"


class DeliverableType:
    MARKDOWN = "markdown"
    MATHEMATICS = "mathematics"
    MATHEMATICAL_GRAPH = "mathematical_graph"
    DATA_CHART = "data_chart"
    DIAGRAM = "diagram"
    FLOWCHART = "flowchart"
    INTERACTIVE_WIDGET = "interactive_widget"
    COMPARISON = "comparison"
    METRIC_SUMMARY = "metric_summary"
    QUIZ = "quiz"
    FLASHCARDS = "flashcards"
    IMAGE_GALLERY = "image_gallery"
    SOURCE_CODE = "source_code"
    DOCUMENT = "document"
    MEDIA_PLAYBACK = "media_playback"
    ACTION = "action"


VISUAL_DELIVERABLE_TYPES = {
    DeliverableType.MATHEMATICAL_GRAPH,
    DeliverableType.DATA_CHART,
    DeliverableType.DIAGRAM,
    DeliverableType.FLOWCHART,
    DeliverableType.INTERACTIVE_WIDGET,
    DeliverableType.COMPARISON,
    DeliverableType.METRIC_SUMMARY,
    DeliverableType.QUIZ,
    DeliverableType.FLASHCARDS,
    DeliverableType.IMAGE_GALLERY,
}


class VisualizationFamily:
    CATEGORICAL_COMPARISON = "categorical_comparison"
    TIME_SERIES = "time_series"
    CONTINUOUS_FUNCTION = "continuous_function"
    DISCRETE_SEQUENCE = "discrete_sequence"
    PROBABILITY_DISTRIBUTION = "probability_distribution"
    FREQUENCY_DISTRIBUTION = "frequency_distribution"
    PROPORTIONAL_BREAKDOWN = "proportional_breakdown"
    CORRELATION_SCATTER = "correlation_scatter"
    PROCESS_FLOWCHART = "process_flowchart"
    STRUCTURAL_DIAGRAM = "structural_diagram"
    HIERARCHICAL_DIAGRAM = "hierarchical_diagram"
    INTERACTIVE_EXPLORER = "interactive_explorer"
    EDUCATIONAL_SIMULATION = "educational_simulation"


VISUALIZATION_FAMILY_DELIVERABLE_MAP: dict[str, str] = {
    VisualizationFamily.CATEGORICAL_COMPARISON: DeliverableType.DATA_CHART,
    VisualizationFamily.TIME_SERIES: DeliverableType.DATA_CHART,
    VisualizationFamily.CONTINUOUS_FUNCTION: DeliverableType.MATHEMATICAL_GRAPH,
    VisualizationFamily.DISCRETE_SEQUENCE: DeliverableType.MATHEMATICAL_GRAPH,
    VisualizationFamily.PROBABILITY_DISTRIBUTION: DeliverableType.MATHEMATICAL_GRAPH,
    VisualizationFamily.FREQUENCY_DISTRIBUTION: DeliverableType.DATA_CHART,
    VisualizationFamily.PROPORTIONAL_BREAKDOWN: DeliverableType.DATA_CHART,
    VisualizationFamily.CORRELATION_SCATTER: DeliverableType.DATA_CHART,
    VisualizationFamily.PROCESS_FLOWCHART: DeliverableType.FLOWCHART,
    VisualizationFamily.STRUCTURAL_DIAGRAM: DeliverableType.DIAGRAM,
    VisualizationFamily.HIERARCHICAL_DIAGRAM: DeliverableType.DIAGRAM,
    VisualizationFamily.INTERACTIVE_EXPLORER: DeliverableType.INTERACTIVE_WIDGET,
    VisualizationFamily.EDUCATIONAL_SIMULATION: DeliverableType.INTERACTIVE_WIDGET,
}


@dataclass
class DeliverableSpec:
    """Explicit expected output artifact or modality required to satisfy the request."""

    type: str
    required: bool = True
    fulfilled: bool = False
    detail: str = ""
    visualization_family: str = ""
    exact_component_type: str = ""
    subject: str = ""
    equation_or_dataset: Any = ""
    required_labels_units: dict[str, Any] = field(default_factory=dict)
    interactivity_required: bool = False
    source_provenance: str = ""
    necessity: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type,
            "required": self.required,
            "fulfilled": self.fulfilled,
            "detail": self.detail,
        }
        if self.type in VISUAL_DELIVERABLE_TYPES or self.visualization_family or self.exact_component_type:
            out.update({
                "visualization_family": self.visualization_family,
                "exact_component_type": self.exact_component_type,
                "subject": self.subject,
                "equation_or_dataset": self.equation_or_dataset,
                "required_labels_units": dict(self.required_labels_units or {}),
                "interactivity_required": self.interactivity_required,
                "source_provenance": self.source_provenance,
                "necessity": self.necessity,
            })
        return out


@dataclass
class NamedEntity:
    """Entity extracted from user instruction whose exact string must be preserved."""

    raw_text: str
    entity_type: str  # youtube_channel | application | service | media_title | topic | file_path | url | language | concept
    context_clue: str = ""
    resolved_id: str | None = None
    preserve_exact: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "entity_type": self.entity_type,
            "context_clue": self.context_clue,
            "resolved_id": self.resolved_id,
            "preserve_exact": self.preserve_exact,
        }


@dataclass
class OutcomeRequirement:
    """Single objective criterion evaluated independently after execution."""

    key: str
    name: str
    required: bool = True
    status: str = OutcomeStatus.PENDING
    detail: str = ""
    evidence: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "required": self.required,
            "status": self.status,
            "detail": self.detail,
            "evidence": self.evidence,
        }


@dataclass
class PlanStepContract:
    """Explicit concrete step in a task plan with dependency & verification criteria."""

    step: int
    title: str
    tool: str = ""
    purpose: str = ""
    expected_result: str = ""
    preconditions: list[str] = field(default_factory=list)
    required_params: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "title": self.title,
            "tool": self.tool,
            "purpose": self.purpose,
            "expected_result": self.expected_result,
            "preconditions": list(self.preconditions),
            "required_params": list(self.required_params),
        }


@dataclass
class TaskContract:
    """Authoritative contract locking user objective, entities, payloads, tools, and required outcomes."""

    raw_command: str
    normalized_command: str
    intent: str
    objective: str
    topic: str = ""
    response_mode: str = ResponseMode.SHORT_ANSWER
    application: str = ""
    service: str = ""
    target_resource: str = ""
    entities: list[NamedEntity] = field(default_factory=list)
    literal_payloads: list[dict[str, Any]] = field(default_factory=list)
    protected_spans: list[dict[str, Any]] = field(default_factory=list)
    deliverables: list[DeliverableSpec] = field(default_factory=list)
    code_requested: bool = False
    resolved_context_topic: str = ""
    constraints: dict[str, Any] = field(default_factory=dict)
    allowed_tools: list[str] = field(default_factory=list)
    allow_unscoped_tools: bool = False
    forbidden_tools: list[str] = field(default_factory=list)
    tool_budget: int = 8
    required_outcomes: list[OutcomeRequirement] = field(default_factory=list)
    plan_steps: list[PlanStepContract] = field(default_factory=list)
    canvas_hint: dict[str, Any] = field(default_factory=dict)
    visualization: dict[str, Any] = field(default_factory=dict)
    fast_path: dict[str, Any] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    formatting: str = ""
    authorization_required: bool = False
    authorization_scope: dict[str, Any] = field(default_factory=dict)
    dependencies: list[str] = field(default_factory=list)
    completion_evidence: list[dict[str, Any]] = field(default_factory=list)
    context_references: list[dict[str, Any]] = field(default_factory=list)
    failure_recovery_conditions: dict[str, Any] = field(default_factory=dict)
    operation_details: dict[str, Any] = field(default_factory=dict)
    route_confidence: str = RouteConfidence.HIGH_DETERMINISTIC
    subject: str = ""
    requested_action: str = ""
    action_mode: str = "explanatory"  # conversational | explanatory | analytical | creative | executable | preparation | retrieval | inspect
    relevant_sources: list[dict[str, Any]] = field(default_factory=list)
    referenced_messages: list[int] = field(default_factory=list)
    referenced_artifacts: list[dict[str, Any]] = field(default_factory=list)
    scope: dict[str, Any] = field(default_factory=dict)
    exclusions: list[str] = field(default_factory=list)
    ambiguities: list[str] = field(default_factory=list)
    verification_requirements: list[str] = field(default_factory=list)
    contract_id: str = field(default_factory=lambda: f"ctr-{uuid.uuid4().hex[:8]}")

    def __post_init__(self) -> None:
        self.tool_budget = min(max(1, int(getattr(self, "tool_budget", 8) or 8)), 8)
        if self.allowed_tools and len(self.allowed_tools) > self.tool_budget:
            self.allowed_tools = list(self.allowed_tools[: self.tool_budget])

    def validate(self) -> tuple[bool, list[str]]:
        """
        Validate internal consistency of the authoritative TaskContract before execution,
        normalizing safe invariants (disjoint tool sets, exclusions, outcome coverage, authorization flags)
        and reporting irreconcilable contradictions.
        """
        issues: list[str] = []
        if not (self.raw_command or "").strip():
            issues.append("TaskContract has empty raw_command.")
        if not (self.objective or "").strip():
            self.objective = (self.normalized_command or self.raw_command or "Complete user request").strip()
        if self.subject and not self.topic:
            self.topic = self.subject
        elif self.topic and not self.subject:
            self.subject = self.topic
        if not self.target_resource:
            self.target_resource = self.service or self.application or ""
        if self.relevant_sources and not self.sources:
            self.sources = list(self.relevant_sources)
        elif self.sources and not self.relevant_sources:
            self.relevant_sources = list(self.sources)

        allowed_set = {str(t).strip() for t in (self.allowed_tools or []) if str(t).strip()}
        forbidden_set = {str(t).strip() for t in (self.forbidden_tools or []) if str(t).strip()}

        # Enforce explicit exclusions & negations deterministically
        excl_set = {str(e).strip().lower() for e in (self.exclusions or []) if str(e).strip()}
        doc_excl_map = {
            "create_pdf": "pdf",
            "create_docx": "docx",
            "create_pptx": "pptx",
            "create_xlsx": "xlsx",
        }
        excluded_formats = {fmt for key, fmt in doc_excl_map.items() if key in excl_set}
        all_doc_banned = bool(excl_set & {"create_document", "office_artifact"}) or len(excluded_formats) == len(doc_excl_map)
        if excluded_formats:
            self.constraints["excluded_formats"] = sorted(excluded_formats)
        ban_office_tools = all_doc_banned
        if excluded_formats and not all_doc_banned:
            fp_spec = self.fast_path.get("spec") if self.fast_path.get("kind") == "direct_document" else None
            aff_doc_type = str(getattr(fp_spec, "doc_type", "") or "").lower()
            has_alt_doc_deliverable = (
                bool(aff_doc_type and aff_doc_type not in excluded_formats)
                or (
                    self.intent in (IntentCategory.DOCUMENT_CREATION, IntentCategory.DOCUMENT_MODIFICATION, IntentCategory.COMBINED_WORKFLOW)
                    and any(d.type == DeliverableType.DOCUMENT and d.required for d in (self.deliverables or []))
                    and not (aff_doc_type and aff_doc_type in excluded_formats)
                )
            )
            if not has_alt_doc_deliverable:
                ban_office_tools = True
            elif aff_doc_type and aff_doc_type in excluded_formats:
                self.fast_path = {}
        if ban_office_tools:
            for dt in ("office_suite", "content_generator"):
                if dt in allowed_set:
                    allowed_set.discard(dt)
                    self.allowed_tools = [t for t in self.allowed_tools if t != dt]
                if dt not in forbidden_set:
                    forbidden_set.add(dt)
                    self.forbidden_tools.append(dt)
            self.deliverables = [
                d for d in (self.deliverables or [])
                if not (d.type == DeliverableType.DOCUMENT and d.required)
            ]
            if self.fast_path.get("kind") == "direct_document":
                self.fast_path = {}
        if excl_set & {"execute_code", "run_code", "code_execution"}:
            if "code_runner" in allowed_set:
                allowed_set.discard("code_runner")
                self.allowed_tools = [t for t in self.allowed_tools if t != "code_runner"]
            if "code_runner" not in forbidden_set:
                forbidden_set.add("code_runner")
                self.forbidden_tools.append("code_runner")
        if excl_set & {"open_browser", "browse_web"}:
            if "browser_control" in allowed_set:
                allowed_set.discard("browser_control")
                self.allowed_tools = [t for t in self.allowed_tools if t != "browser_control"]
            if "browser_control" not in forbidden_set:
                forbidden_set.add("browser_control")
                self.forbidden_tools.append("browser_control")
        if excl_set & {"open_app", "desktop_operation"}:
            if "desktop_automation" in allowed_set:
                allowed_set.discard("desktop_automation")
                self.allowed_tools = [t for t in self.allowed_tools if t != "desktop_automation"]
            if "desktop_automation" not in forbidden_set:
                forbidden_set.add("desktop_automation")
                self.forbidden_tools.append("desktop_automation")
        if excl_set & {"source_code", "code", "python_code"}:
            self.code_requested = False

        if excl_set & {"send_message", "do_not_send", "submit_form", "do_not_submit"}:
            self.constraints["prepare_only"] = True
            self.constraints["do_not_send"] = True
            if isinstance(self.operation_details, dict):
                self.operation_details["transmit_requested"] = False
            self.required_outcomes = [
                o for o in (self.required_outcomes or [])
                if o.key not in ("message_sent", "form_submitted")
            ]

        if excl_set & {"do_not_overwrite", "no_overwrite"}:
            self.constraints["do_not_overwrite"] = True
            if isinstance(self.operation_details, dict):
                self.operation_details["overwrite_allowed"] = False

        overlap = sorted(allowed_set & forbidden_set)
        if overlap:
            issues.append(f"Tools listed as both allowed and forbidden: {overlap}")
            # Strictly honor forbidden_tools over permissive overlaps
            self.allowed_tools = [t for t in self.allowed_tools if t not in forbidden_set]
            allowed_set -= forbidden_set

        self.tool_budget = min(max(1, int(getattr(self, "tool_budget", 8) or 8)), 8)
        if self.allowed_tools and len(self.allowed_tools) > self.tool_budget:
            self.allowed_tools = list(self.allowed_tools[: self.tool_budget])
            allowed_set = set(self.allowed_tools)

        # Ensure pure conversational/code-gen intents never retain consequential tools unless explicit
        if self.intent in (IntentCategory.GENERAL_CONVERSATION, IntentCategory.KNOWLEDGE_EXPLANATION, IntentCategory.CODE_GENERATION):
            for cons_tool in ("desktop_automation", "browser_control", "office_suite", "code_runner"):
                if cons_tool in allowed_set:
                    issues.append(f"Consequential tool '{cons_tool}' is incompatible with intent '{self.intent}'.")
                    self.allowed_tools = [t for t in self.allowed_tools if t != cons_tool]
                    if cons_tool not in forbidden_set:
                        self.forbidden_tools.append(cons_tool)
            if not allowed_set:
                self.authorization_required = False

        # Authorization flag consistency for consequential local/web/code tools
        consequential_tools = {"desktop_automation", "browser_control", "file_manager", "office_suite", "code_runner"}
        read_only_only = bool((self.constraints or {}).get("grounded_in_attachments")) and self.intent in (
            IntentCategory.INFORMATION_RETRIEVAL,
            IntentCategory.MATHEMATICAL_COMPUTATION,
        )
        executable_intents = {
            IntentCategory.DESKTOP_OPERATION,
            IntentCategory.BROWSER_OPERATION,
            IntentCategory.COMMUNICATION,
            IntentCategory.MEDIA_PLAYBACK,
            IntentCategory.FILE_MANAGEMENT,
            IntentCategory.DOCUMENT_CREATION,
            IntentCategory.DOCUMENT_MODIFICATION,
            IntentCategory.CODE_EXECUTION,
            IntentCategory.DEBUGGING,
            IntentCategory.COMBINED_WORKFLOW,
        }
        if not read_only_only and (set(self.allowed_tools) & consequential_tools):
            if self.intent in executable_intents or self.action_mode in ("executable", "preparation"):
                self.authorization_required = True

        # Ensure executable tasks NEVER rely solely on explanation/prose delivery
        is_executable_task = (
            self.action_mode in ("executable", "preparation")
            or self.intent in executable_intents
            or bool(set(self.allowed_tools) & consequential_tools and not read_only_only)
        )
        if is_executable_task:
            non_prose_outcomes = [
                o for o in (self.required_outcomes or [])
                if o.key not in ("answer_streamed", "explanation_delivered", "clarification_or_direct")
            ]
            if len(non_prose_outcomes) != len(self.required_outcomes or []):
                self.required_outcomes = non_prose_outcomes
            if not self.required_outcomes:
                if self.constraints.get("do_not_send"):
                    self.required_outcomes.append(
                        OutcomeRequirement("message_prepared", "Target field/message prepared without transmission")
                    )
                elif self.intent == IntentCategory.COMMUNICATION or (
                    isinstance(self.operation_details, dict) and self.operation_details.get("kind") == "communication"
                ):
                    self.required_outcomes.append(
                        OutcomeRequirement("message_sent", "Target recipient confirmed and outgoing message verified")
                    )
                elif self.intent == IntentCategory.BROWSER_OPERATION:
                    self.required_outcomes.append(
                        OutcomeRequirement("browser_action_verified", "Requested browser state/outcome verified from DOM")
                    )
                elif self.intent == IntentCategory.DESKTOP_OPERATION:
                    self.required_outcomes.append(
                        OutcomeRequirement("desktop_action_verified", "Requested desktop application state/outcome verified")
                    )
                elif self.intent == IntentCategory.FILE_MANAGEMENT:
                    self.required_outcomes.append(
                        OutcomeRequirement("file_op", "File operation completed safely and verified on disk")
                    )
                else:
                    self.required_outcomes.append(
                        OutcomeRequirement("operation_verified", "Requested operation verified by environment evidence")
                    )

        # Ensure required visual deliverables have matching visual_rendered outcome
        existing_keys = {o.key for o in (self.required_outcomes or [])}
        if self.required_visual_deliverables() and "visual_rendered" not in existing_keys:
            self.required_outcomes.append(
                OutcomeRequirement("visual_rendered", "Validated visual component rendered in ARIA Canvas")
            )
            existing_keys.add("visual_rendered")

        # Ensure code_requested enforces source_code_included outcome
        if self.code_requested and "source_code_included" not in existing_keys and self.intent not in (
            IntentCategory.CODE_EXECUTION,
            IntentCategory.DEBUGGING,
        ):
            self.required_outcomes.append(
                OutcomeRequirement("source_code_included", "Explicitly requested source code included cleanly")
            )
            existing_keys.add("source_code_included")

        # Ensure attachment-grounded requests retain source_accessed outcome
        if (self.constraints or {}).get("grounded_in_attachments") and "source_accessed" not in existing_keys:
            self.required_outcomes.append(
                OutcomeRequirement("source_accessed", "Attached document(s) extracted and grounded")
            )
            existing_keys.add("source_accessed")

        # Enforce explicit behavioral exclusions as verifiable outcomes
        if (excl_set & {"send_message", "do_not_send", "submit_form", "do_not_submit", "do_not_overwrite", "no_overwrite"}) and "no_prohibited_action" not in existing_keys:
            self.required_outcomes.append(
                OutcomeRequirement("no_prohibited_action", "Explicitly prohibited action was not executed")
            )
            existing_keys.add("no_prohibited_action")

        if not self.authorization_scope and self.authorization_required:
            self.authorization_scope = {
                "target_resource": self.target_resource or self.service or self.application,
                "prepare_only": bool(self.constraints.get("prepare_only", False)),
                "do_not_send": bool(self.constraints.get("do_not_send", False)),
                "do_not_overwrite": bool(self.constraints.get("do_not_overwrite", False)),
                "permitted_tools": list(self.allowed_tools),
                "exclusions": list(self.exclusions),
            }

        if not self.verification_requirements and self.required_outcomes:
            self.verification_requirements = [o.name for o in self.required_outcomes if o.required]

        return (len(issues) == 0), issues

    def required_visual_deliverables(self) -> list[DeliverableSpec]:
        return [d for d in self.deliverables if d.required and d.type in VISUAL_DELIVERABLE_TYPES]

    def primary_visual_deliverable(self) -> DeliverableSpec | None:
        vis = self.required_visual_deliverables()
        if vis:
            return vis[0]
        return next((d for d in self.deliverables if d.type in VISUAL_DELIVERABLE_TYPES), None)

    def entity_texts(self, entity_type: str | None = None) -> list[str]:
        return [
            e.raw_text
            for e in self.entities
            if entity_type is None or e.entity_type == entity_type
        ]

    def is_tool_allowed(self, tool_name: str) -> tuple[bool, str]:
        if tool_name in self.forbidden_tools:
            return (
                False,
                f"Tool '{tool_name}' is not permitted for {self.intent} tasks ('{self.objective}').",
            )
        if getattr(self, "allow_unscoped_tools", False):
            return True, "OK"
        if not self.allowed_tools or tool_name not in self.allowed_tools:
            return (
                False,
                f"Tool '{tool_name}' is outside allowed tools {self.allowed_tools} for objective '{self.objective}'.",
            )
        return True, "OK"

    def summary_prompt_block(self) -> str:
        """Compact contract block anchoring LLM planning without wasting context tokens or losing exact payloads."""
        lines = [
            f"TASK CONTRACT [{self.intent} | mode={self.action_mode} | confidence={self.route_confidence}]: {self.objective}",
        ]
        if self.topic or self.subject:
            lines.append(f"Resolved Subject: {self.subject or self.topic}")
        if self.requested_action:
            lines.append(f"Requested Action: {self.requested_action}")
        if self.target_resource:
            lines.append(f"Target Resource: {self.target_resource}")
        if self.application:
            lines.append(f"Requested Application: {self.application}")
        if self.service:
            lines.append(f"Target Service: {self.service}")
        if self.operation_details:
            op_parts = [f"{k}={v!r}" for k, v in self.operation_details.items() if v not in (None, "", [], {})]
            if op_parts:
                lines.append(f"Operation Details (EXACT): {', '.join(op_parts)}")
        if self.literal_payloads:
            pay_parts = [
                f"{p.get('role', 'payload')}={p.get('value')!r}"
                for p in self.literal_payloads
                if p.get("value") is not None
            ]
            if pay_parts:
                lines.append(f"Literal User Payloads (VERBATIM — NEVER ALTER): {'; '.join(pay_parts)}")
        if self.exclusions:
            lines.append(f"Explicit Exclusions (MUST NOT DO): {', '.join(self.exclusions)}")
        if self.constraints.get("prepare_only") or self.constraints.get("do_not_send"):
            lines.append("CRITICAL PROHIBITION: Prepare/type only — DO NOT send, submit, or transmit.")
        if self.scope:
            lines.append(f"Explicit Scope: {self.scope}")
        if self.formatting:
            lines.append(f"Formatting: {self.formatting}")
        if self.entities:
            ent_str = ", ".join(
                f"{e.raw_text!r} ({e.entity_type}{', EXACT-PRESERVE' if e.preserve_exact else ''})"
                for e in self.entities[:8]
            )
            lines.append(f"Preserved Entities (NEVER expand or rename): {ent_str}")
        if self.deliverables:
            del_str = ", ".join(f"{d.type}{'(required)' if d.required else '(opt)'}" for d in self.deliverables)
            lines.append(f"Deliverables: {del_str} | code_requested={self.code_requested}")
        if self.required_outcomes:
            out_str = "; ".join(o.name for o in self.required_outcomes if o.required)
            lines.append(f"Mandatory Outcomes: {out_str}")
        if self.forbidden_tools:
            lines.append(f"Prohibited Tools: {', '.join(self.forbidden_tools)}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "raw_command": self.raw_command,
            "normalized_command": self.normalized_command,
            "intent": self.intent,
            "route_confidence": self.route_confidence,
            "topic": self.topic,
            "resolved_context_topic": self.resolved_context_topic,
            "deliverables": [d.to_dict() for d in self.deliverables],
            "code_requested": self.code_requested,
            "response_mode": self.response_mode,
            "objective": self.objective,
            "application": self.application,
            "service": self.service,
            "target_resource": self.target_resource,
            "entities": [e.to_dict() for e in self.entities],
            "literal_payloads": [dict(p) for p in self.literal_payloads],
            "protected_spans": [dict(s) for s in self.protected_spans],
            "constraints": dict(self.constraints),
            "allowed_tools": list(self.allowed_tools),
            "forbidden_tools": list(self.forbidden_tools),
            "tool_budget": int(self.tool_budget),
            "required_outcomes": [o.to_dict() for o in self.required_outcomes],
            "plan_steps": [p.to_dict() for p in self.plan_steps],
            "canvas_hint": dict(self.canvas_hint or {}),
            "visualization": dict(self.visualization or {}),
            "sources": list(self.sources or []),
            "relevant_sources": list(self.relevant_sources or self.sources or []),
            "coverage": dict(self.coverage or {}),
            "formatting": self.formatting,
            "authorization_required": bool(self.authorization_required),
            "authorization_scope": dict(self.authorization_scope or {}),
            "dependencies": list(self.dependencies or []),
            "completion_evidence": [dict(e) for e in (self.completion_evidence or [])],
            "context_references": [dict(r) for r in (self.context_references or [])],
            "failure_recovery_conditions": dict(self.failure_recovery_conditions or {}),
            "operation_details": dict(self.operation_details or {}),
            "subject": self.subject or self.topic,
            "requested_action": self.requested_action,
            "action_mode": self.action_mode,
            "referenced_messages": list(self.referenced_messages or []),
            "referenced_artifacts": list(self.referenced_artifacts or []),
            "scope": dict(self.scope or {}),
            "exclusions": list(self.exclusions or []),
            "ambiguities": list(self.ambiguities or []),
            "verification_requirements": list(self.verification_requirements or []),
        }
