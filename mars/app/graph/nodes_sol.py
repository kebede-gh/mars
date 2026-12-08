from mars.app.graph.nodes_eth import chain_node


def sol_node(packet):
    return chain_node(packet, "solana")
