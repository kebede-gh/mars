"""Supervisor-owned, explicit interactive retrieval; never called by the study."""
from __future__ import annotations
import hashlib
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from dotenv import load_dotenv


class SupervisorRPC:
    def retrieve(self, chain, transaction, *, interactive=False):
        if not interactive:
            raise RuntimeError("RPC requires an explicit interactive request")
        if chain not in {"ethereum", "solana"} or not isinstance(transaction, str) or not transaction.strip():
            raise ValueError("a chain and exact transaction identity are required")
        load_dotenv(override=False)
        url = os.environ.get("ETH_RPC_URL" if chain == "ethereum" else "SOL_RPC_URL", "")
        if not url.startswith(("https://", "http://")):
            raise RuntimeError("the private RPC URL is not configured")
        method = "eth_getTransactionReceipt" if chain == "ethereum" else "getTransaction"
        params = [transaction] if chain == "ethereum" else [transaction, {"encoding": "json", "maxSupportedTransactionVersion": 0}]
        request = urllib.request.Request(url, data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
                                         headers={"Content-Type": "application/json"})
        limit = min(8000000, max(1, int(os.environ.get("MARS_RPC_MAX_RESPONSE_BYTES", "8000000"))))
        started = time.perf_counter()
        # Connection exceptions deliberately omit private endpoint strings from public errors.
        try:
            with urllib.request.urlopen(request, timeout=min(8, float(os.environ.get("MARS_RPC_TIMEOUT_SECONDS", "8")))) as response:
                data = response.read(limit+1)
        except Exception:
            raise RuntimeError("RPC transport failed; inspect the private endpoint configuration") from None
        if len(data) > limit:
            raise RuntimeError("RPC response exceeds the configured byte limit")
        payload = json.loads(data)
        if payload.get("error") or payload.get("result") is None:
            raise RuntimeError("RPC did not return the requested record")
        return {"chain": chain, "transaction": transaction, "method": method, "record": payload["result"],
                "response_sha256": hashlib.sha256(data).hexdigest(), "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                "elapsed_ms": (time.perf_counter()-started)*1000, "scope": "interactive_only"}
