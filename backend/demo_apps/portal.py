"""Knowledge Portal: articles, categories, version history, related content (+ a planted contradiction)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from demo_apps.common import Renderer

BASE = "/demo/portal"
ARTICLES: list[dict[str, Any]] = [
    {"id": 1, "title": "API Rate Limits", "category": "API", "body": "The public API allows 100 requests per minute per key. Exceeding the limit returns HTTP 429.", "versions": ["v1 (2024-01): 60 requests per minute", "v2 (2024-09): 100 requests per minute"], "related": [2, 3]},
    {"id": 2, "title": "API Quick Start", "category": "API", "body": "Create a key, then call the API. Note: the API is limited to 60 requests per minute per key.", "versions": ["v1 (2024-02): initial"], "related": [1]},
    {"id": 3, "title": "Authentication Guide", "category": "Security", "body": "Use bearer tokens. Tokens expire after 24 hours and must be rotated.", "versions": ["v1 (2024-03): initial"], "related": [1, 4]},
    {"id": 4, "title": "Data Retention Policy", "category": "Security", "body": "Customer data is retained for 90 days after account closure, then permanently deleted.", "versions": ["v1 (2024-04): 30 days", "v2 (2024-11): 90 days"], "related": [3]},
    {"id": 5, "title": "Deploying with Docker", "category": "Operations", "body": "Run docker compose up. Requires 2 GB of memory.", "versions": ["v1 (2024-05): initial"], "related": []},
]
PAGES = {
    "home.html": """<form method="get" action="{{ base }}/search" class="card row" role="search"><div><label for="q">Search documentation</label><input id="q" name="q"></div><button>Search docs</button></form>
<ul>{% for c in cats %}<li><a href="{{ base }}/search?category={{ c }}">{{ c }}</a></li>{% endfor %}</ul>""",
    "search.html": """<ul data-testid="results">{% for a in rows %}<li><a href="{{ base }}/articles/{{ a.id }}">{{ a.title }}</a> <span class="mut">{{ a.category }}</span></li>{% else %}<li>No articles.</li>{% endfor %}</ul>""",
    "article.html": """<div class="card"><p data-testid="article-body">{{ a.body }}</p></div><h3>Version history</h3><ul data-testid="versions">{% for v in a.versions %}<li>{{ v }}</li>{% endfor %}</ul>
<h3>Related</h3><ul>{% for r in rel %}<li><a href="{{ base }}/articles/{{ r.id }}">{{ r.title }}</a></li>{% endfor %}</ul>""",
}
R = Renderer("Knowledge Portal", BASE, [("/", "Home")], PAGES)
router = APIRouter(prefix=BASE)


@router.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    return R.render("home.html", "Documentation", cats=sorted({a["category"] for a in ARTICLES}))


@router.get("/search", response_class=HTMLResponse)
def search(q: str = "", category: str = "") -> HTMLResponse:
    rows = [a for a in ARTICLES if (not q or q.lower() in (a["title"] + a["body"]).lower()) and (not category or a["category"] == category)]
    return R.render("search.html", "Search results", rows=rows)


@router.get("/articles/{aid}", response_class=HTMLResponse)
def article(aid: int) -> HTMLResponse:
    a = next((x for x in ARTICLES if x["id"] == aid), None)
    if not a:
        return HTMLResponse("not found", status_code=404)
    return R.render("article.html", a["title"], a=a, rel=[x for x in ARTICLES if x["id"] in a["related"]])


@router.get("/__oracle/articles")
def oracle() -> list[dict[str, Any]]:
    return ARTICLES
