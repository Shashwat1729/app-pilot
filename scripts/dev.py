"""Starts backend (8000) and frontend (3000) together. Ctrl+C stops both.
Usage (from repo root):  python scripts/dev.py [--prod]   (--prod runs the built frontend; run `npm run build` first)"""
import subprocess
import sys
import time
from pathlib import Path

root = Path(__file__).resolve().parent.parent
npm = "npm.cmd" if sys.platform == "win32" else "npm"
procs = [
    subprocess.Popen(["uv", "run", "python", "-m", "uvicorn", "apppilot.api.app:create_app", "--factory", "--port", "8000"], cwd=root / "backend"),
    subprocess.Popen([npm, "run", "start" if "--prod" in sys.argv else "dev"], cwd=root / "frontend"),
]
try:
    while all(p.poll() is None for p in procs):
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    for p in procs:
        if p.poll() is None:
            p.terminate()
print("stopped")
