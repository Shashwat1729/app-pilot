"""Mounts all demo apps on one FastAPI app/router set (served under /demo/*)."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from demo_apps import catalogue, crm, expenses, portal, projects

router = APIRouter()
for m in (crm, catalogue, projects, portal, expenses):
    router.include_router(m.router)

APPS = {
    "mini-crm": {"name": "Mini CRM", "path": "/demo/crm/", "oracle": "/demo/crm/__oracle"},
    "product-catalogue": {"name": "Product Catalogue", "path": "/demo/catalogue/", "oracle": "/demo/catalogue/__oracle"},
    "project-manager": {"name": "Project Manager", "path": "/demo/projects/", "oracle": "/demo/projects/__oracle"},
    "knowledge-portal": {"name": "Knowledge Portal", "path": "/demo/portal/", "oracle": "/demo/portal/__oracle"},
    "expense-claims": {"name": "Expense Claims", "path": "/demo/expenses/", "oracle": "/demo/expenses/__oracle"},
}


@router.get("/demo/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    links = "".join(f'<li><a href="{a["path"]}">{a["name"]}</a></li>' for a in APPS.values())
    return HTMLResponse(f"<h1>AppPilot demo applications</h1><ul>{links}</ul>")


@router.post("/demo/__reset")
def reset_all() -> dict[str, str]:
    crm.reset()
    projects.reset()
    expenses.reset()
    return {"status": "reset"}
