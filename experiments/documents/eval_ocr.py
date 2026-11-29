"""Scores the local OCR + parser against the known truth of the synthetic receipts. No network, no credits.
Run: backend/.venv/Scripts/python.exe experiments/documents/eval_ocr.py   (needs `uv sync --extra ocr`)
Reports per-field exact accuracy, whitespace-insensitive merchant accuracy, and whether the deliberately ambiguous receipt was routed to review."""
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "backend"))
from apppilot.documents.ocr import RapidOcrEngine
from apppilot.documents.receipt import parse

truth = json.loads((HERE / "receipts/truth.json").read_text(encoding="utf-8"))
eng = RapidOcrEngine()
n = {"merchant_exact": 0, "merchant_norm": 0, "date": 0, "total": 0, "category": 0, "review_correct": 0, "all_fields_auto": 0}
rows, t0 = [], time.perf_counter()
for t in truth:
    f = parse(eng.read(HERE / "receipts" / t["file"]))
    m_ex = f.merchant.value == t["merchant"]
    m_no = str(f.merchant.value).replace(" ", "").lower() == t["merchant"].replace(" ", "").lower()
    d, tt, c = f.date.value == t["date"], f.total.value == t["total"], f.category.value == t["category"]
    rev_ok = f.needs_review == t["expected_review"]
    n["merchant_exact"] += m_ex
    n["merchant_norm"] += m_no
    n["date"] += d
    n["total"] += tt
    n["category"] += c
    n["review_correct"] += rev_ok
    n["all_fields_auto"] += (m_ex and d and tt and c and not f.needs_review) if not t["expected_review"] else 0
    rows.append({"file": t["file"], "merchant": [f.merchant.value, t["merchant"]], "date": [f.date.value, t["date"]], "total": [f.total.value, t["total"]],
                 "category": [f.category.value, t["category"]], "needs_review": f.needs_review, "expected_review": t["expected_review"], "reasons": f.review_reasons})
out = {"n": len(truth), "seconds_total": round(time.perf_counter() - t0, 1), "engine": eng.name, **n, "rows": rows}
(HERE / "results").mkdir(exist_ok=True)
(HERE / "results/ocr_eval.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
print({k: v for k, v in out.items() if k != "rows"})
for r in rows:
    if r["needs_review"] or r["merchant"][0] != r["merchant"][1] or r["date"][0] != r["date"][1] or r["total"][0] != r["total"][1] or r["category"][0] != r["category"][1]:
        print(r)
