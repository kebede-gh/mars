from __future__ import annotations
import json
from pathlib import Path
from mars.app.schemas.service_composition import CompositionEvaluatorCase
from mars.app.tools.engine import run_query
from mars.app.schemas.evaluation_models import AnalyticalPacket
from mars.app.graph.builder import run_analytical


class QueryService:
    """Packet-scoped deterministic service; evaluation targets are never accepted."""

    def __init__(self, predicates_path=Path("configs/predicates.json")):
        self.predicates = json.loads(Path(predicates_path).read_text(encoding="utf-8"))

    def run_query(self, packet: dict):
        if "query_id" in packet:
            return run_analytical(AnalyticalPacket.model_validate(packet))
        case = CompositionEvaluatorCase.model_validate(packet)
        return run_query(case, self.predicates)
