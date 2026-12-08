import argparse
import json
from pathlib import Path
from governance_evaluation import study, timing
from mars.app.tools.integrity import atomic_json, sha256


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="configs/governance_evaluation.json")
    parser.add_argument("--phase", required=True, choices=["prepare", "pilot", "evaluate", "timing", "profile", "analyze", "release", "verify", "_timing-batch"])
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--method", choices=["mars", "direct", "eager"])
    parser.add_argument("--workers", type=int, choices=[1, 2, 4])
    parser.add_argument("--repetition", type=int, choices=[1, 2, 3])
    args = parser.parse_args()
    config = study.load_config(args.config)
    if args.phase == "_timing-batch":
        if None in (args.method, args.workers, args.repetition):
            parser.error("timing batch requires all batch identifiers")
        result = timing.timing_batch(config, args.method, args.workers, args.repetition)
    else:
        with study.lock(config):
            if args.phase == "prepare":
                result = study.prepare(config)
            elif args.phase in {"pilot", "evaluate"}:
                result = study.execute(config, "dev" if args.phase == "pilot" else "test", retry_failed=args.retry_failed)
            elif args.phase == "timing":
                result = timing.measure(config, args.config)
            elif args.phase == "profile":
                result = timing.profile(config)
            elif args.phase == "analyze":
                result = study.analyze(config)
                timing.workload_mix(config)
            elif args.phase == "release":
                protocol = study.verify(config)
                target = study.root(config)
                required = ["analysis.json", "diagnostic_metrics.parquet", "timing/manifest.json", "profile.json", "workload_mix.json"]
                for name in required:
                    if not (target/name).is_file():
                        raise RuntimeError("missing completed output: "+name)
                files = {path.relative_to(target).as_posix(): sha256(path) for path in target.rglob("*")
                         if path.is_file() and path.suffix in {".json", ".parquet", ".sqlite"} and path.name != "release.json"}
                result = {"valid": True, "protocol_hash": protocol["protocol_hash"], "files": files,
                          "completed_release_unchanged": study.verify_release(config)}
                atomic_json(target/"release.json", result)
            else:
                protocol = study.verify(config)
                target = study.root(config)
                report = json.loads((target/"release.json").read_text())
                if report["protocol_hash"] != protocol["protocol_hash"]:
                    raise RuntimeError("release identity mismatch")
                for name, digest in report["files"].items():
                    if sha256(target/name) != digest:
                        raise RuntimeError("diagnostic release changed: "+name)
                result = {"valid": True, "files_verified": len(report["files"]), "completed_release": study.verify_release(config)}
    if args.phase in {"analyze", "timing", "profile"}:
        print(json.dumps({"valid": result["valid"], "phase": args.phase,
                          "output": config["output"], "architecture_advantage_demonstrated": result.get("architecture_advantage_demonstrated")}, indent=2))
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
