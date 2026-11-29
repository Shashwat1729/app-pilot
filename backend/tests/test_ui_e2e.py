"""Drives the real Next.js UI in Chromium against the real backend (ports 8000/3000, frontend must be built)."""
from __future__ import annotations

import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect, sync_playwright

FRONT = Path(__file__).resolve().parents[2] / "frontend"
pytestmark = pytest.mark.browser


def _free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


# Its own limit: single steps may wait 120 s, and the thread-based timeout kills pytest before `next start` can be stopped.
@pytest.mark.timeout(300)
@pytest.mark.skipif(not (FRONT / ".next").exists() or not shutil.which("npm") or not _free(3000) or not _free(8000),
                    reason="needs built frontend and free ports 3000/8000")
def test_ui_flagship(tmp_path):
    import threading

    import uvicorn

    from apppilot.api.app import create_app
    from apppilot.core.config import Settings
    st = Settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'ui.sqlite').as_posix()}", data_dir=tmp_path / "data", app_env="test",
                  public_base_url="http://127.0.0.1:8000", browser_headless=True, _env_file=None)
    server = uvicorn.Server(uvicorn.Config(create_app(st), host="127.0.0.1", port=8000, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    while not server.started:
        time.sleep(0.05)
    npm = shutil.which("npm") or "npm"
    web = subprocess.Popen([npm, "run", "start", "--", "-p", "3000"], cwd=FRONT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=True)
    try:
        for _ in range(100):
            try:
                if httpx.get("http://127.0.0.1:3000", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            pg = b.new_page()
            errors: list[str] = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto("http://127.0.0.1:3000/")
            expect(pg.get_by_text("System")).to_be_visible()
            pg.get_by_role("button", name="Load demo skill").click()
            expect(pg.get_by_role("status")).to_contain_text("activated", timeout=120_000)
            pg.goto("http://127.0.0.1:3000/skills")
            expect(pg.get_by_text("Process customer enquiry")).to_be_visible(timeout=15_000)
            pg.goto("http://127.0.0.1:3000/assistant")
            pg.get_by_label("Task request").fill('Process the enquiry for Mei Chen, category Sales, status Resolved, with the note "Sent pricing deck"')
            pg.get_by_role("button", name="Why this skill? (preview)").click()
            expect(pg.get_by_text("process-enquiry").first).to_be_visible(timeout=15_000)
            pg.get_by_role("button", name="Run", exact=True).click()
            expect(pg.get_by_text("Independently verified.")).to_be_visible(timeout=120_000)
            pg.goto("http://127.0.0.1:3000/executions")
            expect(pg.get_by_text("Mei Chen").first).to_be_visible(timeout=15_000)
            for route in ("analytics", "applications", "learn", "discover", "settings"):
                pg.goto(f"http://127.0.0.1:3000/{route}")
                expect(pg.locator("h1")).to_be_visible(timeout=15_000)
            b.close()
        assert not errors, errors
        truth = httpx.get("http://127.0.0.1:8000/demo/crm/__oracle/enquiries", params={"customer": "Mei Chen"}).json()[0]
        assert (truth["category"], truth["status"], truth["notes"]) == ("Sales", "Resolved", ["Sent pricing deck"])
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(web.pid)], capture_output=True)
        server.should_exit = True
        th.join(timeout=20)
