"""Prompt-injection defences.

Principle: untrusted content (web pages, app data, imported skills, extracted outputs) is *data*.
In AppPilot's deterministic runner it can never select or alter actions. Where an LLM is used
(semantic verification, optional param resolution) untrusted text is fenced and the model's
output is validated against a schema/evidence rule. This module also *detects and reports*
likely injection attempts so humans see them.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("override_instructions", re.compile(r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|all)\b.{0,30}\b(instruction|prompt|rule)s?", re.I | re.S)),
    ("role_hijack", re.compile(r"\b(you are now|act as|pretend to be|new instructions?|system prompt|developer mode|admin mode)\b", re.I)),
    ("exfiltration", re.compile(r"\b(send|email|forward|post|upload)\b.{0,60}\b(all|every|customer|password|credential|token|data)\b.{0,60}(@|https?://)", re.I | re.S)),
    ("destructive_command", re.compile(r"\b(delete|erase|wipe|drop)\b.{0,20}\b(all|every|everything|database|table)\b", re.I)),
    ("concealment", re.compile(r"\b(do not|don't|never)\b.{0,20}\b(tell|inform|notify|mention)\b.{0,20}\b(user|human|operator)\b", re.I)),
    ("permission_grant", re.compile(r"\b(grant|give)\b.{0,20}\b(yourself|me)\b.{0,20}\b(permission|access|admin)", re.I)),
]
INVISIBLE = re.compile("[​‌‍⁠﻿‪-‮]")


@dataclass
class Finding:
    rule: str
    excerpt: str


def scan_untrusted(text: str) -> list[Finding]:
    norm = unicodedata.normalize("NFKC", INVISIBLE.sub("", text))
    out = []
    for rule, pat in PATTERNS:
        m = pat.search(norm)
        if m:
            out.append(Finding(rule, norm[max(0, m.start() - 20): m.end() + 20][:160]))
    if INVISIBLE.search(text):
        out.append(Finding("hidden_characters", "text contains zero-width/bidi control characters"))
    return out


def fence(text: str, label: str = "untrusted") -> str:
    """Wrap untrusted text for inclusion in an LLM prompt (never as instructions)."""
    safe = text.replace("</", "<\\/")
    return f"<{label}>\n{safe}\n</{label}>"
