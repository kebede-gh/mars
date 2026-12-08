from mars.app.tools.evidence_scope import scoped_chain_view, source_records, row_refs, resolve_alias


def chain_node(packet, chain):
    view = scoped_chain_view(packet.evidence_packet, chain)
    refs = set()
    for row in source_records(view):
        for key in ("tx_uid", "source_tx_uid", "destination_tx_uid"):
            if str(row.get(key) or "").startswith(chain+":"):
                refs.add(str(row[key]))
        for prefix in ("source", "destination"):
            if row.get(prefix+"_chain") == chain and row.get(prefix+"_tx"):
                refs.add(chain+":"+str(row[prefix+"_tx"]))
    targets = [ref for ref in packet.task_spec.target_transactions if ref.lower().startswith(chain+":")]
    matches = {target: resolve_alias(target, refs) for target in targets}
    return {"chain": chain, "delivered_view": view, "endpoint_validation": {
        "complete": bool(targets) and all(matches.values()), "targets": matches}, "row_count": len(source_records(view))}


def eth_node(packet):
    return chain_node(packet, "ethereum")
