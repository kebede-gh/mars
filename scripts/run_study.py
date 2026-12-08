#!/usr/bin/env python3
"""The coordinator entry point for the MARS service study."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from mars.app.tools import study


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("configs/study.json"))
    parser.add_argument("--phase", required=True, choices=("doctor", "register", "rescore-reference", "oracle", "smoke", "pilot", "development", "validation", "check", "freeze", "full", "score", "performance", "prepare-development-review", "validate-development-review", "amend-development", "amend-analysis", "prepare-review", "validate-review", "figures", "release"))
    parser.add_argument("--check-phase", choices=study.PHASES, default="full")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--reviewer")
    parser.add_argument("--disclosure")
    args = parser.parse_args()
    config = study.load_config(args.config)
    with study.study_lock(config):
        result = dispatch(args, parser, config)
    print(json.dumps(study._clean(result), sort_keys=True, indent=2, allow_nan=False))
    if args.phase == "validate-development-review" and not result.get("progression_allowed"):
        return 1
    return 0 if result.get("valid") else 1


def dispatch(args, parser, config):
    if args.phase == "amend-analysis":
        return study.amend_analysis(config, reviewer=args.reviewer, disclosure=args.disclosure)
    if args.phase == "rescore-reference":
        from mars.app.tools.reference_analysis import rescore
        return rescore(config)
    if args.phase == "performance":
        from mars.app.tools.performance import measure
        return measure(config)
    if args.phase in {"prepare-development-review", "validate-development-review"}:
        from mars.app.tools.review import prepare_review, validate_review
        return (prepare_review if args.phase.startswith("prepare") else validate_review)(config, development=True)
    if args.phase == "amend-development":
        from mars.app.tools.development import amend
        return amend(config, reviewer=args.reviewer, disclosure=args.disclosure)
    if args.phase == "register":
        if not args.reviewer or not args.disclosure:
            parser.error("registration requires --reviewer and --disclosure")
        result = study.register(config, reviewer=args.reviewer, disclosure=args.disclosure)
    elif args.phase in study.PHASES:
        result = study.execute(config, args.phase, plan_only=args.plan_only, retry_failed=args.retry_failed)
    elif args.phase == "check":
        result = study.check(config, args.check_phase)
    else:
        action = {"doctor": study.doctor, "freeze": study.freeze, "score": study.score,
                  "prepare-review": study.prepare_review, "validate-review": study.validate_review,
                  "figures": study.figures, "release": study.release}[args.phase]
        result = action(config)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
