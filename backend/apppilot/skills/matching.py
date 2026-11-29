"""Hybrid skill retrieval with an explicit score breakdown.

Similarity is NOT probability of success. `reliability` is reported separately with its sample size.
No vector DB is required: BM25 + character-trigram overlap run locally; an EmbeddingProvider can be
plugged in and is blended as one more lexical-semantic signal.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol

from apppilot.skills.spec import Skill

TOKEN = re.compile(r"[a-z0-9]+")
STOP = {"the", "a", "an", "of", "to", "for", "and", "in", "on", "with", "all", "my", "me", "please", "i", "it", "is", "that", "this", "from", "by", "then", "as"}


def tokens(text: str) -> list[str]:
    toks = [t for t in TOKEN.findall(text.lower()) if t not in STOP]
    return [_stem(t) for t in toks]


def _stem(t: str) -> str:
    for suf in ("ies", "es", "s", "ing", "ed"):
        if len(t) > len(suf) + 3 and t.endswith(suf):
            return t[: -len(suf)] + ("y" if suf == "ies" else "")
    return t


def trigrams(text: str) -> Counter[str]:
    s = " " + re.sub(r"\s+", " ", text.lower()) + " "
    return Counter(s[i:i + 3] for i in range(len(s) - 2))


class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class Candidate:
    skill: Skill
    skill_slug: str
    version_id: str
    runs: int = 0
    verified_successes: int = 0
    failure_penalty: float = 0.0  # from failure memory for this app (0..1)
    enabled: bool = True


@dataclass
class MatchResult:
    candidate: Candidate
    score: float
    components: dict[str, float]
    reliability: float
    reliability_samples: int
    excluded: str | None = None
    relevant: bool = True
    explanation: str = ""
    missing_inputs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"skill": self.candidate.skill_slug, "version": self.candidate.skill.version, "version_id": self.candidate.version_id,
                "score": round(self.score, 4), "components": {k: round(v, 4) for k, v in self.components.items()},
                "reliability": round(self.reliability, 4), "reliability_samples": self.reliability_samples,
                "excluded": self.excluded, "relevant": self.relevant, "explanation": self.explanation, "missing_inputs": self.missing_inputs}


# A skill is only a *candidate answer* when the request actually resembles it. The blended score includes
# priors (reliability, application, inputs) that must never carry an unrelated request over the line.
# MIN_SEMANTIC calibrated on all-MiniLM-L6-v2 (7 relevant requests: cosine 0.23-0.67; 5 unrelated: max 0.14). Small sample; re-calibrate if you change models.
MIN_TEXT, MIN_FUZZY, MIN_SEMANTIC = 0.12, 0.30, 0.20
SEMANTIC_WEIGHTS = {"text": 0.25, "semantic": 0.25, "fuzzy": 0.05, "application": 0.15, "inputs": 0.15, "reliability": 0.15}
WEIGHTS = {"text": 0.40, "fuzzy": 0.10, "application": 0.15, "inputs": 0.15, "reliability": 0.20}


def skill_document(s: Skill) -> str:
    parts = [s.name, s.name, s.description, " ".join(s.intent_phrases) * 2, " ".join(a.id for a in s.applications),
             " ".join(i.name.replace("_", " ") + " " + " ".join(i.aliases) + " " + i.description for i in s.inputs),
             " ".join(o.name.replace("_", " ") for o in s.expected_outputs)]
    return " ".join(parts)


class Bm25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75) -> None:
        self.docs, self.k1, self.b = docs, k1, b
        self.n = len(docs)
        self.avg = (sum(len(d) for d in docs) / self.n) if self.n else 0.0
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        self.idf = {t: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def score(self, q: list[str], i: int) -> float:
        d = self.docs[i]
        tf = Counter(d)
        s = 0.0
        for t in set(q):
            if t not in tf:
                continue
            f = tf[t]
            s += self.idf.get(t, 0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / (self.avg or 1)))
        return s

    def self_score(self, q: list[str]) -> float:
        """Upper-ish bound used to normalise to [0,1]."""
        s = 0.0
        for t in set(q):
            s += self.idf.get(t, math.log(1 + self.n + 0.5)) * (self.k1 + 1) / (1 + self.k1 * (1 - self.b + self.b * 0.5))
        return s or 1.0


def cosine(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    num = sum(v * b.get(k, 0) for k, v in a.items())
    den = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return num / den if den else 0.0


def reliability(runs: int, verified: int) -> float:
    """Beta(1,1)-smoothed verified success rate. Few samples ⇒ near 0.5 (honest uncertainty)."""
    return (verified + 1) / (runs + 2)


def rank(
    query: str, candidates: list[Candidate], *, application: str | None = None,
    input_fraction: dict[str, float] | None = None, missing: dict[str, list[str]] | None = None,
    available_capabilities: set[str] | None = None, limit: int = 10, semantic: dict[str, float] | None = None,
) -> list[MatchResult]:
    """`semantic` (optional) maps skill slug → embedding cosine similarity, computed by `semantic_scores`."""
    caps = available_capabilities or {"browser"}
    q = tokens(query)
    docs = [tokens(skill_document(c.skill)) for c in candidates]
    bm = Bm25(docs)
    norm = bm.self_score(q) if candidates else 1.0
    qtri = trigrams(" ".join(q))
    results: list[MatchResult] = []
    for i, c in enumerate(candidates):
        s = c.skill
        excl: str | None = None
        if not c.enabled:
            excl = "skill disabled"
        elif not set(s.capabilities) <= caps:
            excl = f"requires unavailable capabilities {sorted(set(s.capabilities) - caps)}"
        elif application and s.applications and application not in {a.id for a in s.applications}:
            excl = f"built for {[a.id for a in s.applications]}, not '{application}'"
        text = min(1.0, bm.score(q, i) / norm)
        fuzzy = cosine(qtri, trigrams(" ".join(docs[i])))
        app = 1.0 if (application and any(a.id == application for a in s.applications)) else (0.5 if not application or not s.applications else 0.0)
        inp = (input_fraction or {}).get(c.skill_slug, 1.0)
        rel = reliability(c.runs, c.verified_successes) * (1 - 0.5 * c.failure_penalty)
        comps = {"text": text, "fuzzy": fuzzy, "application": app, "inputs": inp, "reliability": rel}
        sem = max(0.0, (semantic or {}).get(c.skill_slug, 0.0)) if semantic is not None else None
        if sem is not None:
            comps["semantic"] = sem
        score = sum((SEMANTIC_WEIGHTS if sem is not None else WEIGHTS)[k] * v for k, v in comps.items())
        if excl:
            score = 0.0
        why = (f"text match {text:.2f}, fuzzy {fuzzy:.2f}, application {'match' if app == 1 else 'unknown' if app == .5 else 'mismatch'}, "
               + (f"embedding similarity {sem:.2f}, " if sem is not None else "") + f"inputs resolvable {inp:.0%}, historical reliability {rel:.2f} from {c.runs} run(s)"
               + (f", failure-memory penalty {c.failure_penalty:.2f}" if c.failure_penalty else ""))
        relevant = text >= MIN_TEXT or fuzzy >= MIN_FUZZY or (sem is not None and sem >= MIN_SEMANTIC)
        results.append(MatchResult(c, score, comps, rel, c.runs, excl, relevant, why if not excl else f"excluded: {excl}",
                                   (missing or {}).get(c.skill_slug, [])))
    results.sort(key=lambda r: (r.excluded is not None, not r.relevant, -r.score))
    return results[:limit]


async def semantic_scores(embedder: EmbeddingProvider, query: str, candidates: list[Candidate]) -> dict[str, float] | None:
    """Cosine similarity between the request and each skill document. Returns None (→ lexical-only matching) on any
    embedder failure: an unavailable model must never block task submission."""
    import math
    try:
        vecs = await embedder.embed([query] + [skill_document(c.skill) for c in candidates])
    except Exception:  # noqa: BLE001 - optional enhancement; degrade to lexical matching
        return None
    q, docs = vecs[0], vecs[1:]
    nq = math.sqrt(sum(x * x for x in q)) or 1.0

    def cos(d: list[float]) -> float:
        nd = math.sqrt(sum(x * x for x in d)) or 1.0
        return sum(a * b for a, b in zip(q, d, strict=False)) / (nq * nd)

    return {c.skill_slug: cos(d) for c, d in zip(candidates, docs, strict=False)}
