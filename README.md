<div align="center">

# AppPilot

**Teach an AI agent a software task once. Reuse it safely. Verify it independently.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Next.js 16](https://img.shields.io/badge/next.js-16-black?logo=nextdotjs)
![Playwright](https://img.shields.io/badge/browser-Playwright-2EAD33?logo=playwright&logoColor=white)
![Status: working prototype](https://img.shields.io/badge/status-working%20prototype-orange)

[Demos](#demos) · [Moss](#moss-in-the-request-path) · [Screenshots](#screenshots) · [Quick start](#quick-start) · [Docs](docs/README.md)

</div>

```mermaid
flowchart LR
    A([Show it once]) --> B[Typed skill] --> C[Test on<br/>new data] --> D([You approve])
    D --> E[Ask in<br/>plain words] --> F[Run the<br/>saved steps] --> G([Check in a<br/>fresh browser])
```

## Demos

Recorded in real Chromium on the bundled practice apps. Demonstrations are scripted; some footage is sped up. Click a preview for the full video.

<table>
<tr>
<th width="50%">1 · Teach once, reuse</th>
<th width="50%">2 · Moss picks the skill</th>
</tr>
<tr>
<td><a href="docs/demo/teach-and-use.mp4"><img src="docs/demo/teach-and-use.gif" alt="One CRM task is demonstrated, then run for a different customer and verified"></a></td>
<td><a href="docs/demo/moss-routing.mp4"><img src="docs/demo/moss-routing.gif" alt="Three plain-language requests: two skills are chosen and run, a delete request runs nothing"></a></td>
</tr>
<tr>
<td valign="top">One demonstration → a skill → a different customer, verified.<br><a href="docs/demo/teach-and-use.mp4">▶ video</a> · <a href="docs/demo/teach-and-use.log.json">log</a></td>
<td valign="top">CRM and expense requests ran and were verified. A delete request ran nothing. <i>Three requests: a demo, not a measurement.</i><br><a href="docs/demo/moss-routing.mp4">▶ video</a> · <a href="docs/demo/moss-routing.log.json">log</a></td>
</tr>
<tr>
<th>3 · Versus a generic agent loop</th>
<th>4 · Receipt photos → expense form</th>
</tr>
<tr>
<td><a href="docs/demo/comparison.mp4"><img src="docs/demo/comparison.gif" alt="A generic agent loop on a six-ticket CRM task, then the taught skill on the first ticket"></a></td>
<td><a href="docs/demo/receipt-inbox.mp4"><img src="docs/demo/receipt-inbox.gif" alt="Synthetic receipt images, then the first one being entered into an expense form"></a></td>
</tr>
<tr>
<td valign="top">10 runs each, fully correct: loop <b>0/10</b>, loop with checklist prompt <b>1/10</b>, taught skill <b>10/10</b>. The loop said "done" on all 19 failures. <i>One synthetic task, one small model.</i><br><a href="docs/demo/comparison.mp4">▶ video</a> · <a href="experiments/comparison/RESULTS.md">results</a></td>
<td valign="top">Local OCR, unclear receipts parked, no double entry. <b>0 wrong in 32</b> submissions (rules only). Moss category on 20 new merchants: <b>5 → 19</b> (5 of the 20 are "Other"). <i>Synthetic receipts; held-out set reuses merchants and layout.</i><br><a href="docs/demo/receipt-inbox.mp4">▶ video</a> · <a href="experiments/documents/RESULTS.md">results</a></td>
</tr>
</table>

## Moss in the request path

Opt in with `MOSS_ROUTING_ENABLED=true`. Moss then receives the redacted request text, skill names and descriptions, non-sensitive input definitions and today's date. [What each Moss feature sends →](docs/integrations/MOSS_INTEGRATION.md)

```mermaid
flowchart LR
    R([Request]) --> M[Moss Inference<br/>each skill is a<br/>function tool]
    M -->|skill + values| K[Local value check] --> P[Policy and<br/>approval] --> X[Run] --> V([Fresh-browser<br/>check])
    M -->|no tool| N([Nothing runs])
    M -.->|Moss fails| L[Local matching] -.-> P
```

The value check uses simple rules for text, numbers and dates. Yes/no values from the model are not used, and a fixed-option value is questioned only when the request names a different option. If Moss fails, planning falls back to local matching.

| 60 requests, 20 skills<br><sub>synthetic, written by the author</sub> | Right skill<br><sub>of 40</sub> | Accepted though none fits<br><sub>of 20</sub> | p50 |
|---|:-:|:-:|:-:|
| Local matcher, no model | 16 | 12 | not timed |
| `claude-haiku-5.5` via Moss (default, 3 runs) | 39–40 | 0 | ≈ 0.9 s |
| `moss/fastlane-1` (6 runs) | 38–40 | 3–4 | ≈ 0.37 s |

<sub>The default was chosen on this same set, so its result is optimistic.</sub>
**[All 12 models →](experiments/routing/RESULTS.md)**

**Tasks API**, tested by calling it directly: 14 of 14 correct on 26 Nov and again on 27 Nov (7 read-only goals × 2 tiers, practice sites). In 9 cancels of one goal on `moss-balanced`, the 4 sent within 17 s ended `cancelled`; 4 of the 5 later ones still ended `completed`. Live usage lagged. Not yet part of the app's task flow. **[Tasks results →](experiments/moss/TASKS_RESULTS.md)**

## Screenshots

| Moss chose a skill | Moss chose none |
|:-:|:-:|
| ![Assistant showing the skill Moss chose and a verified run](docs/screenshots/moss-route1.png) | ![Assistant showing that no skill was chosen and nothing ran](docs/screenshots/moss-route3.png) |
| **Home** | **Learn** |
| ![Home page](docs/screenshots/home.png) | ![Learn page](docs/screenshots/learn.png) |
| **Applications and permissions** | **Analytics** |
| ![Applications page](docs/screenshots/applications.png) | ![Analytics page](docs/screenshots/analytics.png) |

<sub>More: [verified run](docs/screenshots/assistant.png) · [skill steps and validation](docs/screenshots/skills.png) · [execution detail](docs/screenshots/executions.png) · [discover](docs/screenshots/discover.png) · [settings and audit log](docs/screenshots/settings.png)</sub>

## Quick start

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Node 20+. No API key.

```bash
# terminal 1: backend (on Linux: playwright install --with-deps chromium)
cd backend
uv sync
uv run python -m playwright install chromium
uv run python -m uvicorn apppilot.api.app:create_app --factory --port 8000

# terminal 2: frontend, http://localhost:3000
cd frontend && npm install && npm run dev
```

Then: **Load demo skill** → **Assistant** → type:

> Process the enquiry for Mei Chen, category Sales, status Resolved, with the note "Sent pricing deck"

<sub>Both at once: `python scripts/dev.py`. Docker: `cp .env.example .env && docker compose up --build` ([deployment](docs/guides/DEPLOYMENT.md)). For Moss, set `MOSS_PROJECT_ID`, `MOSS_PROJECT_KEY` and `MOSS_ROUTING_ENABLED=true` in `.env`. API docs: http://localhost:8000/docs.</sub>

## What you get

| | |
|---|---|
| 🎓 **Learn** | Record a task in the browser; every step cites its evidence |
| 📦 **Skills** | Typed, versioned, tested, with rollback and signed export |
| 🛡️ **Safety** | Domain and permission grants, approval for high-risk steps, audit log |
| ✅ **Verification** | A fresh browser checks the result; "agent says done" is not enough |
| 📥 **Inbox** | Receipt photos or CSV into a taught form, once each |
| 🔌 **Moss** | Skill routing, semantic check, retrieval and a Tasks adapter, all off by default |

**[Full feature list and benchmarks →](docs/FEATURES.md)**

## Status

Working prototype (v0.1.0). The local pipeline is tested against real Chromium. [All known limitations →](docs/KNOWN_LIMITATIONS.md)

- Moss routing has only been measured on a small set written by the author. A real Moss 5xx was not observed. [Live run facts](experiments/moss/RUN_FACTS.md).
- Desktop and mobile apps, screenshot-based observation and multi-user collaboration are not supported.
- CI on GitHub passed all three jobs (backend, frontend, Docker Compose) on 2026-11-29. The backend job ran 245 tests and skipped 1. The frontend container has not been checked against the backend through a real browser.
- Prompt-injection detection is best-effort.

## Repository

```
backend/       API, skills, execution, verification, security, Moss adapters, demo apps, tests
frontend/      Next.js UI
experiments/   measured results, protocols and logs          → experiments/README.md
scripts/       dev server, demo recorders, live Moss scripts → scripts/README.md
docs/          guides, design records, demo videos, shots    → docs/README.md
datasets/      skill library and matching tasks for benchmarks
```

## Develop and test

```bash
cd backend
uv run python -m pytest -q      # real Chromium, SQLite and HTTP; no network or API keys
uv run python -m ruff check . && uv run python -m mypy apppilot
cd ../frontend && npm run lint && npx tsc --noEmit && npm run build
```

[Contributing](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md) (do not expose `AUTH_MODE=local` beyond localhost) · [Changelog](CHANGELOG.md) · [MIT licence](LICENSE)
