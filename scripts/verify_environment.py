#!/usr/bin/env python3
import argparse
import importlib
import importlib.metadata
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--lock", type=Path, default=Path("requirements-linux-py310.lock"))
    args = parser.parse_args()
    errors, versions, mismatches = {}, {}, {}
    modules = {"python-dotenv": "dotenv"}
    for line in args.lock.read_text().splitlines():
        if "==" not in line or line.lstrip().startswith("#"):
            continue
        package, expected = line.strip().split("==")
        try:
            versions[package] = importlib.metadata.version(package)
            importlib.import_module(modules.get(package, package.replace("-", "_")))
            if versions[package] != expected:
                mismatches[package] = {"expected": expected, "actual": versions[package]}
        except Exception as exc:
            errors[package] = f"{type(exc).__name__}: {exc}"
    compatible = sys.version_info[:2] == (3, 10)
    ok = not errors and compatible and (not args.strict or not mismatches)
    print(json.dumps({"ok": ok, "python": {"compatible": compatible, "executable": sys.executable,
          "version": sys.version.split()[0]}, "import_errors": errors, "version_mismatches": mismatches,
          "versions": versions}, indent=2, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
