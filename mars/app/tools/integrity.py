from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
from typing import Any


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1048576), b""):
            digest.update(block)
    return digest.hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def contained(root: Path, relative: str) -> Path:
    root = root.resolve()
    value = Path(relative)
    if value.is_absolute() or ".." in value.parts:
        raise RuntimeError("input path is not a contained relative path")
    target = (root / value).resolve()
    if root != target and root not in target.parents:
        raise RuntimeError("input path escapes its evidence root")
    return target


def manifest_files(path: Path, root: Path) -> dict[str, str]:
    verified = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, relative = line.split(maxsplit=1)
        relative = relative.lstrip("*")
        # The original manifests use either repository-relative or manifest-relative paths.
        candidates = [contained(path.parent, relative), contained(root, relative)]
        target = next((p for p in candidates if p.is_file()), candidates[0])
        if len(digest) != 64 or sha256(target) != digest:
            raise RuntimeError(f"immutable input checksum mismatch: {target}")
        verified[str(target)] = digest
    if not verified:
        raise RuntimeError(f"empty checksum manifest: {path}")
    return verified


def implementation_manifest() -> dict[str, Any]:
    analysis = {"research_scoring.py", "statistics.py", "analysis.py", "reference_analysis.py", "metrics.py", "publication.py", "plot_layout.py"}
    paths = sorted({p for p in Path("mars").rglob("*.py") if p.is_file() and p.name not in analysis} |
                   {Path(name) for name in ("scripts/run_study.py", ".env.example", "pyproject.toml", "requirements.txt",
                                            "requirements-linux-py310.lock", "configs/predicates.json", "configs/inputs.json")})
    entries = [{"path": p.as_posix(), "sha256": sha256(p)} for p in paths]
    from mars.app.schemas.service_composition import stable_hash
    return {"entries": entries, "implementation_fingerprint": stable_hash(entries)}


def analysis_manifest():
    from mars.app.schemas.service_composition import stable_hash
    names = ("mars/app/tools/research_scoring.py", "mars/app/tools/statistics.py", "mars/app/tools/analysis.py",
             "mars/app/tools/reference_analysis.py", "mars/app/tools/metrics.py", "configs/analysis.json")
    files = {name: sha256(Path(name)) for name in names}
    return {"files": files, "analysis_fingerprint": stable_hash(files)}
