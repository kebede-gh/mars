#!/usr/bin/env python3
"""Entry point for separately frozen diagnostics; completed study is read-only."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from governance_evaluation.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
