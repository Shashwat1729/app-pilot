"""Receipt text -> typed fields, with confidence and consistency checks. Pure functions: no OCR, no network, fully unit-testable.

Rules, in plain terms:
* merchant: the first line that is mostly letters (receipts print the shop name at the top).
* date: the first date in a recognised format; ambiguous numeric dates (03/04/2026) are NOT guessed: flagged for review.
* total: the amount on the line labelled TOTAL / AMOUNT DUE / BALANCE DUE (never SUBTOTAL). If no such line exists, review.
* consistency: if a subtotal and a tax line are present, subtotal + tax must equal the total (to the cent), otherwise review.
* category: keyword rules over the merchant and line items; unknown -> "Other" with low confidence.
"""
from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field
from datetime import date

from apppilot.documents.ocr import OcrLine

MONEY = re.compile(r"(?<![\d.])\$?\s?(\d{1,3}(?:,\d{3})*|\d+)[.,](\d{2})(?!\d)")
ISO = re.compile(r"\b(20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])\b")
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
TEXTUAL = re.compile(r"\b(\d{1,2})\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s*(20\d{2})\b", re.I)
TEXTUAL_US = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d{2})\b", re.I)
NUMERIC = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b")
TOTAL_LABEL = re.compile(r"\b(grand\s*total|total\s*due|amount\s*due|balance\s*due|total)\b", re.I)
SUBTOTAL_LABEL = re.compile(r"\bsub[\s-]*total\b", re.I)
GENERIC_HEADER = re.compile(r"^\W*(welcome|receipt|tax invoice|invoice|thank you|customer copy|merchant copy|duplicate|copy|order)\b", re.I)
NON_USD = re.compile(r"[€£₹¥]|\b(eur|gbp|inr|jpy|cad|aud|chf)\b", re.I)
TAX_LABEL = re.compile(r"\b(tax|vat|gst)\b", re.I)

CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Meals", ("cafe", "coffee", "grind", "bottle", "trattoria", "restaurant", "pizza", "grill", "bar", "diner", "bakery", "latte", "sandwich", "lunch")),
    ("Travel", ("transit", "taxi", "uber", "lyft", "hotel", "inn", "airline", "parking", "shell", "station", "fuel", "rail", "metro", "gas")),
    ("Supplies", ("office", "depot", "staples", "print", "copy", "stationery", "toner", "notebook", "pens")),
]


@dataclass
class Field:
    value: str | float | None
    confidence: float
    note: str = ""


@dataclass
class ReceiptFields:
    merchant: Field
    date: Field
    total: Field
    category: Field
    review_reasons: list[str] = field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        return bool(self.review_reasons)

    def inputs(self) -> dict[str, str]:
        """The values to hand to a skill. Only meaningful when needs_review is False."""
        return {"merchant": str(self.merchant.value), "date": str(self.date.value), "amount": f"{float(self.total.value or 0):.2f}",
                "category": str(self.category.value)}


def rows(lines: list[OcrLine], tol: float = 12.0) -> list[list[OcrLine]]:
    """Join OCR boxes that sit on the same visual row (label on the left, amount on the right).
    A photographed receipt is rarely level: the right column drifts away from the left one by x*tan(angle), so the page's
    tilt (median of the detected text angles) is removed before grouping."""
    tilt = statistics.median(ln.angle for ln in lines) if lines else 0.0
    tilt = tilt if abs(tilt) < math.radians(15) else 0.0
    out: list[list[tuple[float, OcrLine]]] = []
    for yy, ln in sorted(((ln.y - ln.x * math.tan(tilt), ln) for ln in lines), key=lambda p: (p[0], p[1].x)):
        if out and abs(out[-1][0][0] - yy) <= tol:
            out[-1].append((yy, ln))
        else:
            out.append([(yy, ln)])
    return [sorted((ln for _, ln in r), key=lambda x: x.x) for r in out]


def _money(s: str) -> float | None:
    m = MONEY.search(s)
    return float(f"{m.group(1).replace(',', '')}.{m.group(2)}") if m else None


def _parse_date(text: str) -> tuple[str | None, str]:
    try:
        return _parse_date_unchecked(text)
    except ValueError:  # e.g. 2026-02-31 or 31 Feb 2026: a misread digit, not a date
        return None, "impossible calendar date (probably mis-read)"


def _parse_date_unchecked(text: str) -> tuple[str | None, str]:
    text = re.sub(r"(?<=\d)0ct", "Oct", text)  # OCR reads the letter O in "7 Oct" as a zero ("70ct")
    if m := ISO.search(text):
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat(), ""
    if m := TEXTUAL.search(text):
        return date(int(m[3]), MONTHS[m[2][:3].lower()], int(m[1])).isoformat(), ""
    if m := TEXTUAL_US.search(text):
        return date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2])).isoformat(), ""
    if m := NUMERIC.search(text):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y += 2000 if y < 100 else 0
        if a > 12 >= b:
            return date(y, b, a).isoformat(), ""
        if b > 12 >= a:
            return date(y, a, b).isoformat(), ""
        return None, f"ambiguous numeric date '{m[0]}' (day/month order unknown)"
    return None, "no date found"


def categorize(merchant: str, items: str = "") -> tuple[str, float]:
    """The merchant is the strongest signal; line items only break a tie when the merchant name says nothing.
    Whole words only (optionally plural): "Stationers" must not match the keyword "station"."""
    for text, conf in ((merchant, 0.9), (items, 0.6)):
        tokens = set(re.findall(r"[a-z]+", text.lower()))
        for cat, words in CATEGORY_RULES:
            if any(w in tokens or w + "s" in tokens for w in words):
                return cat, conf
    return "Other", 0.4


def parse(lines: list[OcrLine], *, min_confidence: float = 0.80) -> ReceiptFields:
    rs = rows(lines)
    texts = [" ".join(x.text for x in r) for r in rs]
    reasons: list[str] = []

    merchant = Field(None, 0.0)
    for r, t in zip(rs, texts, strict=True):
        letters = sum(c.isalpha() for c in t)
        if letters >= 3 and letters / max(len(t.replace(" ", "")), 1) > 0.6 and not GENERIC_HEADER.match(t):
            merchant = Field(" ".join(w.capitalize() for w in t.split()) if t.isupper() else t.strip(), min(x.confidence for x in r))
            break
    if merchant.value is None:
        reasons.append("no merchant name found")

    dval, dnote = None, "no date found"
    for t in texts:
        dval, dnote = _parse_date(t)
        if dval or "ambiguous" in dnote or "impossible" in dnote:
            break
    dconf = min((x.confidence for r in rs for x in r if re.search(r"\d{4}|\d{1,2}[/.-]\d{1,2}", x.text)), default=0.0)
    date_f = Field(dval, dconf, dnote)
    if dval is None:
        reasons.append(dnote)

    total = sub = tax = None
    tconf = 0.0
    for r, t in zip(rs, texts, strict=True):
        amt = _money(t)
        if amt is None:
            continue
        if SUBTOTAL_LABEL.search(t):
            sub = amt
        elif TAX_LABEL.search(t):
            tax = amt
        elif TOTAL_LABEL.search(t):
            total, tconf = amt, min(x.confidence for x in r)
    seen = [a for t in texts if (a := _money(t)) is not None]
    if any(NON_USD.search(t) for t in texts):
        reasons.append("receipt shows a non-USD currency; the form takes dollars")
    if total is None:
        reasons.append("no TOTAL line found")
    elif total <= 0:
        reasons.append(f"total {total:.2f} is not a positive amount")
    elif seen and total + 0.005 < max(seen):
        reasons.append(f"total {total:.2f} is smaller than another amount on the receipt ({max(seen):.2f}); probably mis-read")
    elif sub is not None and tax is not None and abs(sub + tax - total) > 0.011:
        reasons.append(f"subtotal {sub:.2f} + tax {tax:.2f} does not equal total {total:.2f}")
    total_f = Field(total, tconf)

    items = " ".join(texts[1:6])
    cat, cconf = categorize(str(merchant.value or ""), items)
    cat_f = Field(cat, cconf, "keyword rule")

    for name, f in (("merchant", merchant), ("date", date_f), ("total", total_f)):
        if f.value is not None and f.confidence < min_confidence:
            reasons.append(f"low OCR confidence on {name} ({f.confidence:.2f} < {min_confidence:.2f})")
    return ReceiptFields(merchant, date_f, total_f, cat_f, reasons)
