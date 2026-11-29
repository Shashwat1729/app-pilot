"""Browser demonstration recorder (DOM-listener based) and guided demonstration.

Recording is done by an init script that reports user actions through a Playwright binding. The
recorder never infers intent: it stores observed actions/states. Sensitive values are redacted
*in the page* before they reach AppPilot.
"""
from __future__ import annotations

import asyncio
import contextlib
import re
from typing import Any

from apppilot.core.errors import ValidationFailed
from apppilot.core.redaction import REDACTED, is_sensitive_key
from apppilot.core.util import new_id, utcnow
from apppilot.observation.actions import perform
from apppilot.observation.browser import BrowserSession
from apppilot.skills.spec import Action, Target
from apppilot.traces.schema import ActionRecord, ActionResult, Observation, Trace, TraceEvent

RECORDER_JS = r"""
(() => {
  if (window.__apInstalled) return; window.__apInstalled = true;
  const SENSITIVE = /(pass(word|wd)?|secret|token|api[_-]?key|card|cvv|ssn|otp|auth|credential|session|cookie)/i;
  const IMPLICIT = {a:'link', button:'button', select:'combobox', textarea:'textbox', h1:'heading', h2:'heading', h3:'heading', summary:'button'};
  function roleOf(el){
    const r = el.getAttribute('role'); if (r) return r;
    const t = el.tagName.toLowerCase();
    if (t === 'input'){ const ty=(el.type||'text').toLowerCase();
      if (['button','submit','reset'].includes(ty)) return 'button';
      if (ty==='checkbox') return 'checkbox'; if (ty==='radio') return 'radio';
      if (ty==='search') return 'searchbox';
      if (ty==='number') return 'spinbutton'; if (ty==='range') return 'slider';
      if (['date','datetime-local','time','month','week','color','file','hidden'].includes(ty)) return null;  // no ARIA role: found by label instead
      return 'textbox'; }
    if (t === 'a' && !el.hasAttribute('href')) return null;
    return IMPLICIT[t] || null;
  }
  function labelOf(el){
    if (el.id){ const l=document.querySelector('label[for="'+CSS.escape(el.id)+'"]'); if(l) return l.innerText.trim(); }
    const w = el.closest('label'); if (w) return w.innerText.trim();
    return null;
  }
  function nameOf(el){
    const a = el.getAttribute('aria-label'); if (a) return a.trim();
    const t = el.tagName.toLowerCase();
    if (['input','select','textarea'].includes(t)){
      const l = labelOf(el); if (l) return l;
      if (el.type==='submit'||el.type==='button') return (el.value||'').trim();
      return (el.getAttribute('placeholder')||el.name||'').trim();
    }
    return (el.innerText||el.textContent||'').trim().replace(/\s+/g,' ').slice(0,120);
  }
  function cssOf(el){
    if (el.id) return '#'+CSS.escape(el.id);
    const parts=[]; let n=el;
    while(n && n.nodeType===1 && parts.length<5){
      let s=n.tagName.toLowerCase(); const p=n.parentElement;
      if(p){ const sib=[...p.children].filter(c=>c.tagName===n.tagName); if(sib.length>1) s+=':nth-of-type('+(sib.indexOf(n)+1)+')'; }
      parts.unshift(s); n=p;
    }
    return parts.join(' > ');
  }
  function describe(el){
    const t = el.tagName.toLowerCase();
    const type = t==='input' ? (el.type||'text') : null;
    const name = nameOf(el);
    return { tag:t, role:roleOf(el), name, label:labelOf(el), testid:el.getAttribute('data-testid'),
             css:cssOf(el), text:(el.innerText||'').trim().slice(0,120), type,
             options: t==='select' ? [...el.options].map(o=>o.text.trim()) : null,
             sensitive: (type==='password') || SENSITIVE.test((el.name||'')+' '+(el.id||'')+' '+name) };
  }
  function send(p){ try{ window.__apRecord(Object.assign({url:location.href, ts:Date.now()}, p)); }catch(e){} }
  function flush(el){
    const t=el.tagName.toLowerCase();
    if(!['input','textarea','select'].includes(t)) return;
    if (el.type==='checkbox'||el.type==='radio'||el.type==='submit'||el.type==='button') return;
    const v = (t==='select') ? el.options[el.selectedIndex]?.text : el.value;
    if (el.__apLast === v) return; el.__apLast = v;
    const d = describe(el);
    send({kind: t==='select'?'select':'fill', el:d, value: d.sensitive ? null : v, redacted: d.sensitive});
  }
  document.addEventListener('change', e=>flush(e.target), true);
  document.addEventListener('keydown', e=>{
    if (e.key==='Enter' && e.target && e.target.tagName){ flush(e.target);
      const t=e.target.tagName.toLowerCase(); if(['input'].includes(t)) send({kind:'press', el:describe(e.target), value:'Enter'}); }
  }, true);
  document.addEventListener('click', e=>{
    if (e.altKey) {  // Alt+click = "capture this value as an output" (read-only gesture)
      e.preventDefault(); e.stopPropagation();
      const el = e.target.closest('table') && e.shiftKey ? e.target.closest('table') : e.target;
      const d = describe(el);
      send({kind: (e.shiftKey && el.tagName==='TABLE') ? 'extract_table' : 'extract', el:d, value:(el.innerText||'').trim()});
      return;
    }
    const el = e.target.closest('a,button,input[type=submit],input[type=button],input[type=checkbox],input[type=radio],summary,[role=button],[role=link],[role=tab]');
    if(!el) return;
    if (el.tagName==='INPUT' && el.type==='checkbox' || el.type==='radio') { send({kind:'click', el:describe(el)}); return; }
    send({kind:'click', el:describe(el)});
  }, true);
})();
"""


def _target_from(el: dict[str, Any]) -> Target:
    """Prefer stable, semantic locators. CSS paths are evidence only (not a fallback) when better exist."""
    name = (el.get("name") or "") or None
    role = el.get("role")
    kw: dict[str, Any] = {}
    if el.get("testid"):
        kw["test_id"] = el["testid"]
    if role:
        kw["role"] = role
        if name:
            kw["name"] = name
    if not kw:
        if el.get("label"):
            kw["label"] = el["label"]
        elif el.get("text"):
            kw["text"] = el["text"]
        else:
            kw["css"] = el.get("css") or el.get("tag")
    return Target(**kw)


def _output_name(el: dict[str, Any]) -> str:
    raw = el.get("testid") or el.get("label") or el.get("name") or el.get("text") or "value"
    return slugify(str(raw))


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip()).strip("_").lower()
    return (s if s and s[0].isalpha() else "v_" + s)[:40] or "value"


class DemonstrationRecorder:
    def __init__(self, session: BrowserSession, *, application: str | None = None, intent: str = "") -> None:
        self.s = session
        self.trace = Trace(id=new_id("tr_"), source="browser_demo", application=application, intent=intent)
        self._pending: list[asyncio.Task[None]] = []
        self.recording = False
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start(self, start_url: str) -> None:
        async def binding(_source: Any, payload: dict[str, Any]) -> None:
            if self.recording:
                self._on_event(payload)

        await self.s.expose_binding("__apRecord", binding)
        await self.s.add_init_script(RECORDER_JS)
        await self.s.goto(start_url)
        obs = await self.s.observe(aria=True)
        self.recording = True
        self._append(TraceEvent(
            id=new_id("ev_"), seq=0,
            action=ActionRecord(type=Action.NAVIGATE, value=start_url),
            after=obs, result=ActionResult(success=True, confirmed=True),
        ))

    def _append(self, ev: TraceEvent) -> TraceEvent:
        ev.seq = len(self.trace.events)
        self.trace.events.append(ev)
        return ev

    def _on_event(self, p: dict[str, Any]) -> None:
        el = p.get("el") or {}
        kind = p["kind"]
        action_type = {"click": Action.CLICK, "fill": Action.FILL, "select": Action.SELECT, "press": Action.PRESS,
                       "extract": Action.EXTRACT_TEXT, "extract_table": Action.EXTRACT_TABLE}[kind]
        value = p.get("value")
        redacted = bool(p.get("redacted")) or (value is not None and is_sensitive_key(el.get("name") or ""))
        if redacted:
            value = REDACTED
        rec = ActionRecord(
            type=action_type,
            target=None if kind == "press" else _target_from(el),
            dom_selector=el.get("css"), accessible_name=el.get("name"), element_tag=el.get("tag"),
            element_text=(el.get("text") or None), value=value, value_redacted=redacted, input_type=el.get("type"),
            options=el.get("options"),
            output_name=_output_name(el) if kind.startswith("extract") else None,
        )
        ev = self._append(TraceEvent(
            id=new_id("ev_"), seq=0, action=rec, before=Observation(url=p.get("url")),
            result=ActionResult(success=True),
        ))
        self._pending.append(asyncio.ensure_future(self._observe_after(ev)))

    async def _observe_after(self, ev: TraceEvent) -> None:
        await asyncio.sleep(0.25)  # let navigation/DOM settle; observation is separate from action
        for _ in range(3):
            try:
                ev.after = await self.s.observe(aria=False, text_limit=1500)
                if ev.result:
                    ev.result.confirmed = None  # observed, but whether it *worked* is judged later
                return
            except Exception:  # noqa: BLE001 - page may be mid-navigation; retry then give up without losing the action
                await asyncio.sleep(0.2)

    async def stop(self) -> Trace:
        self.recording = False
        async def drain() -> None:  # pending observation tasks live on the browser worker loop
            if self._pending:
                await asyncio.gather(*self._pending, return_exceptions=True)

        await self.s._rt.submit(drain())
        self.trace.ended_at = utcnow()
        with contextlib.suppress(Exception):
            self.trace.metadata["final_url"] = await self.s.url()
        return self.trace


class GuidedDemonstration:
    """User supplies steps; AppPilot executes each one in a controlled browser and records the
    before/after observations. Distinct from recording: the actions are *instructed*, not observed
    from free human interaction."""

    def __init__(self, session: BrowserSession, *, base_url: str, application: str | None = None, intent: str = "") -> None:
        self.s, self.base_url = session, base_url
        self.trace = Trace(id=new_id("tr_"), source="guided", application=application, intent=intent)

    async def apply(self, action: Action, target: Target | None = None, value: str | None = None, note: str | None = None) -> TraceEvent:
        before = await self.s.observe(aria=False, text_limit=800) if self.trace.events else None
        err: str | None = None
        options: list[str] | None = None
        if action == Action.SELECT and target is not None:
            try:
                options = await self.s.options_of(target) or None
            except Exception:  # noqa: BLE001 - the action itself will report a missing control
                options = None
        try:
            await perform(self.s, action, target, value, base_url=self.base_url)
        except Exception as e:  # noqa: BLE001 - failure is recorded as evidence and surfaced to the user
            err = str(e)
        after = await self.s.observe(aria=False, text_limit=1500)
        sensitive = bool(target and any(is_sensitive_key(x) for x in (target.name, target.label, target.text, target.test_id, target.css) if x))
        ev = TraceEvent(
            id=new_id("ev_"), seq=len(self.trace.events), before=before, after=after, note=note,
            action=ActionRecord(type=action, target=target, value=REDACTED if sensitive else value,
                                value_redacted=sensitive, accessible_name=target.name if target else None, options=options),
            result=ActionResult(success=err is None, error=err),
        )
        self.trace.events.append(ev)
        if err:
            raise ValidationFailed(f"guided step failed: {err}", details={"event_id": ev.id})
        return ev

    def finish(self) -> Trace:
        self.trace.ended_at = utcnow()
        return self.trace
