"""Playwright runtime.

Playwright objects live on a dedicated thread with its own event loop. This avoids the Windows
issue where uvicorn may select an event loop that cannot spawn subprocesses, and keeps browser
I/O off the API event loop. All public coroutines can be awaited from any loop.
"""
from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any, TypeVar

from playwright.async_api import (
    Browser,
    BrowserContext,
    Locator,
    Page,
    Playwright,
    async_playwright,
)
from playwright.async_api import Error as PWError
from playwright.async_api import TimeoutError as PWTimeout

from apppilot.core.errors import AppPilotError
from apppilot.skills.spec import Target
from apppilot.traces.schema import Observation

T = TypeVar("T")


class ElementNotFound(AppPilotError):
    code, status = "element_not_found", 422


class ElementAmbiguous(AppPilotError):
    code, status = "element_ambiguous", 422


class BrowserCrashed(AppPilotError):
    code, status = "browser_crashed", 502


_CURSOR_JS = """
addEventListener('DOMContentLoaded', () => {
  const d = document.createElement('div');
  d.style.cssText = 'position:fixed;z-index:2147483647;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;background:rgba(239,68,68,.65);border:2px solid #fff;box-shadow:0 0 0 2px rgba(239,68,68,.5);pointer-events:none;transition:left .12s,top .12s;left:-50px;top:-50px';
  document.documentElement.appendChild(d);
  addEventListener('mousemove', e => { d.style.left = e.clientX + 'px'; d.style.top = e.clientY + 'px'; }, true);
  addEventListener('mousedown', () => { d.style.transform = 'scale(.6)'; }, true);
  addEventListener('mouseup', () => { d.style.transform = 'scale(1)'; }, true);
});
"""


class BrowserRuntime:
    """Owns the worker thread + Playwright + Browser. Lazily started."""

    def __init__(self, headless: bool = True, slow_mo_ms: int = 0, video_dir: str | None = None) -> None:
        self.headless = headless
        self.video_dir = video_dir  # optional: every session is filmed here (demo videos); never set by default
        self.slow_mo_ms = slow_mo_ms
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._start_lock = threading.Lock()

    def _ensure_thread(self) -> asyncio.AbstractEventLoop:
        with self._start_lock:
            if self._loop is None:
                loop = asyncio.ProactorEventLoop() if hasattr(asyncio, "ProactorEventLoop") else asyncio.new_event_loop()
                ready = threading.Event()

                def run() -> None:
                    asyncio.set_event_loop(loop)
                    loop.call_soon(ready.set)
                    loop.run_forever()

                t = threading.Thread(target=run, name="apppilot-browser", daemon=True)
                t.start()
                ready.wait(5)
                self._loop, self._thread = loop, t
            return self._loop

    async def submit(self, coro: Coroutine[Any, Any, T]) -> T:
        loop = self._ensure_thread()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        return await asyncio.wrap_future(fut)

    async def _browser_obj(self) -> Browser:
        if self._browser is None or not self._browser.is_connected():
            if self._pw is None:
                self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=self.headless, slow_mo=self.slow_mo_ms
            )
        return self._browser

    def _video_kw(self) -> dict[str, Any]:
        if not self.video_dir:
            return {}
        return {"record_video_dir": self.video_dir, "record_video_size": {"width": 1280, "height": 860}}

    async def _film(self, ctx: Any) -> None:
        """When filming, draw the pointer (Playwright videos do not show it) so viewers can follow clicks."""
        if self.video_dir:
            await ctx.add_init_script(_CURSOR_JS)

    async def new_session(
        self, *, storage_state: str | None = None, headless: bool | None = None
    ) -> BrowserSession:
        async def make() -> BrowserSession:
            if headless is not None and headless != self.headless:
                if self._pw is None:
                    self._pw = await async_playwright().start()
                b = await self._pw.chromium.launch(headless=headless, slow_mo=self.slow_mo_ms)
                ctx = await b.new_context(storage_state=storage_state, viewport={"width": 1280, "height": 860}, **self._video_kw())
                await self._film(ctx)
                return BrowserSession(self, ctx, owned_browser=b)
            b = await self._browser_obj()
            ctx = await b.new_context(storage_state=storage_state, viewport={"width": 1280, "height": 860}, **self._video_kw())
            await self._film(ctx)
            return BrowserSession(self, ctx)

        return await self.submit(make())

    async def shutdown(self) -> None:
        async def close() -> None:
            if self._browser:
                with contextlib.suppress(Exception):
                    await self._browser.close()
            if self._pw:
                with contextlib.suppress(Exception):
                    await self._pw.stop()
            self._browser = self._pw = None

        if self._loop:
            await self.submit(close())
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop = None


async def locate(page: Page, target: Target, timeout_ms: int = 4000) -> Locator:
    """Resolve a Target to exactly one element, trying strategies in priority order."""
    candidates: list[tuple[str, Locator]] = []
    if target.test_id:
        candidates.append(("test_id", page.get_by_test_id(target.test_id)))
    if target.role:
        kw: dict[str, Any] = {}
        if target.name:
            kw = {"name": target.name, "exact": True}
        candidates.append(("role", page.get_by_role(target.role, **kw)))  # type: ignore[arg-type]
    if target.label:
        candidates.append(("label", page.get_by_label(target.label, exact=True)))
    if target.text:
        candidates.append(("text", page.get_by_text(target.text, exact=True)))
    if target.css:
        candidates.append(("css", page.locator(target.css)))

    deadline = asyncio.get_event_loop().time() + timeout_ms / 1000
    last_counts: dict[str, int] = {}
    while True:
        last_counts = {}
        for kind, loc in candidates:
            try:
                n = await loc.count()
            except PWError:
                n = 0
            last_counts[kind] = n
            if n == 1:
                return loc
        if asyncio.get_event_loop().time() >= deadline:
            break
        await asyncio.sleep(0.1)
    if any(n > 1 for n in last_counts.values()):
        raise ElementAmbiguous(
            f"target matched multiple elements: {target.describe()}", details={"counts": last_counts}
        )
    raise ElementNotFound(
        f"target not found: {target.describe()}", details={"counts": last_counts}
    )


class BrowserSession:
    """One isolated browser context + a current page. Public methods are loop-agnostic."""

    def __init__(self, rt: BrowserRuntime, ctx: BrowserContext, owned_browser: Browser | None = None) -> None:
        self._rt = rt
        self.ctx = ctx
        self._owned = owned_browser
        self.page: Page | None = None
        self.dialogs: list[str] = []

    # --- helpers executed on the worker loop -------------------------------------------------
    async def _page(self) -> Page:
        if self.page is None or self.page.is_closed():
            self.page = await self.ctx.new_page()
            self.page.on("dialog", lambda d: asyncio.ensure_future(self._on_dialog(d)))
        return self.page

    async def _on_dialog(self, d: Any) -> None:
        self.dialogs.append(f"{d.type}: {d.message}")
        await d.dismiss()  # never auto-accept dialogs

    def _call(self, coro: Awaitable[T]) -> Awaitable[T]:
        return self._rt.submit(coro)  # type: ignore[arg-type]

    async def _wrap(self, coro: Awaitable[T]) -> T:
        try:
            return await self._rt.submit(coro)  # type: ignore[arg-type]
        except PWTimeout as e:
            raise ElementNotFound(f"timeout: {str(e).splitlines()[0]}") from e
        except PWError as e:
            msg = str(e).splitlines()[0]
            if "closed" in msg.lower() or "crash" in msg.lower():
                raise BrowserCrashed(msg) from e
            raise AppPilotError(f"browser error: {msg}") from e

    # --- public API --------------------------------------------------------------------------
    async def goto(self, url: str, timeout_ms: int = 15000) -> str:
        async def f() -> str:
            p = await self._page()
            await p.goto(url, timeout=timeout_ms, wait_until="load")
            return p.url
        return await self._wrap(f())

    async def url(self) -> str:
        async def f() -> str:
            return (await self._page()).url
        return await self._wrap(f())

    async def click(self, target: Target, timeout_ms: int = 4000) -> None:
        async def f() -> None:
            p = await self._page()
            loc = await locate(p, target, timeout_ms)
            await loc.click(timeout=timeout_ms)
            with contextlib.suppress(PWError):  # the click happened; a slow load event must not read as "element not found" and trigger a re-click
                await p.wait_for_load_state("load")
        await self._wrap(f())

    async def fill(self, target: Target, value: str, timeout_ms: int = 4000) -> None:
        async def f() -> None:
            p = await self._page()
            loc = await locate(p, target, timeout_ms)
            await loc.fill(value, timeout=timeout_ms)
        await self._wrap(f())

    async def select(self, target: Target, value: str, timeout_ms: int = 4000) -> None:
        async def f() -> None:
            p = await self._page()
            loc = await locate(p, target, timeout_ms)
            try:
                await loc.select_option(label=value, timeout=timeout_ms)
            except PWError:
                await loc.select_option(value=value, timeout=timeout_ms)
        await self._wrap(f())

    async def press(self, key: str) -> None:
        async def f() -> None:
            p = await self._page()
            await p.keyboard.press(key)
            with contextlib.suppress(PWError):
                await p.wait_for_load_state("load")
        await self._wrap(f())

    async def wait_for(self, target: Target | None, text: str | None, timeout_ms: int = 4000) -> None:
        async def f() -> None:
            p = await self._page()
            if target is not None:
                await locate(p, target, timeout_ms)
            elif text:
                await p.get_by_text(text).first.wait_for(timeout=timeout_ms)
        await self._wrap(f())

    async def exists(self, target: Target, timeout_ms: int = 1500) -> bool:
        async def f() -> bool:
            p = await self._page()
            try:
                await locate(p, target, timeout_ms)
                return True
            except (ElementNotFound, ElementAmbiguous):
                return False
        return await self._wrap(f())

    async def options_of(self, target: Target, timeout_ms: int = 4000) -> list[str]:
        """Visible option labels of a <select>, so a guided demonstration records the same choices a recorded one does."""
        async def f() -> list[str]:
            p = await self._page()
            loc = await locate(p, target, timeout_ms)
            return [str(o).strip() for o in await loc.evaluate("el => [...el.options].map(o => o.text)", timeout=timeout_ms)]
        return await self._wrap(f())

    async def text_of(self, target: Target, timeout_ms: int = 4000) -> str:
        async def f() -> str:
            p = await self._page()
            loc = await locate(p, target, timeout_ms)
            return (await loc.inner_text(timeout=timeout_ms)).strip()
        return await self._wrap(f())

    async def table_of(self, target: Target, timeout_ms: int = 4000) -> list[dict[str, str]]:
        async def f() -> list[dict[str, str]]:
            p = await self._page()
            loc = await locate(p, target, timeout_ms)
            data: list[dict[str, str]] = await loc.evaluate(
                """el => { const rows=[...el.querySelectorAll('tr')];
                  if(!rows.length) return [];
                  const head=[...rows[0].children].map(c=>c.innerText.trim());
                  return rows.slice(1).map(r=>{const o={};
                    [...r.children].forEach((c,i)=>o[head[i]||('col'+i)]=c.innerText.trim());return o;}); }"""
            )
            return data
        return await self._wrap(f())

    async def body_text(self, limit: int = 4000) -> str:
        async def f() -> str:
            p = await self._page()
            t: str = await p.inner_text("body")
            return t[:limit]
        return await self._wrap(f())

    async def observe(
        self, *, aria: bool = True, screenshot_to: Path | None = None, text_limit: int = 2500
    ) -> Observation:
        async def f() -> Observation:
            p = await self._page()
            text = (await p.inner_text("body"))[:text_limit] if p.url != "about:blank" else ""
            snap = None
            if aria and p.url != "about:blank":
                with contextlib.suppress(PWError):
                    snap = (await p.locator("body").aria_snapshot())[:6000]
            shot = None
            if screenshot_to is not None:
                screenshot_to.parent.mkdir(parents=True, exist_ok=True)
                await p.screenshot(path=str(screenshot_to))
                shot = str(screenshot_to)
            ids: dict[str, str] = {}
            if p.url != "about:blank":
                with contextlib.suppress(PWError):
                    ids = await p.evaluate(
                        """() => { const o={}; document.querySelectorAll('[data-testid]').forEach(e=>{
                            const t=(e.innerText||'').trim(); if(t && t.length<200 && Object.keys(o).length<60) o[e.dataset.testid]=t;}); return o; }"""
                    )
            return Observation(url=p.url, title=await p.title(), text_excerpt=text, aria=snap, screenshot_ref=shot,
                               state={"testids": ids})
        return await self._wrap(f())

    async def restrict_hosts(self, allowed: list[str]) -> None:
        """Network-level domain allowlist: requests to other http(s) hosts are aborted."""
        if not allowed:
            allowed = ["no-host-allowed.invalid"]  # fail closed: an empty allowlist blocks every http(s) request
        self.blocked: list[str] = []

        async def handler(route: Any) -> None:
            from urllib.parse import urlparse
            u = route.request.url
            host = urlparse(u).hostname or ""
            if urlparse(u).scheme in {"http", "https"} and not any(host == a or host.endswith("." + a) for a in allowed):
                self.blocked.append(u)
                await route.abort("blockedbyclient")
            else:
                await route.continue_()

        async def f() -> None:
            await self.ctx.route("**/*", handler)
        await self._wrap(f())

    async def add_init_script(self, script: str) -> None:
        async def f() -> None:
            await self.ctx.add_init_script(script)
        await self._wrap(f())

    async def expose_binding(self, name: str, cb: Callable[..., Any]) -> None:
        async def f() -> None:
            await self.ctx.expose_binding(name, cb)
        await self._wrap(f())

    async def storage_state(self) -> dict[str, Any]:
        async def f() -> dict[str, Any]:
            return dict(await self.ctx.storage_state())
        return await self._wrap(f())

    async def crash_for_test(self) -> None:
        async def f() -> None:
            await self.ctx.close()
        await self._rt.submit(f())

    async def close(self) -> None:
        async def f() -> None:
            with contextlib.suppress(Exception):
                await self.ctx.close()
            if self._owned:
                with contextlib.suppress(Exception):
                    await self._owned.close()
        with contextlib.suppress(Exception):
            await self._rt.submit(f())
