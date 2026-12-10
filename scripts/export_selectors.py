"""Export public transaction selectors without contacting any provider."""
import argparse
import csv
import gzip
import json
from pathlib import Path
import re
import sys

BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks"
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
PROTOCOLS = {"allBridge_data": "Allbridge", "wormhole_data": "Wormhole"}


def transaction_id(chain, value):
    if not isinstance(value, str):
        return None
    if chain == "ethereum":
        return value.lower() if re.fullmatch(r"0x[0-9a-fA-F]{64}", value) else None
    if chain != "solana":
        return None
    # Some frozen records prepend an Ethereum-style prefix to a Solana signature.
    signature = value.removeprefix("0x")
    if not 64 <= len(signature) <= 88 or any(c not in ALPHABET for c in signature):
        return None
    integer = 0
    for c in signature:
        integer = integer * 58 + ALPHABET.index(c)
    leading_zeros = len(signature) - len(signature.lstrip("1"))
    return signature if (integer.bit_length() + 7) // 8 + leading_zeros == 64 else None


def selectors(directory):
    rows = set()
    for path in sorted(directory.glob("*_primary.jsonl.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            for row in map(json.loads, stream):
                evidence = row["packet"]["evidence_packet"]
                records = evidence.get("source_records") or evidence.get("task_evidence", {}).get("source_records", [])
                for record in records:
                    prefix, _, provider_key = str(record.get("episode_id") or "").partition(":")
                    protocol = PROTOCOLS.get(prefix, "")
                    key = provider_key if protocol else ""
                    for direction in ("source", "destination"):
                        chain = record.get(f"{direction}_chain")
                        identifier = transaction_id(chain, record.get(f"{direction}_tx"))
                        if identifier:
                            rows.add((protocol, key, direction, chain, identifier))
    if not rows:
        raise ValueError("No transaction selectors found in the public primary packets")
    return sorted(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write a new CSV file instead of sending CSV to stdout")
    args = parser.parse_args()
    rows = selectors(BENCHMARKS)
    header = ("protocol", "provider_record_key", "direction", "chain", "transaction_id")
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            writer.writerows(rows)
    else:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


if __name__ == "__main__":
    main()
