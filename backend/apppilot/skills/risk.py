"""Risk classification for actions (lives in skills/ so validation can enforce a risk floor). Conservative: unknown mutating clicks default to MEDIUM."""
from __future__ import annotations

import re

from apppilot.skills.spec import READ_ONLY_ACTIONS, Action, Risk

HIGH_RE = re.compile(
    r"\b(delete|remove|destroy|erase|purge|send|reply|email|message|post|publish|pay|purchase|buy|checkout|"
    r"order|transfer|withdraw|submit application|confirm|revoke|disable|deactivate|reset password|"
    r"change password|security|permission|share|invite|unsubscribe|cancel subscription|payment|close account|terminate|discard|wipe|drop|archive)\b", re.I)
# test_id / css are machine names ('btnDelete', 'sendBtn'), so they are matched as substrings (no word boundaries) against a deliberately
# narrower vocabulary than HIGH_RE: 'order' or 'post' inside 'border' / 'postcode' must not make harmless controls HIGH.
DESTRUCTIVE_ID_RE = re.compile(r"(delete|remove|destroy|erase|purge|wipe|send|reply|email|publish|pay(?!load)|purchase|checkout|transfer|withdraw|revoke|deactivate|terminate|unsubscribe|disable)", re.I)
IRREVERSIBLE_RE = re.compile(r"\b(delete|remove|destroy|erase|purge|send|reply|email|pay|purchase|buy|checkout|transfer|withdraw|publish|post)\b", re.I)
MEDIUM_RE = re.compile(r"\b(save|update|create|add|submit|apply|edit|change|set|mark|assign|upload|approve)\b", re.I)


def id_floor(action: Action, ids: str) -> tuple[Risk, bool]:
    """Risk floor implied by machine-readable descriptors (test_id / css). Every match here is treated as irreversible-capable."""
    if action not in {Action.CLICK, Action.PRESS} or not DESTRUCTIVE_ID_RE.search(ids or ""):  # fill/select only stage values; the submit click is what commits
        return Risk.LOW, False
    return Risk.HIGH, True


def classify(action: Action, name: str | None, *, input_type: str | None = None) -> tuple[Risk, bool]:
    """Return (risk, irreversible)."""
    if action in READ_ONLY_ACTIONS:
        return Risk.LOW, False
    text = name or ""
    if action in {Action.CLICK, Action.PRESS}:
        if HIGH_RE.search(text):
            return Risk.HIGH, bool(IRREVERSIBLE_RE.search(text))
        if MEDIUM_RE.search(text) or input_type in {"submit"}:
            return Risk.MEDIUM, False
        if action == Action.PRESS:
            return Risk.MEDIUM, False
        return Risk.LOW, False  # navigation-like click (links, tabs, rows)
    # fill/select only stage values; they commit on a submit click, which is classified separately
    return Risk.LOW, False
