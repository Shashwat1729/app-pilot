"""Shared rendering for the demo applications (server-rendered, deterministic, accessible)."""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi.responses import HTMLResponse
from jinja2 import DictLoader, Environment, select_autoescape

# The demo apps use a fixed clock so "yesterday"/"overdue" are reproducible.
TODAY = date(2025, 3, 15)

BASE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ title }} · {{ app_name }}</title>
<style>
:root{--bg:#f7f7f9;--fg:#1c1d21;--mut:#60646c;--card:#fff;--bd:#dcdde2;--ac:#3b5bdb}
@media(prefers-color-scheme:dark){:root{--bg:#15161a;--fg:#ececf0;--mut:#9a9eaa;--card:#1e2026;--bd:#33353d;--ac:#8aa0ff}}
body{margin:0;font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg)}
header{background:var(--card);border-bottom:1px solid var(--bd);padding:10px 24px;display:flex;gap:20px;align-items:center}
header a{color:var(--fg);text-decoration:none;font-weight:500}header a:hover{color:var(--ac)}
main{max-width:1000px;margin:24px auto;padding:0 24px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:16px;margin-bottom:16px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--bd)}
label{display:block;font-weight:500;margin:8px 0 2px}input,select,textarea{font:inherit;padding:6px 8px;border:1px solid var(--bd);border-radius:6px;background:var(--bg);color:var(--fg)}
button{font:inherit;padding:6px 14px;border-radius:6px;border:1px solid var(--ac);background:var(--ac);color:#fff;cursor:pointer}
button.danger{background:#c92a2a;border-color:#c92a2a}
.row{display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap}.badge{padding:2px 8px;border-radius:99px;border:1px solid var(--bd);font-size:13px}
.flash{padding:8px 12px;border:1px solid #2f9e44;border-radius:6px;color:#2f9e44;margin-bottom:12px}
.mut{color:var(--mut)}a{color:var(--ac)}
</style></head><body>
<header><strong>{{ app_name }}</strong>{% for href,label in nav %}<a href="{{ base }}{{ href }}">{{ label }}</a>{% endfor %}</header>
<main>{% if flash %}<div class="flash" role="status" data-testid="flash">{{ flash }}</div>{% endif %}
<h1>{{ title }}</h1>{% block body %}{% endblock %}</main></body></html>"""


class Renderer:
    def __init__(self, app_name: str, base: str, nav: list[tuple[str, str]], pages: dict[str, str]) -> None:
        loader = DictLoader({"base.html": BASE, **{k: "{% extends 'base.html' %}{% block body %}" + v + "{% endblock %}" for k, v in pages.items()}})
        self.env = Environment(loader=loader, autoescape=select_autoescape(default=True, default_for_string=True))
        self.app_name, self.base, self.nav = app_name, base, nav

    def render(self, page: str, title: str, flash: str | None = None, **ctx: Any) -> HTMLResponse:
        html = self.env.get_template(page).render(
            title=title, app_name=self.app_name, base=self.base, nav=self.nav, flash=flash, **ctx
        )
        return HTMLResponse(html)
