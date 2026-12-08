from __future__ import annotations
import math
from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

class TaskFamily(str, Enum):
    BRIDGE_TRANSACTION_ASSOCIATION = "bridge_transaction_association"
    BRIDGE_COMPLETION_VERIFICATION = "bridge_completion_verification"
    ACCOUNT_PROFILE_SIMILARITY = "account_profile_similarity"
    DIRECTIONAL_BRIDGE_FLOW_SHIFT = "directional_bridge_flow_shift"
    LARGE_TRANSFER_QUALIFICATION = "large_transfer_qualification"
    # These task families remain available for interactive queries. The five
    # families above define the confirmatory study construct.
    BEHAVIORAL_COUNTERPART = "behavioral_counterpart"
    WALLET_PROFILE_COMPARISON = "wallet_profile_comparison"
    WHALE_TRANSFER_QUALIFICATION = "whale_transfer_qualification"
    ENTITY_MAPPING = "entity_mapping"
    WHALE_MOVEMENT = "whale_movement"
    LIQUIDITY_MIGRATION = "liquidity_migration"
    BRIDGE_ACTIVITY = "bridge_activity"
    WALLET_COMPARISON = "wallet_comparison"
    BRIDGE_ARBITRATION = "bridge_arbitration"
    UNCERTAINTY_QUALIFICATION = "uncertainty_qualification"
    AGENT_DISAGREEMENT = "agent_disagreement"
    CROSS_CHAIN_ANALYSIS = "cross_chain_analysis"

class OutputKind(str, Enum):
    PAIR_LABEL = "pair_label"
    ENTITY_MAP = "entity_map"
    NARRATIVE = "narrative"
    ABSTENTION = "abstention"
    DISAGREEMENT = "disagreement"
    STRUCTURED_SUMMARY = "structured_summary"

class EvidenceKind(str, Enum):
    TRANSACTION = "transaction"
    TRANSFER = "transfer"
    BRIDGE_EVENT = "bridge_event"
    ADDRESS_PROFILE = "address_profile"
    AGGREGATE_WINDOW = "aggregate_window"
    PROTOCOL_RECORD = "protocol_record"

class TargetPair(BaseModel):
    left: str
    right: str
    relation: Literal["tx_pair", "address_pair"] = "tx_pair"

    @field_validator("left", "right")
    @classmethod
    def _nonempty(cls, value: str) -> str:
        value = normalize_identifier(value)
        if not value:
            raise ValueError("target pair identifiers must be nonempty")
        return value

class TaskSpec(BaseModel):
    """Runtime-safe task description.

    This model intentionally contains only query-time constraints. Gold labels and
    adjudicated answers belong in `GoldCase` and must not be passed into inference.
    """

    model_config = ConfigDict(extra="forbid")

    task_family: TaskFamily = TaskFamily.CROSS_CHAIN_ANALYSIS
    intent: str = "cross_chain_analysis"
    target_transactions: list[str] = Field(default_factory=list)
    target_tx_pairs: list[TargetPair] = Field(default_factory=list)
    target_addresses: list[str] = Field(default_factory=list)
    target_address_pairs: list[TargetPair] = Field(default_factory=list)
    assets: list[str] = Field(default_factory=list)
    direction: Literal["eth_to_sol", "sol_to_eth", "bidirectional", "unknown"] = "unknown"
    time_range: dict[str, str | None] = Field(default_factory=dict)
    expected_output_kind: OutputKind = OutputKind.STRUCTURED_SUMMARY
    immutable_identifiers: list[str] = Field(default_factory=list)
    parser_notes: list[str] = Field(default_factory=list)
    # Optional agent roles permitted by an explicit caller. The Supervisor,
    # Verifier, and Composer remain mandatory safety roles; publication routes
    # use this field only as a capability constraint, never as a gold label.
    required_agents: list[str] = Field(default_factory=list)
    admissible_evidence_types: list[EvidenceKind] = Field(default_factory=list)
    thresholds: dict[str, float] = Field(default_factory=dict)
    source_capability_requirements: list[str] = Field(default_factory=list)
    route_reason_codes: list[str] = Field(default_factory=list)
    # When true, runtime retrieval is bounded by the distributed evidence packet.
    # This prevents the evaluator from recovering deliberately withheld evidence
    # from the complete canonical store.
    strict_evidence_scope: bool = False

    @field_validator("target_transactions", "target_addresses", "immutable_identifiers")
    @classmethod
    def _normalize_ids(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in values or []:
            text = normalize_identifier(item)
            if text and text not in seen:
                seen.add(text)
                out.append(text)
        return out

    @field_validator("assets")
    @classmethod
    def _normalize_assets(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in values or []:
            text = str(item or "").strip().upper()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
        return out

    @field_validator("required_agents")
    @classmethod
    def _validate_required_agents(cls, values: list[str]) -> list[str]:
        allowed = {
            "supervisor",
            "eth_analyst",
            "sol_analyst",
            "resolver",
            "verifier",
            "composer",
        }
        normalized: list[str] = []
        for value in values or []:
            name = str(value or "").strip().lower()
            if name not in allowed:
                raise ValueError(f"unknown agent in task route: {name}")
            if name not in normalized:
                normalized.append(name)
        return normalized

    @field_validator("thresholds")
    @classmethod
    def _validate_task_thresholds(cls, values: dict[str, float]) -> dict[str, float]:
        out: dict[str, float] = {}
        for key, value in (values or {}).items():
            numeric = float(value)
            if not math.isfinite(numeric):
                raise ValueError(f"task threshold {key!r} must be finite")
            out[str(key)] = numeric
        return out

class ExpectedAnswer(BaseModel):
    required_assertions: list[str] = Field(default_factory=list)
    prohibited_assertions: list[str] = Field(default_factory=list)
    structured_labels: dict[str, Any] = Field(default_factory=dict)
    should_abstain: bool = False
    acceptable_evidence_refs: list[str] = Field(default_factory=list)
    answerability: Literal["answerable", "abstain"] | None = None
    decision_label: str | bool | float | None = None
    required_concepts: list[str] = Field(default_factory=list)
    forbidden_concepts: list[str] = Field(default_factory=list)
    accepted_paraphrases: dict[str, list[str]] = Field(default_factory=dict)
    evidence_groups: dict[str, list[list[str]]] = Field(default_factory=dict)
    minimum_support: dict[str, float] = Field(default_factory=dict)
    abstention_reason: str | None = None


def normalize_identifier(value: str) -> str:
    """Ethereum is case insensitive; Solana and opaque source IDs are not."""
    text = str(value or "").strip()
    return text.lower() if text.lower().startswith("ethereum:") else text


class ClaimRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str
    concept: str
    statement: str
    structured_value: Any = None
    status: Literal["accepted", "contested", "unresolved"] = "unresolved"
    required: bool = True
    claim_type: str = "analytical"
    evidence_ids: list[str] = Field(default_factory=list)
    citation_refs: list[str] = Field(default_factory=list)
    support_refs: list[str] = Field(default_factory=list)
    lineage_refs: list[str] = Field(default_factory=list)
    support_grade: Literal["direct", "lineage", "contextual", "unsupported"] = "unsupported"
    support_score: float = Field(default=0, ge=0, le=1)
    confidence: float = Field(default=0, ge=0, le=1)
    decision_rule: str = ""
    failure_reason: str | None = None
    explanation_segment: str = ""


class EvidenceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    query_id: str
    claim_id: str
    dataset: str = "frozen_packet"
    evidence_type: str = "protocol_record"
    raw_refs: list[str] = Field(default_factory=list)
    transaction_refs: list[str] = Field(default_factory=list)
    aggregate_refs: list[str] = Field(default_factory=list)
    lineage_refs: list[str] = Field(default_factory=list)
    source_row_ids: list[str] = Field(default_factory=list)
    provenance_bindings: dict[str, list[str]] = Field(default_factory=dict)
    temporal_scope: dict[str, Any] = Field(default_factory=dict)
    availability: dict[str, bool] = Field(default_factory=dict)
    support_grade: str = "unsupported"
    support_score: float = Field(default=0, ge=0, le=1)
    explanation: str
    integrity_hash: str


class AnalyticalPacket(BaseModel):
    """The runtime boundary contains no expected answers or review metadata."""
    model_config = ConfigDict(extra="forbid")
    query_id: str
    query: str
    task_spec: TaskSpec
    evidence_packet: dict[str, Any]
    evidence_packet_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _safe_packet(self):
        from mars.app.schemas.service_composition import stable_hash
        if self.task_spec.task_family not in {
            TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION, TaskFamily.BRIDGE_COMPLETION_VERIFICATION,
            TaskFamily.ACCOUNT_PROFILE_SIMILARITY, TaskFamily.DIRECTIONAL_BRIDGE_FLOW_SHIFT,
            TaskFamily.LARGE_TRANSFER_QUALIFICATION,
        }:
            raise ValueError("the analytical interface requires one of the five documented task families")
        if stable_hash(self.evidence_packet) != self.evidence_packet_hash:
            raise ValueError("analytical evidence packet hash changed")
        prohibited = {"gold", "expected_answer", "annotator_a", "annotator_b", "adjudication",
                      "answerability", "decision_label", "construction_answerable", "should_abstain"}
        def inspect(value):
            if isinstance(value, dict):
                if prohibited & value.keys():
                    raise ValueError("evaluator labels are prohibited at the runtime boundary")
                for child in value.values():
                    inspect(child)
            elif isinstance(value, list):
                for child in value:
                    inspect(child)
            elif isinstance(value, float) and not math.isfinite(value):
                raise ValueError("nonfinite observation in analytical packet")
        inspect(self.evidence_packet)
        return self


class AnswerContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query_id: str
    task_family: TaskFamily
    output_kind: OutputKind = OutputKind.STRUCTURED_SUMMARY
    execution_status: Literal["completed", "evidence_insufficient", "rejected", "unknown"]
    abstained: bool
    abstention_reason: str | None = None
    summary: str
    structured_fields: dict[str, Any] = Field(default_factory=dict)
    claims: list[ClaimRecord] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0, ge=0, le=1)

