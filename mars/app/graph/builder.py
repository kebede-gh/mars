"""Conditional deterministic driver with concurrent independent chain stages."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from time import perf_counter
from types import SimpleNamespace
from mars.app.schemas.evaluation_models import AnalyticalPacket
from mars.app.schemas.service_composition import stable_hash
from mars.app.graph.nodes_supervisor import supervisor_node
from mars.app.graph.nodes_eth import eth_node
from mars.app.graph.nodes_sol import sol_node
from mars.app.graph.nodes_resolver import resolver_node
from mars.app.graph.nodes_verifier import verifier_node
from mars.app.graph.nodes_composer import composer_node
from mars.app.tools.evidence_scope import receipt, scoped_chain_view


def run_analytical(packet, *, method="mars", omitted_role=None, fault=None, unchecked=False):
    if type(packet) is not AnalyticalPacket:
        raise TypeError("analytical runtime accepts label-free AnalyticalPacket only")
    if method not in {"mars", "direct", "eager"}:
        raise ValueError("unknown analytical execution method")
    before = stable_hash(packet.model_dump(mode="json"))
    started = perf_counter()
    direct, eager = method == "direct", method == "eager"
    route = supervisor_node(packet, eager=eager, direct=direct)
    if not route["committed"]:
        raise RuntimeError("analytical service plan rejected: "+str(route["validation"]))
    traces, stages = [], []
    work_count = 0
    def record(role, inputs, output, consumers):
        nonlocal work_count
        work_count += 1
        if direct:
            return
        stages.append(receipt(role, inputs, output, consumers))
        if not direct:
            traces.append({key: value for key, value in stages[-1].items() if key != "output"})
    record("supervisor", packet.model_dump(mode="json"), route, route["roles"][1:])
    chain_outputs = {}
    selected = {"eth_analyst" if chain == "ethereum" else "sol_analyst" for chain in route["chains"]}
    functions = {"eth_analyst": eth_node, "sol_analyst": sol_node}
    chain_packets = {}
    for role in selected:
        view = scoped_chain_view(packet.evidence_packet, "ethereum" if role == "eth_analyst" else "solana")
        chain_packets[role] = packet.model_copy(update={"evidence_packet": view, "evidence_packet_hash": stable_hash(view)})
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="mars-chain") as pool:
        work = {role: pool.submit(functions[role], chain_packets[role]) for role in sorted(selected)}
        for role, future in work.items():
            output = future.result()
            if role != omitted_role:
                chain_outputs[role] = output
                record(role, chain_packets[role].evidence_packet, output, ["resolver", "verifier"])
    candidate = resolver_node(packet, chain_outputs, force_gap=bool(route["gaps"]))
    if "resolver" in route["roles"]:
        if omitted_role == "resolver":
            candidate = resolver_node(packet, chain_outputs, force_gap=True)
        else:
            record("resolver", {"packet": packet.evidence_packet, "chain_outputs": chain_outputs}, candidate, ["verifier", "composer"])
    verification_packet = packet
    if fault:
        from mars.app.tools.diagnostics import inject_candidate_fault
        candidate, verification_packet = inject_candidate_fault(packet, candidate, fault)
    verification = verifier_node(verification_packet, candidate, chain_outputs,
        unchecked=unchecked, missing_roles=selected-set(chain_outputs))
    if omitted_role == "verifier":
        verification["accepted"] = False
        for claim in verification["claims"]:
            claim.update(status="unresolved", support_grade="unsupported", support_score=0.)
    else:
        record("verifier", {"candidate": candidate, "chain_outputs": chain_outputs}, verification, ["composer"])
    presentation_task = SimpleNamespace(query_id=packet.query_id, task_spec=packet.task_spec)
    presented = composer_node(presentation_task, verification) if omitted_role != "composer" else {
        "answer": "", "answer_contract": None, "explanation_contract_valid": False}
    if omitted_role != "composer":
        record("composer", verification, presented, ["analyst"])
    for trace in traces:
        trace["consumer_receipts"] = [{"agent": stage["agent"], "input_fingerprint": stage["input_fingerprint"]}
                                      for stage in stages if stage["agent"] in trace["downstream_consumers"]]
        if "analyst" in trace["downstream_consumers"]:
            trace["consumer_receipts"].append({"agent": "analyst", "input_fingerprint": stable_hash(presented)})
    if before != stable_hash(packet.model_dump(mode="json")):
        raise RuntimeError("analytical execution mutated its input")
    return {**presented, "committed": not direct, "route_plan": route, "validation": route["validation"],
        "decision": candidate, "decision_label": candidate["value"], "abstained": candidate["value"] is None or not verification["accepted"],
        "accepted_decision_label": candidate["value"] if verification["accepted"] else None,
        "claims": verification["claims"], "evidence": verification["evidence"], "verification": verification,
        "execution_status": "completed" if verification["accepted"] and candidate["value"] is not None else "evidence_insufficient",
        "agent_contributions": traces, "stage_receipts": stages, "executed_roles": work_count,
        "evidence_packet_hash": packet.evidence_packet_hash, "input_fingerprint": before,
        "diagnostic_derivation": {"parent_packet_hash": packet.evidence_packet_hash,
            "verification_view_hash": verification_packet.evidence_packet_hash,
            "candidate_fingerprint": stable_hash(candidate)} if fault or unchecked else None,
        "output_fingerprint": stable_hash(presented), "elapsed_ms": (perf_counter()-started)*1000}
