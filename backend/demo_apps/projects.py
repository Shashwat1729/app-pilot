"""Project Manager: projects, tasks, priorities, due dates, assignees."""
from __future__ import annotations

import copy
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse

from demo_apps.common import TODAY, Renderer

BASE = "/demo/projects"
PRIORITIES = ["Low", "Medium", "High", "Urgent"]
STATUSES = ["To do", "In progress", "Done"]
PEOPLE = ["Alice", "Bilal", "Chen", "Dana"]


class PMState:
    def __init__(self) -> None:
        self.projects: dict[int, dict[str, Any]] = {}
        self.tasks: dict[int, dict[str, Any]] = {}
        self.seed()

    def seed(self) -> None:
        self.projects = {1: {"id": 1, "name": "Website Redesign"}, 2: {"id": 2, "name": "Mobile App Launch"}}
        self.tasks = {}
        for i in range(1, 13):
            self.tasks[i] = {
                "id": i, "project_id": 1 if i <= 7 else 2, "title": f"Task {i}: {['Wireframes','Copy','QA','Hosting','Analytics','SEO','Legal','Store listing','Beta','Icons','Crash fixes','Press kit'][i-1]}",
                "assignee": PEOPLE[i % 4], "priority": PRIORITIES[i % 4],
                "due": TODAY + timedelta(days=(i * 3) % 14 - 6), "status": STATUSES[i % 3],
            }

    def snapshot(self) -> dict[int, dict[str, Any]]:
        return copy.deepcopy(self.tasks)


STATE = PMState()
PAGES = {
    "home.html": """<ul>{% for p in projects %}<li><a href="{{ base }}/projects/{{ p.id }}">{{ p.name }}</a></li>{% endfor %}</ul>
<p><a href="{{ base }}/overdue">View overdue tasks</a></p>""",
    "project.html": """<table data-testid="task-table"><thead><tr><th>Task</th><th>Assignee</th><th>Priority</th><th>Due</th><th>Status</th></tr></thead><tbody>
{% for t in tasks %}<tr><td><a href="{{ base }}/tasks/{{ t.id }}">{{ t.title }}</a></td><td>{{ t.assignee }}</td><td>{{ t.priority }}</td><td>{{ t.due }}</td><td>{{ t.status }}</td></tr>{% endfor %}</tbody></table>
<form method="post" action="{{ base }}/projects/{{ pid }}/tasks" class="card" aria-label="New task"><label for="title">Title</label><input id="title" name="title" required>
<label for="asg">Assignee</label><select id="asg" name="assignee">{% for p in people %}<option>{{ p }}</option>{% endfor %}</select>
<label for="due">Due date</label><input id="due" type="date" name="due" required><p><button>Create task</button></p></form>""",
    "task.html": """<div class="card"><p>Assignee: <span data-testid="task-assignee">{{ t.assignee }}</span><br>Due: <span data-testid="task-due">{{ t.due }}</span><br>
Priority: <span data-testid="task-priority" class="badge">{{ t.priority }}</span> Status: <span data-testid="task-status">{{ t.status }}</span></p></div>
<form method="post" action="{{ base }}/tasks/{{ t.id }}/update" class="card"><label for="pri">Priority</label><select id="pri" name="priority">{% for p in priorities %}<option {{ 'selected' if p==t.priority }}>{{ p }}</option>{% endfor %}</select>
<label for="sts">Status</label><select id="sts" name="status">{% for s in statuses %}<option {{ 'selected' if s==t.status }}>{{ s }}</option>{% endfor %}</select><p><button>Update task</button></p></form>""",
    "overdue.html": """<table data-testid="overdue-table"><thead><tr><th>Task</th><th>Assignee</th><th>Due</th></tr></thead><tbody>{% for t in tasks %}<tr><td>{{ t.title }}</td><td>{{ t.assignee }}</td><td>{{ t.due }}</td></tr>{% else %}<tr><td colspan="3">Nothing overdue.</td></tr>{% endfor %}</tbody></table>""",
}
R = Renderer("Project Manager", BASE, [("/", "Projects"), ("/overdue", "Overdue")], PAGES)
router = APIRouter(prefix=BASE)


@router.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    return R.render("home.html", "Projects", projects=STATE.projects.values())


@router.get("/projects/{pid}", response_class=HTMLResponse)
def project(pid: int, saved: int = 0) -> HTMLResponse:
    return R.render("project.html", STATE.projects[pid]["name"], flash="Task created" if saved else None, pid=pid,
                    tasks=[t for t in STATE.tasks.values() if t["project_id"] == pid], people=PEOPLE)


@router.post("/projects/{pid}/tasks")
def create(pid: int, title: str = Form(...), assignee: str = Form(...), due: str = Form(...)) -> RedirectResponse:
    nid = max(STATE.tasks) + 1
    STATE.tasks[nid] = {"id": nid, "project_id": pid, "title": title, "assignee": assignee, "priority": "Medium",
                        "due": date.fromisoformat(due), "status": "To do"}
    return RedirectResponse(f"{BASE}/projects/{pid}?saved=1", status_code=303)


@router.get("/tasks/{tid}", response_class=HTMLResponse)
def task(tid: int, saved: int = 0) -> HTMLResponse:
    return R.render("task.html", STATE.tasks[tid]["title"], flash="Task updated" if saved else None,
                    t=STATE.tasks[tid], priorities=PRIORITIES, statuses=STATUSES)


@router.post("/tasks/{tid}/update")
def update(tid: int, priority: str = Form(...), status: str = Form(...)) -> RedirectResponse:
    if priority in PRIORITIES:
        STATE.tasks[tid]["priority"] = priority
    if status in STATUSES:
        STATE.tasks[tid]["status"] = status
    return RedirectResponse(f"{BASE}/tasks/{tid}?saved=1", status_code=303)


@router.get("/overdue", response_class=HTMLResponse)
def overdue() -> HTMLResponse:
    return R.render("overdue.html", "Overdue tasks", tasks=[t for t in STATE.tasks.values() if t["due"] < TODAY and t["status"] != "Done"])


@router.get("/__oracle/tasks")
def oracle() -> list[dict[str, Any]]:
    return [{**t, "due": str(t["due"])} for t in STATE.tasks.values()]


def reset() -> None:
    STATE.seed()
