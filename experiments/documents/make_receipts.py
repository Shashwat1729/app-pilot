"""Deterministic synthetic receipt photos with known ground truth, for testing the document-to-form pipeline.
Rendered from HTML with Chromium (slight rotation, blur and paper texture so they are not pixel-perfect scans).
Usage: python experiments/documents/make_receipts.py [N]   ->  experiments/documents/receipts/receipt-XX.png + truth.json
Synthetic, not real receipts: results on them say nothing about real-world OCR accuracy."""
import json
import random
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent / "receipts"
MERCHANTS = [("Blue Bottle Cafe", "Meals"), ("Metro Transit", "Travel"), ("Office Depot", "Supplies"), ("Hilton Garden Inn", "Travel"),
             ("Corner Pharmacy", "Other"), ("City Parking", "Travel"), ("Staples", "Supplies"), ("Luigi's Trattoria", "Meals"),
             ("Shell Station", "Travel"), ("Daily Grind Coffee", "Meals"), ("Print & Copy Hub", "Supplies"), ("Green Leaf Market", "Other")]
ITEMS = {"Meals": ["Latte", "Sandwich", "Lunch special", "Pasta", "Espresso", "Water"],
         "Travel": ["Day pass", "Parking 2h", "Taxi", "Room 1 night", "Fuel 20L", "Ticket"],
         "Supplies": ["Notebook", "Pens (10)", "Toner", "USB cable", "Stapler", "Paper A4"],
         "Other": ["Vitamins", "Bandages", "Soap", "Batteries", "Tea box", "Greeting card"]}
MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def make(n: int, seed: int = 7, out: Path = OUT) -> list[dict]:
    rnd = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    truth = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        for i in range(n):
            name, cat = MERCHANTS[i % len(MERCHANTS)]
            lines = [(rnd.choice(ITEMS[cat]), round(rnd.uniform(2.5, 48), 2)) for _ in range(rnd.randint(2, 4))]
            sub = round(sum(x for _, x in lines), 2)
            tax = round(sub * 0.08, 2)
            total = round(sub + tax, 2)
            mo, dd = rnd.randint(1, 11), rnd.randint(1, 28)
            date = f"2026-{mo:02d}-{dd:02d}"
            style = i % 4  # 0 ISO, 1 "14 Sep 2026", 2 "09/14/2026" (month first, day > 12 so unambiguous), 3 ISO
            review = False
            if style == 2 and dd <= 12:
                dd = 13 + dd
                date = f"2026-{mo:02d}-{dd:02d}"
            shown = {0: date, 1: f"{dd} {MONTH[mo - 1]} 2026", 2: f"{mo:02d}/{dd:02d}/2026", 3: date}[style]
            if i == len(MERCHANTS) - 1:  # one deliberately ambiguous receipt: 03/04/2026 could be 3 April or 4 March; the right behaviour is to ask a human
                mo, dd, shown, review = 4, 3, "03/04/2026", True
                date = "2026-04-03"
            rows = "".join(f"<tr><td>{d}</td><td style='text-align:right'>{x:.2f}</td></tr>" for d, x in lines)
            tilt = rnd.uniform(-3.0, 3.0)
            html = f"""<body style="margin:0;background:#d9d6cf;width:520px;height:620px;display:flex;justify-content:center;align-items:center">
<div style="width:330px;background:#fbfaf6;padding:22px 20px;font-family:'Courier New',monospace;font-size:15px;color:#222;transform:rotate({tilt:.2f}deg);
box-shadow:2px 3px 8px rgba(0,0,0,.35);filter:blur({0.35 if i % 3 else 0.8}px)">
<div style="text-align:center;font-weight:bold;font-size:18px">{name.upper()}</div><div style="text-align:center;font-size:12px">Thank you for your visit</div>
<div style="margin:10px 0;border-top:1px dashed #555"></div><div>Date: {shown}</div><table style="width:100%;margin-top:6px">{rows}</table>
<div style="margin:8px 0;border-top:1px dashed #555"></div>
<table style="width:100%"><tr><td>Subtotal</td><td style="text-align:right">{sub:.2f}</td></tr><tr><td>Tax 8%</td><td style="text-align:right">{tax:.2f}</td></tr>
<tr style="font-weight:bold;font-size:17px"><td>TOTAL</td><td style="text-align:right">${total:.2f}</td></tr></table>
<div style="text-align:center;margin-top:12px;font-size:11px">Card ****{rnd.randint(1000, 9999)}</div></div></body>"""
            pg = b.new_page(viewport={"width": 520, "height": 620})
            pg.set_content(html)
            f = out / f"receipt-{i + 1:02d}.png"
            pg.screenshot(path=str(f))
            pg.close()
            truth.append({"file": f.name, "merchant": name, "date": date, "total": total, "category": cat, "expected_review": review})
        b.close()
    (out / "truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return truth


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 7
    dest = Path(sys.argv[3]) if len(sys.argv) > 3 else OUT
    t = make(n, seed, dest)
    print(len(t), "receipts written to", dest)
