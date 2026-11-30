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
    SOURCE = "source"
    EXTRACTION = "extraction"
    GENERATION = "generation"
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
    """Authoritative contract locking user objective, entities, tools, and required outcomes."""

    raw_command: str
    normalized_command: str
    intent: str
    objective: str
    topic: str = ""
    response_mode: str = ResponseMode.SHORT_ANSWER
    application: str = ""
    service: str = ""
    entities: list[NamedEntity] = field(default_factory=list)
    deliverables: list[DeliverableSpec] = field(default_factory=list)
    code_requested: bool = False
    resolved_context_topic: str = ""
    constraints: dict[str, Any] = field(default_factory=dict)
    allowed_tools: list[str] = field(default_factory=list)
    allow_unscoped_tools: bool = False
    forbidden_tools: list[str] = field(default_factory=list)
    required_outcomes: list[OutcomeRequirement] = field(default_factory=list)
    plan_steps: list[PlanStepContract] = field(default_factory=list)
    canvas_hint: dict[str, Any] = field(default_factory=dict)
    visualization: dict[str, Any] = field(default_factory=dict)
    fast_path: dict[str, Any] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    formatting: str = ""
    authorization_required: bool = False
    contract_id: str = field(default_factory=lambda: f"ctr-{uuid.uuid4().hex[:8]}")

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
        """Compact contract block anchoring LLM planning without wasting context tokens."""
        lines = [
            f"TASK CONTRACT [{self.intent}]: {self.objective}",
        ]
        if self.topic:
            lines.append(f"Resolved Topic: {self.topic}")
        if self.application:
            lines.append(f"Requested Application: {self.application}")
        if self.service:
            lines.append(f"Target Service: {self.service}")
        if self.entities:
            ent_str = ", ".join(
                f"{e.raw_text!r} ({e.entity_type}{', EXACT-PRESERVE' if e.preserve_exact else ''})"
                for e in self.entities[:6]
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
            "intent": self.intent,
            "topic": self.topic,
            "resolved_context_topic": self.resolved_context_topic,
            "deliverables": [d.to_dict() for d in self.deliverables],
            "code_requested": self.code_requested,
            "response_mode": self.response_mode,
            "objective": self.objective,
            "application": self.application,
            "service": self.service,
            "entities": [e.to_dict() for e in self.entities],
            "constraints": dict(self.constraints),
            "allowed_tools": list(self.allowed_tools),
            "forbidden_tools": list(self.forbidden_tools),
            "required_outcomes": [o.to_dict() for o in self.required_outcomes],
            "plan_steps": [p.to_dict() for p in self.plan_steps],
            "canvas_hint": dict(self.canvas_hint or {}),
            "visualization": dict(self.visualization or {}),
            "sources": list(self.sources or []),
            "coverage": dict(self.coverage or {}),
            "formatting": self.formatting,
            "authorization_required": bool(self.authorization_required),
        }
