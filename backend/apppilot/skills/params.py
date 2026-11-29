"""Deterministic parameter resolution from a natural-language request.

Order of precedence: user-provided value → explicit `name=value`/`name: value` → a model router's suggestion → enum option
mention → quoted strings → name-like phrases after prepositions → numbers/dates. When the request names exactly one enum
option and the router suggests another, neither is used: the user is asked. Anything unresolved and required is reported
as missing so the orchestrator can ask the user (never guess risky values).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from apppilot.skills.spec import InputSpec, Skill

QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”|\'([^\']{2,})\'')
NAME_AFTER = re.compile(r"\b(?:for|of|from|about|named|called|customer|client|contact|user|person|by)\s+((?:[A-Z][\w'\-]+)(?:\s+[A-Z][\w'\-]+){0,3})")
NOTE_AFTER = re.compile(r"\b(?:note|comment|saying|message|summary|with the note|noting)\s*[:\-]?\s+(?:that\s+)?(.+)$", re.I)
# A number standing on its own: not the digits of an identifier ("T-45", "INV-104", "x2"), and "-" is a minus sign only
# when it does not join two things ("3-5").
NUMBER = re.compile(r"(?:(?<![\w-])-)?(?<![\w.])(?<![A-Za-z_]-)\d+(?:\.\d+)?")
DATE_LIKE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
NOTE_HINT = re.compile(r"(note|comment|message|summary|description|reason|text)", re.I)


@dataclass
class Resolution:
    values: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    needs_confirmation: list[str] = field(default_factory=list)


def _explicit(request: str, spec: InputSpec) -> str | None:
    names = [spec.name, spec.name.replace("_", " "), *spec.aliases]
    for n in names:
        m = re.search(rf'\b{re.escape(n)}\s*(?:=|:)\s*(?:"([^"]+)"|([^\s,;]+(?:\s+[A-Z][\w\-]+)*))', request, re.I)
        if m:
            return (m.group(1) or m.group(2)).strip()
    return None


def _mentioned(request: str, spec: InputSpec) -> set[str]:
    """The options the request names. A shorter option inside a longer one ("Resolved" in "Not Resolved") is not a
    second mention."""
    assert spec.enum
    low = request.lower()
    found: set[str] = set()
    for opt in sorted(spec.enum, key=len, reverse=True):
        low, n = re.subn(rf"\b{re.escape(opt.lower())}\b", " ", low)
        if n:
            found.add(opt)
    return found


def _conflicts(request: str, spec: InputSpec, suggestion: Any) -> bool:
    """True when the request names fixed options and the suggestion is none of them."""
    named = _mentioned(request, spec) if spec.enum else set()
    return bool(named) and str(suggestion).lower() not in {o.lower() for o in named}


def _enum(request: str, spec: InputSpec) -> str | None:
    assert spec.enum
    best: tuple[int, str] | None = None
    low = request.lower()
    for opt in spec.enum:
        m = re.search(rf"\b{re.escape(opt.lower())}\b", low)
        if m and (best is None or len(opt) > best[0]):
            best = (len(opt), opt)
    return best[1] if best else None


def _same_number(text: str, value: Any) -> bool:
    try:
        return float(text) == float(value)
    except (TypeError, ValueError):
        return False


def parse_date(text: str, today: date) -> str | None:
    low = text.lower()
    if "yesterday" in low:
        return str(today - timedelta(days=1))
    if "today" in low:
        return str(today)
    m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    return m.group(1) if m else None


def resolve(skill: Skill, request: str, *, today: date | None = None, provided: dict[str, Any] | None = None,
            suggested: dict[str, Any] | None = None) -> Resolution:
    """`provided` comes from the user and wins. `suggested` comes from a model router and yields to `name=value`
    text; for an enum it is not used when it contradicts the single option the request names."""
    res = Resolution()
    today = today or date.today()
    provided = provided or {}
    suggested = suggested or {}
    quoted = [next(g for g in m.groups() if g) for m in QUOTED.finditer(request)]
    qi = 0
    used_quotes: set[str] = set()
    text_wo_quotes = QUOTED.sub(" ", request)
    # Bare numbers a numeric input may take: parts of a date are not amounts, and one mention cannot fill two inputs.
    numbers = NUMBER.findall(DATE_LIKE.sub(" ", text_wo_quotes))

    for spec in skill.inputs:
        v: Any = None
        src = ""
        if spec.name in provided and provided[spec.name] not in (None, ""):
            v, src = provided[spec.name], "provided"
        elif (e := _explicit(request, spec)) is not None:
            v, src = e, "explicit"
        elif spec.name in suggested and spec.type == "enum" and _conflicts(text_wo_quotes, spec, suggested[spec.name]):
            # "close the open ticket": the named word may only describe the record, and the router may be wrong. Do not guess.
            res.needs_confirmation.append(spec.name)
            res.missing.append(spec.name)
            continue
        elif spec.name in suggested and suggested[spec.name] not in (None, ""):
            v, src = suggested[spec.name], "moss_router"
        elif spec.type == "enum" and spec.enum and (o := _enum(text_wo_quotes, spec)):
            v, src = o, "option_mention"
        elif spec.type == "date" and (d := parse_date(request, today)):
            v, src = d, "date_phrase"
        elif spec.type in {"integer", "number"} and numbers:
            v, src = (int(float(numbers[0])) if spec.type == "integer" else float(numbers[0])), "number"
        elif spec.type == "string" and not spec.sensitive:
            if NOTE_HINT.search(spec.name + " " + spec.description):
                m2 = NOTE_AFTER.search(text_wo_quotes) if not quoted else None
                if quoted and qi < len(quoted):
                    v, src = quoted[qi], "quoted"
                    qi += 1
                elif m2:
                    v, src = m2.group(1).strip(" .\"'"), "after_keyword"
            else:
                demo = (spec.derived_from_demo or "")
                nameish = bool(re.fullmatch(r"[A-Z][\w'\-]+(?:\s+[A-Z][\w'\-]+){0,3}", demo))
                m3 = NAME_AFTER.search(text_wo_quotes) if nameish or not demo else None
                if m3:
                    v, src = m3.group(1).strip(), "name_phrase"
                elif quoted and qi < len(quoted):
                    v, src = quoted[qi], "quoted"
                    qi += 1
        if v is None and spec.default is not None:
            v, src = spec.default, "default"
        if v is None:
            if spec.required:
                res.missing.append(spec.name)
            continue
        if spec.type == "enum" and spec.enum:
            match = next((o for o in spec.enum if o.lower() == str(v).lower()), None)
            if match is None:
                res.needs_confirmation.append(spec.name)
                res.missing.append(spec.name)
                continue
            v = match
        if spec.pattern and not re.fullmatch(spec.pattern, str(v)):
            res.needs_confirmation.append(spec.name)
            res.missing.append(spec.name)
            continue
        if spec.type in {"integer", "number"}:
            used = next((n for n in numbers if _same_number(n, v)), None)
            if used is not None:
                numbers.remove(used)
        res.values[spec.name] = v
        res.sources[spec.name] = src
        used_quotes.add(str(v))
    return res
