"""Seeds the five demo applications and (optionally) records a REAL demonstration to bootstrap a first skill.

The recorded demonstration drives Chromium against the bundled Mini CRM exactly like a human would; nothing
here fabricates a skill — it goes through the same extraction/validation pipeline as any user demonstration.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.db import models as m
from apppilot.observation.browser import BrowserRuntime
from apppilot.observation.recorder import DemonstrationRecorder
from apppilot.skills.spec import Target
from apppilot.traces.schema import Trace

TODAY = "2025-03-15"
DEMO_APPS: dict[str, dict[str, Any]] = {
    "mini-crm": {"name": "Mini CRM", "path": "/demo/crm/",
                 "oracle": {"records_url": "/demo/crm/__oracle/enquiries", "entity_field": "customer",
                            "output_fields": {"email": "email", "phone": "phone"}, "reset_url": "/demo/__reset"}},
    "product-catalogue": {"name": "Product Catalogue", "path": "/demo/catalogue/", "oracle": None},
    "project-manager": {"name": "Project Manager", "path": "/demo/projects/", "oracle": None},
    "knowledge-portal": {"name": "Knowledge Portal", "path": "/demo/portal/", "oracle": None},
    "expense-claims": {"name": "Expense Claims", "path": "/demo/expenses/",
                       "oracle": {"records_url": "/demo/expenses/__oracle/claims", "entity_field": "merchant", "output_fields": {}, "reset_url": "/demo/__reset",
                                  "reset_only": True}},
}


async def seed_demo_apps(db: AsyncSession, ws: str, public_base_url: str) -> int:
    host = urlparse(public_base_url).hostname or "127.0.0.1"
    n = 0
    for slug, d in DEMO_APPS.items():
        existing = (await db.execute(select(m.Application).where(m.Application.workspace_id == ws, m.Application.slug == slug))).scalar_one_or_none()
        profile = {"today": TODAY, "start_path": d["path"], **({"oracle": d["oracle"]} if d["oracle"] else {})}
        if existing:
            existing.base_url, existing.profile = public_base_url.rstrip("/"), {**existing.profile, **profile}
            continue
        db.add(m.Application(workspace_id=ws, slug=slug, name=d["name"], base_url=public_base_url.rstrip("/"), allowed_domains=[host],
                             granted_permissions=["browser_read", "browser_write"], profile=profile, is_demo=True))
        n += 1
    await db.flush()
    return n


async def record_crm_demonstration(runtime: BrowserRuntime, base: str, customer: str = "Priya Nair") -> Trace:
    """Drives the Mini CRM like a person: search, open the record, capture contact details, categorise, resolve, annotate, save."""
    s = await runtime.new_session()
    try:
        rec = DemonstrationRecorder(s, application="mini-crm", intent="Process a customer enquiry")
        await rec.start(f"{base}/demo/crm/enquiries")
        await s.fill(Target(label="Search enquiries"), customer)
        await s.click(Target(role="button", name="Search"))
        await s.click(Target(role="link", name=customer))
        for tid in ("customer-email", "customer-phone"):
            async def alt(t: str = tid) -> None:
                p = await s._page()
                await p.get_by_test_id(t).click(modifiers=["Alt"])
            await s._wrap(alt())
        await s.select(Target(label="Category"), "Billing")
        await s.select(Target(label="Status"), "Resolved")
        await s.fill(Target(label="Note"), "Called customer and fixed invoice")
        await s.click(Target(role="button", name="Save changes"))
        return await rec.stop()
    finally:
        await s.close()


async def record_expense_demonstration(runtime: BrowserRuntime, base: str) -> Trace:
    """A person copies one paper receipt into the expense form: merchant, date, amount, category, submit."""
    s = await runtime.new_session()
    try:
        rec = DemonstrationRecorder(s, application="expense-claims", intent="Submit an expense claim from a receipt")
        await rec.start(f"{base}/demo/expenses/")
        await s.fill(Target(label="Merchant"), "Blue Bottle Cafe")
        await s.fill(Target(label="Receipt date"), "2026-03-02")
        await s.fill(Target(label="Total amount (USD)"), "18.40")
        await s.select(Target(label="Category"), "Meals")
        await s.click(Target(role="button", name="Submit claim"))
        return await rec.stop()
    finally:
        await s.close()
