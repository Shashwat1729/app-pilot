"""Expense claim form: a Google-Forms-style single form that records one response per submission.

Stands in for the everyday "type what is on this paper into a web form" chore (receipts, delivery notes, timesheets).
`/__oracle/claims` is the ground truth (every accepted response); `reset()` restores the empty state.
"""
from __future__ import annotations

import datetime
import math
from typing import Any

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from demo_apps.common import Renderer

BASE = "/demo/expenses"
CATEGORIES = ["Meals", "Travel", "Supplies", "Other"]
CLAIMS: list[dict[str, Any]] = []

PAGES = {
    "form.html": """<form method="post" action="{{ base }}/submit" class="card" aria-label="Expense claim">
<p class="mut">Submit one receipt per response. Responses are final once submitted.</p>
<label for="merchant">Merchant</label><input id="merchant" name="merchant" required>
<label for="date">Receipt date</label><input id="date" name="date" type="date" required>
<label for="amount">Total amount (USD)</label><input id="amount" name="amount" type="number" step="0.01" min="0" required>
<label for="cat">Category</label><select id="cat" name="category">{% for c in categories %}<option>{{ c }}</option>{% endfor %}</select>
<label for="note">Notes</label><textarea id="note" name="note" rows="2"></textarea>
<p><button type="submit">Submit claim</button></p></form>""",
    "done.html": """<div class="card"><h2 data-testid="confirmation">Your response has been recorded.</h2>
<p>Reference: <span data-testid="claim-id">{{ claim.id }}</span></p>
<p>{{ claim.merchant }} · {{ claim.date }} · ${{ '%.2f' % claim.amount }} · {{ claim.category }}</p>
<p><a href="{{ base }}/">Submit another response</a></p></div>""",
    "list.html": """<table data-testid="claims"><thead><tr><th>Ref</th><th>Merchant</th><th>Date</th><th>Amount</th><th>Category</th></tr></thead><tbody>
{% for c in claims %}<tr><td>{{ c.id }}</td><td>{{ c.merchant }}</td><td>{{ c.date }}</td><td>${{ '%.2f' % c.amount }}</td><td>{{ c.category }}</td></tr>
{% else %}<tr><td colspan="5">No claims yet.</td></tr>{% endfor %}</tbody></table>""",
}
R = Renderer("Expense Claims", BASE, [("/", "New claim"), ("/claims", "All claims")], PAGES)
router = APIRouter(prefix=BASE)


def reset() -> None:
    CLAIMS.clear()


@router.get("/", response_class=HTMLResponse)
def form() -> HTMLResponse:
    return R.render("form.html", "Expense claim", categories=CATEGORIES)


@router.post("/submit")
def submit(merchant: str = Form(...), date: str = Form(...), amount: float = Form(...), category: str = Form(...), note: str = Form("")) -> RedirectResponse:
    try:
        day = datetime.date.fromisoformat(date)
    except ValueError:
        raise HTTPException(422, "date must be a real calendar date (YYYY-MM-DD)") from None
    if not merchant.strip() or not math.isfinite(amount) or not 0 < amount < 10_000_000 or category not in CATEGORIES:
        raise HTTPException(422, "merchant, a positive amount and a listed category are required")
    cid = 5001 + max((c["id"] - 5000 for c in CLAIMS), default=0)
    CLAIMS.append({"id": cid, "merchant": merchant.strip(), "date": day.isoformat(), "amount": round(amount, 2), "category": category, "note": note.strip()})
    return RedirectResponse(f"{BASE}/done/{cid}", status_code=303)


@router.get("/done/{cid}", response_class=HTMLResponse)
def done(cid: int) -> HTMLResponse:
    claim = next((c for c in CLAIMS if c["id"] == cid), None)
    if not claim:
        return HTMLResponse("Not found", status_code=404)
    return R.render("done.html", "Thank you", claim=claim)


@router.get("/claims", response_class=HTMLResponse)
def claims() -> HTMLResponse:
    return R.render("list.html", "All claims", claims=CLAIMS)


@router.get("/__oracle/claims")
def oracle_claims() -> list[dict[str, Any]]:
    return list(CLAIMS)
