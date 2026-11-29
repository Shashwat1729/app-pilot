"""Enforces the module layering described in docs/ARCHITECTURE.md (no third-party tool needed)."""
from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "apppilot"
# package -> packages it must NOT import (leaf layers never import upward)
FORBIDDEN = {
    "core": {"api", "orchestrator", "db", "skills", "execution", "learning", "verification", "security", "observation", "memory", "providers", "traces", "inference", "embeddings"},
    "traces": {"api", "orchestrator", "db", "execution", "learning", "verification"},
    "skills": {"api", "orchestrator", "execution", "learning", "verification", "observation"},
    "execution": {"api", "orchestrator", "learning", "db"},
    "verification": {"api", "orchestrator", "learning", "db"},
    "learning": {"api", "orchestrator"},
    "memory": {"api", "orchestrator"},
    "db": {"api", "orchestrator", "learning", "execution", "verification"},
}


def _imports() -> dict[str, set[str]]:
    deps: dict[str, set[str]] = defaultdict(set)
    for f in ROOT.rglob("*.py"):
        pkg = f.relative_to(ROOT).parts[0].removesuffix(".py")
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            mods = [n.module] if isinstance(n, ast.ImportFrom) and n.module else [a.name for a in n.names] if isinstance(n, ast.Import) else []
            for mod in mods:
                parts = mod.split(".")
                if parts[0] == "apppilot" and len(parts) > 1 and parts[1] != pkg:
                    deps[pkg].add(parts[1])
    return deps


def test_no_upward_imports():
    deps = _imports()
    bad = {(p, d) for p, forb in FORBIDDEN.items() for d in deps.get(p, set()) & forb}
    assert not bad, f"layering violations: {sorted(bad)}"


def test_no_package_cycles():
    deps = _imports()
    state: dict[str, int] = {}

    def visit(n: str, path: list[str]) -> None:
        if state.get(n) == 1:
            raise AssertionError("cycle: " + " -> ".join([*path[path.index(n):], n]))
        if state.get(n) == 2:
            return
        state[n] = 1
        for d in sorted(deps.get(n, ())):
            visit(d, [*path, n])
        state[n] = 2

    for p in sorted(deps):
        visit(p, [])
