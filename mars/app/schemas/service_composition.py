from __future__ import annotations
import hashlib
import json
import math
import re
from datetime import date, datetime
from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from mars.app.schemas.evaluation_models import ExpectedAnswer, TaskFamily

SIX_AGENT_ORDER = ("supervisor", "eth_analyst", "sol_analyst", "resolver", "verifier", "composer")

def stable_hash(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, default=str, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def valid_service_id(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z0-9_.-]+", str(value or "")))


class CompositionFamily(str, Enum):
    SERVICE_DISCOVERY = "service_discovery"
    SCHEMA_INTEROPERABILITY = "schema_interoperability"
    CONSTRAINED_COMPOSITION = "constrained_composition"


class NoveltyStratum(str, Enum):
    ROUTINE = "routine_structured"
    SEMANTIC = "semantic_mapping"
    UNSATISFIABLE = "unsatisfiable_or_conflicting"


class CompositionPacketStatus(str, Enum):
    VALID = "valid"
    INVALID = "invalid"
    MALFORMED = "malformed"


class DocumentationSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]+$")
    title: str = Field(min_length=1, max_length=240)
    canonical_url: str = Field(min_length=8)
    snapshot_url: str | None = None
    authority: str = Field(min_length=1, max_length=160)
    license: str = Field(min_length=1, max_length=120)
    redistribution_permitted: bool
    protocol: str | None = None
    protocol_version: str = Field(min_length=1, max_length=120)
    valid_from_utc: datetime | None = None
    valid_to_utc: datetime | None = None
    applicability_evidence: str = Field(min_length=1, max_length=500)
    required: bool = True

    @model_validator(mode="after")
    def _valid_interval(self) -> "DocumentationSource":
        if (
            self.valid_from_utc is not None
            and self.valid_to_utc is not None
            and self.valid_from_utc > self.valid_to_utc
        ):
            raise ValueError("documentation validity interval is reversed")
        if self.protocol in {"allbridge", "wormhole"}:
            if self.valid_from_utc is None or self.valid_to_utc is None:
                raise ValueError(
                    "bridge documentation requires a bounded validity interval"
                )
            if not self.snapshot_url:
                raise ValueError(
                    "bridge documentation requires a concrete snapshot URL"
                )
        return self


class DocumentationSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: DocumentationSource
    local_path: str
    acquired_at_utc: datetime
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(gt=0)
    applicable_to_observation_window: bool


class ServiceField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    type: str = Field(min_length=1, max_length=120)
    required: bool = True
    allow_multiple: bool = False
    description: str = Field(default="", max_length=240)


class ServiceCard(BaseModel):
    """Visible, versioned service description shared by every condition."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    service_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]+$")
    adapter_id: str = Field(pattern=r"^frozen::[a-z][a-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=700)
    owner_role: Literal[
        "supervisor",
        "eth_analyst",
        "sol_analyst",
        "resolver",
        "verifier",
        "composer",
    ]
    chain: Literal["ethereum", "solana", "cross_chain", "control"]
    protocol: str | None = None
    protocol_version: str = Field(default="internal", min_length=1, max_length=120)
    documentation_refs: list[str] = Field(min_length=1)
    inputs: list[ServiceField] = Field(default_factory=list)
    outputs: list[ServiceField] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    capability_phrases: list[str] = Field(min_length=1)
    available: bool = True
    read_only: bool = True
    median_latency_ms: float = Field(default=0.0, ge=0.0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)

    @field_validator(
        "documentation_refs", "dependencies", "capability_phrases"
    )
    @classmethod
    def _unique_text(cls, values: list[str]) -> list[str]:
        normalized = [str(value).strip() for value in values if str(value).strip()]
        if len(normalized) != len(set(normalized)):
            raise ValueError("service-card list values must be unique")
        return normalized

    @model_validator(mode="after")
    def _safe_service(self) -> "ServiceCard":
        if not self.read_only:
            raise ValueError("the composition study permits read-only services only")
        if self.service_id in self.dependencies:
            raise ValueError("a service cannot depend on itself")
        for name, fields in (("input", self.inputs), ("output", self.outputs)):
            names = [field.name for field in fields]
            if len(names) != len(set(names)):
                raise ValueError(f"duplicate {name} field in service card")
        return self


class ServiceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_service: str
    source_field: str
    target_service: str
    target_field: str

    @model_validator(mode="after")
    def _different_services(self) -> "ServiceBinding":
        if self.source_service == self.target_service:
            raise ValueError("a binding must connect two different services")
        return self

    @property
    def key(self) -> str:
        return (
            f"{self.source_service}.{self.source_field}->"
            f"{self.target_service}.{self.target_field}"
        )


class ServiceEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_service: str
    target_service: str

    @model_validator(mode="after")
    def _not_self_edge(self) -> "ServiceEdge":
        if self.source_service == self.target_service:
            raise ValueError("a dependency edge cannot be a self-loop")
        return self

    @property
    def key(self) -> str:
        return f"{self.source_service}->{self.target_service}"


class CapabilityClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: str
    service_id: str
    documentation_ref: str


class CompositionTaskSpec(BaseModel):
    """Runtime-safe request; it deliberately contains no gold service IDs."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    request_id: str
    base_case_id: str
    request: str = Field(min_length=1, max_length=1600)
    required_output_type: str = Field(min_length=1, max_length=120)
    hard_constraints: dict[str, str | int | float | bool] = Field(
        default_factory=dict
    )
    evidence_scope_refs: list[str] = Field(min_length=1)
    permitted_service_ids: list[str] = Field(min_length=1)
    unavailable_service_ids: list[str] = Field(default_factory=list)
    maximum_services: int = Field(default=8, ge=1, le=12)
    maximum_latency_ms: float | None = Field(default=None, gt=0.0)
    maximum_cost_usd: float | None = Field(default=None, ge=0.0)
    strict_evidence_scope: Literal[True] = True

    @field_validator(
        "evidence_scope_refs", "permitted_service_ids", "unavailable_service_ids"
    )
    @classmethod
    def _unique_lists(cls, values: list[str]) -> list[str]:
        normalized = [str(value).strip() for value in values if str(value).strip()]
        if len(normalized) != len(set(normalized)):
            raise ValueError("composition task lists must be unique")
        return normalized

    @field_validator("hard_constraints")
    @classmethod
    def _finite_constraints(
        cls, values: dict[str, str | int | float | bool]
    ) -> dict[str, str | int | float | bool]:
        for key, value in values.items():
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"constraint {key!r} must be finite")
        return values

    @model_validator(mode="after")
    def _available_subset(self) -> "CompositionTaskSpec":
        if not set(self.unavailable_service_ids) <= set(self.permitted_service_ids):
            raise ValueError("unavailable services must be part of the visible catalog")
        return self


class ServiceCompositionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    ordered_service_ids: list[str] = Field(default_factory=list, max_length=12)
    bindings: list[ServiceBinding] = Field(default_factory=list, max_length=24)
    dependency_edges: list[ServiceEdge] = Field(default_factory=list, max_length=24)
    capability_claims: list[CapabilityClaim] = Field(
        default_factory=list, max_length=16
    )
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=8)
    abstain: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("ordered_service_ids", "unresolved_requirements")
    @classmethod
    def _proposal_unique_text(cls, values: list[str]) -> list[str]:
        normalized = [str(value).strip() for value in values if str(value).strip()]
        if len(normalized) != len(set(normalized)):
            raise ValueError("proposal identifiers must be unique")
        return normalized

    @model_validator(mode="after")
    def _coherent_proposal(self) -> "ServiceCompositionProposal":
        if self.abstain:
            if self.ordered_service_ids or self.bindings or self.dependency_edges:
                raise ValueError("an abstention cannot contain an executable plan")
            if not self.unresolved_requirements:
                raise ValueError("an abstention must identify an unresolved requirement")
        elif not self.ordered_service_ids:
            raise ValueError("a non-abstaining proposal requires at least one service")
        return self


class CompositionValidation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    reason_codes: list[
        Literal[
            "accepted",
            "declared_abstention",
            "request_mismatch",
            "unknown_service",
            "unavailable_service",
            "too_many_services",
            "too_few_services",
            "extraneous_service",
            "protocol_mismatch",
            "offline_adapter_required",
            "duplicate_binding",
            "duplicate_edge",
            "binding_service_not_selected",
            "binding_field_unknown",
            "binding_type_mismatch",
            "ambiguous_input_binding",
            "external_input_unavailable",
            "required_input_unbound",
            "missing_binding_edge",
            "required_output_missing",
            "dependency_not_selected",
            "missing_declared_dependency",
            "missing_dependency_edge",
            "service_order_violation",
            "cycle_detected",
            "qos_latency_violation",
            "qos_cost_violation",
            "documentation_ref_unknown",
            "provenance_gap",
        ]
    ] = Field(min_length=1)
    canonical_service_ids: list[str] = Field(default_factory=list)
    canonical_plan_hash: str | None = None
    total_latency_ms: float = Field(default=0.0, ge=0.0)
    total_cost_usd: float = Field(default=0.0, ge=0.0)
    rejected_claims: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _hash_only_accepted_plan(self) -> "CompositionValidation":
        if self.accepted and not self.canonical_plan_hash:
            raise ValueError("an accepted plan requires a canonical hash")
        if not self.accepted and self.canonical_plan_hash is not None:
            raise ValueError("a rejected plan cannot receive a canonical hash")
        return self


class CompositionGold(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feasible: bool
    acceptable_service_sets: list[list[str]] = Field(default_factory=list)
    required_service_ids: list[str] = Field(default_factory=list)
    forbidden_service_ids: list[str] = Field(default_factory=list)
    required_bindings: list[ServiceBinding] = Field(default_factory=list)
    required_edges: list[ServiceEdge] = Field(default_factory=list)
    final_answer: ExpectedAnswer
    acceptable_evidence_refs: list[str] = Field(default_factory=list)
    abstention_reason: str | None = None

    @model_validator(mode="after")
    def _coherent_gold(self) -> "CompositionGold":
        if self.feasible and not (
            self.acceptable_service_sets or self.required_service_ids
        ):
            raise ValueError("feasible gold requires a service constraint")
        if self.feasible and self.abstention_reason:
            raise ValueError("feasible gold cannot declare an abstention reason")
        if not self.feasible and not self.abstention_reason:
            raise ValueError("infeasible gold requires an abstention reason")
        if set(self.required_service_ids) & set(self.forbidden_service_ids):
            raise ValueError("required and forbidden services overlap")
        return self


class CompositionEvaluatorCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["mars-service-composition-case-v1"] = (
        "mars-service-composition-case-v1"
    )
    case_id: str
    split: Literal["dev", "validation", "test"]
    group_id: str
    # Study strata remain outside the executable task contract. In
    # particular, an "unsatisfiable" label would reveal the target answer.
    composition_family: CompositionFamily
    analytical_task_family: TaskFamily
    novelty_stratum: NoveltyStratum
    task_spec: CompositionTaskSpec
    service_cards: list[ServiceCard] = Field(min_length=1)
    evidence_packet: dict[str, Any]
    evidence_packet_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    leakage_keys: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _catalog_matches_task(self) -> "CompositionEvaluatorCase":
        def reject_labels(value):
            if isinstance(value, dict):
                if {"gold", "expected_answer", "annotator_a", "annotator_b", "adjudication", "answerability", "decision_label", "should_abstain"} & value.keys():
                    raise ValueError("evaluator labels are prohibited in executable evidence")
                for child in value.values():
                    reject_labels(child)
            elif isinstance(value, list):
                for child in value:
                    reject_labels(child)
        if type(self) is CompositionEvaluatorCase:
            reject_labels(self.evidence_packet)
        card_ids = [card.service_id for card in self.service_cards]
        if len(card_ids) != len(set(card_ids)):
            raise ValueError("evaluator case has duplicate service cards")
        if set(card_ids) != set(self.task_spec.permitted_service_ids):
            raise ValueError("task permitted-service set does not match service cards")
        return self


class CompositionGoldCase(CompositionEvaluatorCase):
    schema_version: Literal["mars-service-composition-gold-v1"] = (
        "mars-service-composition-gold-v1"
    )
    gold: CompositionGold
    annotator_a: dict[str, Any]
    annotator_b: dict[str, Any]
    adjudication: dict[str, Any]


class CapabilityRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirement_id: str = Field(min_length=1)
    capability: str = Field(min_length=1)
    rationale: str = Field(min_length=1)


class CapabilityOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability: str = Field(min_length=1)
    documentation_ref: str = Field(min_length=1)
    evidence_fields: list[str] = Field(min_length=1)
    absence_is_observable: bool = True


class SemanticSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_id: str = Field(min_length=1)
    request: str = Field(min_length=1)
    output_type: str = Field(default="analytical_decision", min_length=1)


class SemanticCompositionContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["mars-semantic-composition-contract"] = "mars-semantic-composition-contract"
    requirements: list[CapabilityRequirement] = Field(min_length=1)
    slots: list[SemanticSlot] = Field(min_length=1, max_length=3)
    service_capabilities: dict[str, list[CapabilityOffer]]
    reviewed: bool = False
    evidence_semantics: Literal["frozen_observations_not_live_rpc_payloads"] = "frozen_observations_not_live_rpc_payloads"

    @model_validator(mode="after")
    def _unique_contract(self) -> "SemanticCompositionContract":
        for values in ([r.requirement_id for r in self.requirements], [s.slot_id for s in self.slots]):
            if len(values) != len(set(values)):
                raise ValueError("contract requirement/slot IDs must be unique")
        if len({s.output_type for s in self.slots}) != len(self.slots):
            raise ValueError("each semantic slot must have a distinct typed output")
        return self


class SemanticChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_id: str
    service_id: str
    documentation_ref: str


class SemanticServiceSelection(BaseModel):
    """A semantic selection fixes services; the compiler owns bindings, edges and QoS."""
    model_config = ConfigDict(extra="forbid")
    request_id: str
    choices: list[SemanticChoice] = Field(default_factory=list, max_length=3)
    abstain: bool = False
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _coherent_selection(self) -> "SemanticServiceSelection":
        if self.abstain and (self.choices or not self.unresolved_requirements):
            raise ValueError("abstention needs a reason and no service choices")
        if not self.abstain and not self.choices:
            raise ValueError("selection requires at least one choice")
        if len({c.slot_id for c in self.choices}) != len(self.choices):
            raise ValueError("duplicate semantic slot")
        return self


class SemanticGrounding(BaseModel):
    """Auditable assertions, not a certificate of natural-language entailment."""

    model_config = ConfigDict(extra="forbid")
    operation: Literal[
        "episode_membership", "completion_rank", "transfer_consistency",
        "event_rate_comparison", "relative_value_qualification",
    ]
    request_quote: str = Field(min_length=6, max_length=4000)
    documentation_quote: str = Field(min_length=6, max_length=700)
    operand_quotes: list[str] = Field(default_factory=list, max_length=8)


class GroundedSemanticChoice(SemanticChoice):
    grounding: SemanticGrounding


class GroundedSemanticSelection(SemanticServiceSelection):
    choices: list[GroundedSemanticChoice] = Field(default_factory=list, max_length=3)


class CompositionCompilation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["compiled", "infeasible", "rejected", "unknown", "declared_abstention"]
    proposal: ServiceCompositionProposal | None = None
    reason_codes: list[str] = Field(min_length=1)
    explored_nodes: int = Field(default=0, ge=0)
    proof_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    compiler_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _coherent_compilation(self) -> "CompositionCompilation":
        if self.status == "compiled":
            if self.proposal is None or self.proposal.abstain or self.proof_hash is not None:
                raise ValueError("compiled status requires an executable proposal, not an infeasibility proof")
        elif self.proposal is not None:
            raise ValueError("non-compiled statuses cannot carry an executable proposal")
        if (self.status == "infeasible") != (self.proof_hash is not None):
            raise ValueError("only certified infeasibility may carry a proof hash")
        return self

