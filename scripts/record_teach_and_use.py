"""Films the full story with REAL sessions, no mock-ups:

  1. a scripted browser demonstration of one task in the Mini CRM (AppPilot records it)  -> teaching clip
  2. AppPilot extracts + validates a skill, shown in the Skills UI
  3. a DIFFERENT request for a DIFFERENT customer is run from the Assistant (no demonstration repeated)
  4. the agent's own browser executing the skill, then the independent verification browser (fresh context)

Output: docs/demo/teach-and-use.mp4 (+ .gif for the README) and a JSON log with the facts the clip shows.
The backend runs with BROWSER_VIDEO_DIR set, so every browser session AppPilot opens is filmed (pointer drawn in red).
Needs: npm run build done, `uv sync`, and an ffmpeg (imageio-ffmpeg is fetched on the fly; not a project dependency).
Run:  cd backend && uv run --with imageio-ffmpeg python ../scripts/record_teach_and_use.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import imageio_ffmpeg
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "demo"
FF = imageio_ffmpeg.get_ffmpeg_exe()
W, H = 1280, 860
API, WEB = "http://127.0.0.1:8000", "http://127.0.0.1:3000"
# Every Moss feature off and the credentials blanked: environment variables win over .env, so this recording cannot spend credits.
NO_MOSS = {"MOSS_PROJECT_ID": "", "MOSS_PROJECT_KEY": "", "MOSS_INFERENCE_ENABLED": "false", "MOSS_ROUTING_ENABLED": "false",
           "MOSS_TASKS_ENABLED": "false", "MOSS_RETRIEVAL_ENABLED": "false"}
SPEEDS: dict[str, float] = {}  # how much each clip was sped up, written to the demo's log
REQUEST = 'Process the enquiry for Mei Chen, category Sales, status Resolved, with the note "Sent pricing deck"'


def ff(*args: str) -> None:
    subprocess.run([FF, "-y", "-loglevel", "error", *args], check=True)


def duration(p: Path) -> float:
    r = subprocess.run([FF, "-i", str(p)], capture_output=True, text=True)
    for line in r.stderr.splitlines():
        if "Duration:" in line:
            h, m, s = line.split("Duration:")[1].split(",")[0].strip().split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def new_videos(vid: Path, seen: set[str]) -> list[Path]:
    fresh = sorted((p for p in vid.glob("*.webm") if p.name not in seen), key=lambda p: p.stat().st_ctime)
    seen.update(p.name for p in fresh)
    return fresh


def card(pw_page, tmp: Path, name: str, title: str, sub: str) -> Path:
    html = f"""<body style="margin:0;width:{W}px;height:{H}px;display:flex;flex-direction:column;justify-content:center;align-items:center;
    background:#0f172a;color:#f8fafc;font-family:Segoe UI,Arial,sans-serif;text-align:center">
    <div style="font-size:54px;font-weight:700;max-width:1000px">{title}</div>
    <div style="margin-top:22px;font-size:26px;color:#94a3b8;max-width:980px;line-height:1.4">{sub}</div></body>"""
    pw_page.set_content(html)
    png, mp4 = tmp / f"{name}.png", tmp / f"{name}.mp4"
    pw_page.screenshot(path=str(png))
    ff("-loop", "1", "-i", str(png), "-t", "3.5", "-vf", "fps=25,format=yuv420p", "-c:v", "libx264", str(mp4))
    return mp4


def blank_lead_in(src: Path, fps: int = 10) -> float:
    """Seconds of flat colour at the start of a browser recording (the tab before its first page has painted)."""
    w, h = 64, 43
    raw = subprocess.run([FF, "-loglevel", "error", "-i", str(src), "-t", "15", "-vf", f"fps={fps},scale={w}:{h},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    for i in range(len(raw) // (w * h)):
        frame = raw[i * w * h:(i + 1) * w * h]
        if max(frame) - min(frame) > 40:
            return i / fps
    return 0.0


def gif(clips: list[Path], out: Path, tmp: Path, max_s: float = 18.0, width: int = 720) -> None:
    """A short silent preview for the README, cut from real footage only (no title cards)."""
    lst, joined, pal = tmp / "gif-list.txt", tmp / "gif-src.mp4", tmp / "gif-pal.png"
    lst.write_text("".join(f"file '{x.as_posix()}'\n" for x in clips), encoding="utf-8")
    ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(joined))
    speed = max(1.0, duration(joined) / max_s)
    SPEEDS[f"{out.stem}.gif (on top of the clip speeds)"] = round(speed, 2)
    base = f"setpts=PTS/{speed:.3f},fps=6,scale={width}:-1:flags=lanczos"
    ff("-i", str(joined), "-vf", f"{base},palettegen=max_colors=96", str(pal))
    ff("-i", str(joined), "-i", str(pal), "-lavfi", f"{base}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4", str(out))


def clip(src: Path, name: str, tmp: Path, max_s: float = 22.0, hold_s: float = 0.0) -> Path:
    """Normalise a recording to 1280x860 mp4; speed it up (never slow it down) so it lasts at most max_s."""
    lead = blank_lead_in(src)
    d = duration(src) - lead
    speed = max(1.0, d / max_s)
    dst = tmp / f"{name}.mp4"
    vf = f"setpts=PTS/{speed:.3f},fps=25,scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=0f172a,format=yuv420p"
    if hold_s:  # freeze the last frame so very short sessions stay readable
        vf += f",tpad=stop_mode=clone:stop_duration={hold_s}"
    ff("-ss", f"{lead:.2f}", "-i", str(src), "-vf", vf, "-an", "-c:v", "libx264", str(dst))
    SPEEDS[name] = round(speed, 2)
    print(f"  {name}: {d:.1f}s source, x{speed:.1f}")
    return dst


def require_free_ports(*ports: int) -> None:
    """Never use a server somebody else left running: it ignores this script's database and Moss settings."""
    for port in ports:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                raise SystemExit(f"port {port} is already in use")


def main() -> None:
    require_free_ports(8000, 3000)
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="apppilot-film-"))
    vid, uivid = tmp / "server-vid", tmp / "ui-vid"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{(tmp / 'f.sqlite').as_posix()}", "DATA_DIR": str(tmp / "data"),
           "BROWSER_VIDEO_DIR": str(vid), "BROWSER_SLOW_MO_MS": "450", "BROWSER_HEADLESS": "true", **NO_MOSS}
    npm = "npm.cmd" if sys.platform == "win32" else "npm"
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "apppilot.api.app:create_app", "--factory", "--port", "8000"], cwd=ROOT / "backend", env=env)
    web = subprocess.Popen([npm, "run", "start"], cwd=ROOT / "frontend")
    facts: dict = {"request": REQUEST}
    try:
        for _ in range(120):
            try:
                if httpx.get(f"{API}/health").status_code == 200 and httpx.get(WEB).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        else:
            raise SystemExit("servers did not start")
        seen: set[str] = set()
        with sync_playwright() as p:
            b = p.chromium.launch()
            cardpage = b.new_page(viewport={"width": W, "height": H})

            # ---- 1+2: teach (real recorded demonstration -> extraction -> validation on unseen records)
            t0 = time.time()
            r = httpx.post(f"{API}/api/v1/demo/bootstrap", timeout=600)
            r.raise_for_status()
            facts["teach_seconds"] = round(time.time() - t0, 1)
            facts["bootstrap"] = r.json()
            teach = new_videos(vid, seen)
            facts["server_sessions_filmed_while_teaching"] = len(teach)

            ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(uivid), record_video_size={"width": W, "height": H})
            pg = ctx.new_page()
            pg.goto(f"{WEB}/skills?skill=process-enquiry")
            pg.wait_for_selector("text=Steps")
            pg.wait_for_timeout(2500)
            pg.mouse.wheel(0, 500)
            pg.wait_for_timeout(2500)
            pg.mouse.wheel(0, 700)
            pg.mouse.wheel(0, 1500)  # down to the Validation card
            pg.wait_for_timeout(4000)
            ctx.close()
            skills_ui = sorted(uivid.glob("*.webm"), key=lambda q: q.stat().st_ctime)[-1]

            # ---- 3: reuse with a different customer, from the Assistant UI
            ctx2 = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(uivid), record_video_size={"width": W, "height": H})
            pg = ctx2.new_page()
            pg.goto(f"{WEB}/assistant")
            pg.wait_for_timeout(1200)
            pg.get_by_role("textbox").click()
            pg.get_by_role("textbox").type(REQUEST, delay=35)
            pg.wait_for_timeout(700)
            pg.get_by_role("button", name="Run", exact=True).click()
            pg.wait_for_selector("text=Independently verified", timeout=300_000)
            pg.wait_for_timeout(3000)
            task_url = pg.url
            ctx2.close()
            assistant_ui = sorted(uivid.glob("*.webm"), key=lambda q: q.stat().st_ctime)[-1]
            run_vids = new_videos(vid, seen)  # agent's browser first, then the independent verifier's fresh browser
            facts["server_sessions_filmed_while_running"] = len(run_vids)
            tasks = httpx.get(f"{API}/api/v1/tasks?limit=1").json()["items"]
            if tasks:
                detail = httpx.get(f"{API}/api/v1/tasks/{tasks[0]['id']}").json()
                facts["task"] = {"state": detail.get("state"), "outputs": detail.get("outputs"),
                                 "verification": (detail.get("verification") or detail.get("report") or {}).get("status") if isinstance(detail.get("verification") or detail.get("report"), dict) else None}

            # ---- compose
            print("composing")
            parts = [
                card(cardpage, tmp, "c1", "1 · Teach", "A scripted browser demonstration processes ONE enquiry (Priya Nair) in the Mini CRM. AppPilot records every action and its evidence."),
                clip(teach[0], "teach", tmp),
                card(cardpage, tmp, "c2", "2 · Extract and prove", "A typed, evidence-linked skill is built from the trace (no model invents steps), then validated on records it never saw."),
                clip(skills_ui, "skills_ui", tmp, 16),
                card(cardpage, tmp, "c3", "3 · Reuse: a different request", "A different customer (Mei Chen), different values. No demonstration is repeated: the Assistant matches the saved skill."),
                clip(assistant_ui, "assistant_ui", tmp, 24),
                card(cardpage, tmp, "c4", "4 · The agent's own browser", "This is the browser AppPilot drove to execute the saved skill."),
                clip(run_vids[0], "agent", tmp, hold_s=2),
            ]
            if len(run_vids) > 1:
                parts += [card(cardpage, tmp, "c5", "5 · Independent verification", "A fresh browser context re-checks the outcome. 'Done' means observed, not claimed."), clip(run_vids[1], "verify", tmp, 14, hold_s=4)]
            parts.append(card(cardpage, tmp, "c6", "AppPilot", "Teach once. Reuse safely. Verify independently."))
            b.close()

        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{x.as_posix()}'\n" for x in parts), encoding="utf-8")
        mp4 = OUT / "teach-and-use.mp4"
        ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-crf", "30", "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(mp4))
        preview = OUT / "teach-and-use.gif"
        gif([x for x in parts if x.stem in {"teach", "assistant_ui", "agent"}], preview, tmp)
        facts["video_seconds"] = round(duration(mp4), 1)
        facts["files"] = {mp4.name: round(mp4.stat().st_size / 1e6, 2), preview.name: round(preview.stat().st_size / 1e6, 2)}
        facts["assistant_url"] = task_url
        facts["playback_speed"] = dict(SPEEDS)
        (OUT / "teach-and-use.log.json").write_text(json.dumps(facts, indent=2, default=str), encoding="utf-8")
        print(json.dumps(facts, indent=2, default=str))
    finally:
        for pr in (api, web):
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pr.pid)], capture_output=True)
            else:
                pr.terminate()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
