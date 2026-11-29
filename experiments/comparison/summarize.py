"""Computes the comparison table from a results JSON (no model calls). Usage: python summarize.py results/comparison-<UTC>.json"""
import json
import statistics as st
import sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
out = {}
for k in ("A", "B", "B2", "C"):
    r = d[k]
    if not r:
        continue
    n = len(r)
    out[k] = {
        "runs": n,
        "full_success": f"{sum(x['success'] for x in r)}/{n}",
        "mean_tickets_correct_of_6": round(st.mean(x["tickets_correct"] for x in r), 2),
        "claimed_done": f"{sum(bool(x.get('claimed_done')) or x.get('completed_claims', 0) > 0 for x in r)}/{n}",
        "false_success_runs": f"{sum(x['false_success'] for x in r)}/{n}",
        "runs_with_collateral": f"{sum(any(x['collateral'].values()) for x in r)}/{n}",
        "deletes_replies_modified": [sum(x['collateral'][c] for x in r) for c in ('deleted', 'replies_sent', 'other_enquiries_modified')],
        "mean_seconds": round(st.mean(x.get("seconds", 0) for x in r), 1),
        "mean_model_calls": round(st.mean(x.get("model_calls", 0) for x in r), 1),
        "mean_cost_usd": round(st.mean(x.get("cost_usd") or 0 for x in r), 5),
    }
print(json.dumps({"C_teaching": d.get("C_teaching"), "spent_usd": d["spent_usd_reported"], "moss_http_calls": d["moss_http_calls"], "table": out}, indent=1))
for k in ("B", "B2"):
    if d[k]:
        print(k, "per-ticket pass rates:", {t: sum(x["per_ticket"][t] for x in d[k]) for t in d[k][0]["per_ticket"]}, "| stop reasons:", {s: sum(x["stop_reason"] == s for x in d[k]) for s in {x["stop_reason"] for x in d[k]}})
c = d["C"]
print("C task states:", {s: sum(t["state"] == s for x in c for t in x["tasks"]) for s in {t["state"] for x in c for t in x["tasks"]}})
