"""Captures real UI screenshots into docs/screenshots (needs `npm run build` done). Run: cd backend && uv run python ../scripts/screenshots.py"""
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parent.parent
out = root / "docs" / "screenshots"
out.mkdir(parents=True, exist_ok=True)
tmp = Path(tempfile.mkdtemp())
env = {**__import__("os").environ, "DATABASE_URL": f"sqlite+aiosqlite:///{(tmp / 's.sqlite').as_posix()}", "DATA_DIR": str(tmp / "data"),
       # Moss off and credentials blanked (these win over .env): taking screenshots must never spend credits.
       "MOSS_PROJECT_ID": "", "MOSS_PROJECT_KEY": "", "MOSS_INFERENCE_ENABLED": "false", "MOSS_ROUTING_ENABLED": "false",
       "MOSS_TASKS_ENABLED": "false", "MOSS_RETRIEVAL_ENABLED": "false"}
def require_free_ports(*ports: int) -> None:
    """Never use a server somebody else left running: it ignores this script's database and Moss settings."""
    for port in ports:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                raise SystemExit(f"port {port} is already in use")


require_free_ports(8000, 3000)
npm = "npm.cmd" if sys.platform == "win32" else "npm"
api = subprocess.Popen([sys.executable, "-m", "uvicorn", "apppilot.api.app:create_app", "--factory", "--port", "8000"], cwd=root / "backend", env=env)
web = subprocess.Popen([npm, "run", "start"], cwd=root / "frontend")
try:
    for _ in range(120):
        try:
            if httpx.get("http://127.0.0.1:8000/health").status_code == 200 and httpx.get("http://127.0.0.1:3000").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("servers did not start")
    c = httpx.Client(base_url="http://127.0.0.1:8000/api/v1", timeout=300)
    c.post("/demo/bootstrap")
    tid = c.post("/tasks", json={"request": 'Process the enquiry for Mei Chen, category Sales, status Resolved, with the note "Sent pricing deck"'}).json()["id"]
    while c.get(f"/tasks/{tid}").json()["state"] not in {"COMPLETED", "FAILED", "VERIFICATION_FAILED", "NEEDS_INTERVENTION"}:
        time.sleep(0.5)
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1280, "height": 800})
        for name, url in [("home", "/"), ("assistant", f"/assistant?task={tid}"), ("skills", "/skills?skill=process-enquiry"), ("learn", "/learn"),
                          ("executions", f"/executions?task={tid}"), ("applications", "/applications"), ("analytics", "/analytics"), ("discover", "/discover"), ("settings", "/settings")]:
            pg.goto("http://127.0.0.1:3000" + url)
            pg.wait_for_timeout(1500)
            pg.screenshot(path=str(out / f"{name}.png"), full_page=True)
            print("saved", name)
        b.close()
finally:
    for p in (api, web):  # npm spawns children; kill the whole tree
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else:
            p.terminate()
