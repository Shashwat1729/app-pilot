"""Lists licenses of installed Python deps (run inside the backend venv): uv run python ../scripts/licenses.py"""
from collections import Counter
from importlib.metadata import distributions

rows = []
for d in distributions():
    md = d.metadata
    lic = (md.get("License-Expression") or "").strip()
    if not lic:
        cls = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
        lic = "; ".join(cls) or (md.get("License") or "").strip().splitlines()[0][:60] if (md.get("License") or "").strip() else "; ".join(cls)
    rows.append((md["Name"], lic or "UNKNOWN"))
for n, lc in sorted(rows, key=lambda r: r[0].lower()):
    print(f"{n}\t{lc}")
print("\nSUMMARY", dict(Counter(lc for _, lc in rows)))
