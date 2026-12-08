"""Fixed conditions and counts, with evaluator-only fault metadata."""
from dataclasses import dataclass
from mars.app.schemas.service_composition import stable_hash, SIX_AGENT_ORDER
from mars.app.tools.diagnostics import diagnostic_parents, FAULTS

PHASES = ("oracle", "smoke", "pilot", "development", "validation", "full")


@dataclass(frozen=True)
class WorkItem:
    case: object
    mode: str
    fault: str | None = None
    diagnostic: bool = False
    repetition: int = 1

    @property
    def suite(self):
        return "verification" if self.diagnostic else self.case.suite

    @property
    def case_id(self):
        return self.case.case_id + ("::"+(self.fault or "clean") if self.diagnostic else "")

    @property
    def key(self):
        return f"{self.suite}|{self.case_id}|{self.mode}|{self.repetition}"


def development_sample(primary, seed):
    result = []
    for family in sorted({case.family for case in primary if case.suite == "analytical"}):
        for label in (True, False, None):
            pool = [case for case in primary if case.suite == "analytical" and case.split == "dev"
                    and case.family == family and case.expected.get("decision_label") is label]
            if not pool:
                raise RuntimeError("development explanation stratum missing")
            result.append(min(pool, key=lambda case: stable_hash([seed, "development_review", case.case_id])))
    return result


def schedule(config, phase, primary, robustness):
    if phase not in PHASES:
        raise ValueError("unknown study phase")
    if phase == "oracle":
        return [WorkItem(case, "oracle") for case in primary if case.suite == "composition" and case.split == "dev"]
    if phase == "development":
        return [WorkItem(case, "mars") for case in development_sample(primary, config.random_seed)]
    cases = [case for case in primary if phase == "full" or case.split == ("validation" if phase == "validation" else "dev")]
    if phase == "smoke":
        selected = []
        for suite in ("analytical", "composition"):
            pool = sorted((case for case in cases if case.suite == suite), key=lambda case: stable_hash([config.random_seed, "smoke", case.case_id]))
            selected.extend(pool[:6])
        cases = selected
    items = []
    for case in cases:
        modes = ["mars", "direct", "eager"] if case.suite == "analytical" else ["mars", "bm25", "oracle"]
        if case.suite == "analytical" and case.family == "bridge_transaction_association":
            modes += ["association_time_amount", "association_calibrated"]
        items.extend(WorkItem(case, mode) for mode in modes)
        if phase == "full" and case.suite == "analytical" and case.split == "test":
            items.extend(WorkItem(case, "mars_no_"+role) for role in SIX_AGENT_ORDER if role != "supervisor")
    if phase == "full":
        for case in robustness:
            modes = ("mars", "direct", "eager") if case.suite == "analytical" else ("mars", "bm25")
            items.extend(WorkItem(case, mode) for mode in modes)
        for parent in diagnostic_parents(primary, config.random_seed):
            for fault in (None, *FAULTS):
                items.extend(WorkItem(parent, mode, fault=fault, diagnostic=True) for mode in ("mars", "unchecked"))
        if len(items) != 2870:
            raise RuntimeError(f"fixed quality schedule must contain 2870 observations, observed {len(items)}")
    return sorted(items, key=lambda item: (item.diagnostic, item.case.robustness,
        stable_hash([config.random_seed, "case", item.suite, item.case_id]), stable_hash([config.random_seed, "method", item.key])))
