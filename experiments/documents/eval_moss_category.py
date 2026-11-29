"""Live (costs a few cents of Moss credits): does Moss Inference help categorise merchants the keyword rules do not know?
Compares rules-only vs rules + Moss on merchants chosen so that NO keyword rule matches. Truth labels were written by hand before the run.
Run: backend/.venv/Scripts/python.exe experiments/documents/eval_moss_category.py --yes-spend-credits   -> results/moss_category_eval.json"""
import asyncio
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "backend"))
sys.path.insert(0, str(HERE.parent.parent / "scripts"))
from apppilot.documents.categorize_llm import suggest_category
from apppilot.documents.receipt import categorize
from apppilot.inference.moss import MossInferenceProvider
from apppilot.providers.moss_http import MossHttp
from moss_live_concurrency import load_env

TRUTH = [("Sakura Sushi House", "Meals"), ("Greyhound Bus Lines", "Travel"), ("Craft Corner Art Supplies", "Supplies"), ("Taco Libre", "Meals"),
         ("Avis Car Rental", "Travel"), ("BuildRight Hardware", "Supplies"), ("Joe's Burger Shack", "Meals"), ("Delta Air", "Travel"),
         ("Sweet Crumbs Patisserie", "Meals"), ("Amtrak", "Travel"), ("Walgreens", "Other"), ("Dr. Patel Dental Clinic", "Other"),
         ("Netflix", "Other"), ("Chipotle Mexican Kitchen", "Meals"), ("Zipcar", "Travel"), ("Blue Lagoon Spa", "Other"),
         ("Pho 79 Noodle House", "Meals"), ("PaperPlus Stationers", "Supplies"), ("Lufthansa", "Travel"), ("Kumon Learning Centre", "Other")]


async def main() -> None:
    if "--yes-spend-credits" not in sys.argv:
        raise SystemExit("Refusing: makes billable Moss calls. Re-run with --yes-spend-credits.")
    load_env()
    pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
    http = MossHttp(pid, key)
    prov = MossInferenceProvider(http, max_output_tokens=60)
    rows, rules_ok, moss_ok = [], 0, 0
    for name, truth in TRUTH:
        rule, conf = categorize(name)
        moss = await suggest_category(prov, name)
        final = moss if conf < 0.5 and moss else rule
        rules_ok += rule == truth
        moss_ok += final == truth
        rows.append({"merchant": name, "truth": truth, "rules": rule, "rules_confidence": conf, "moss": moss, "final": final})
    out = {"n": len(TRUTH), "rules_only_correct": rules_ok, "rules_plus_moss_correct": moss_ok, "moss_http_calls": len(http.calls),
           "wrong": [r for r in rows if r["final"] != r["truth"]], "rows": rows}
    text = json.dumps(out, indent=1).replace(key, "***").replace(pid, "***")
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results/moss_category_eval.json").write_text(text, encoding="utf-8")
    print({k: v for k, v in out.items() if k != "rows"})
    await http.aclose()


asyncio.run(main())
