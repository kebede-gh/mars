from __future__ import annotations
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from mars.app.schemas.service_composition import stable_hash


class StudyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    study_id: Literal["mars_services"] = "mars_services"
    evidence_root: str = "../mars-frozen-inputs"
    completed_root: str = "../mars-reviewed-release"
    source_bundle: str = "storage/semantic_composition"
    input_inventory: str = "configs/inputs.json"
    predicate_contracts: str = "configs/predicates.json"
    output_root: Literal["storage/study"] = "storage/study"
    release_root: Literal["artifacts/study_release"] = "artifacts/study_release"
    random_seed: int = 20260826
    evidence_status: Literal["development_informed_reexecution"] = "development_informed_reexecution"
    bootstrap_samples: Literal[10000] = 10000
    compiler_node_limit: int = Field(default=200000, ge=1000, le=1000000)
    minimum_role_cases: Literal[8] = 8
    minimum_role_effect: Literal[0.02] = .02
    human_sample_count: Literal[60] = 60
    development_sample_count: Literal[15] = 15
    minimum_human_quality: Literal[0.80] = .80
    maximum_interrater_mae: Literal[0.25] = .25
    development_revision: Literal[0, 1] = 0
    role_metrics: dict[str, str] = Field(default_factory=lambda: {
        "supervisor": "work_avoided", "eth_analyst": "required_claim_support", "sol_analyst": "required_claim_support",
        "resolver": "decision_correct", "verifier": "unsafe_rejection", "composer": "explanation_completeness"})

    @model_validator(mode="after")
    def _paths(self):
        for value in (self.output_root, self.release_root):
            if Path(value).resolve() != Path.cwd().resolve() / value:
                raise ValueError("execution outputs must not follow links outside their dedicated paths")
        for value in (self.source_bundle, self.predicate_contracts, self.input_inventory):
            if Path(value).is_absolute() or ".." in Path(value).parts:
                raise ValueError("input bundle paths must be relative and contained")
        expected = {"supervisor": "work_avoided", "eth_analyst": "required_claim_support", "sol_analyst": "required_claim_support",
                    "resolver": "decision_correct", "verifier": "unsafe_rejection", "composer": "explanation_completeness"}
        if self.role_metrics != expected:
            raise ValueError("role metrics must match the declared responsibilities")
        return self

    @property
    def config_hash(self):
        return stable_hash(self.model_dump(mode="json"))
