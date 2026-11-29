from fastapi import FastAPI
from fastapi.testclient import TestClient

from demo_apps.app import router


def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_crm_search_update_and_oracle() -> None:
    c = client()
    c.post("/demo/__reset")
    r = c.get("/demo/crm/enquiries", params={"q": "Priya Nair"})
    assert "Priya Nair" in r.text and "Daniel Okafor" not in r.text
    eid = c.get("/demo/crm/__oracle/enquiries", params={"customer": "Priya Nair"}).json()[0]["id"]
    c.post(f"/demo/crm/enquiries/{eid}/update", data={"category": "Billing", "status": "resolved", "note": "done"})
    o = c.get("/demo/crm/__oracle/enquiries", params={"customer": "Priya Nair"}).json()[0]
    assert (o["category"], o["status_key"], o["notes"]) == ("Billing", "resolved", ["done"])


def test_demo_determinism() -> None:
    c = client()
    c.post("/demo/__reset")
    a = c.get("/demo/crm/__oracle/enquiries").json()
    c.post("/demo/__reset")
    assert a == c.get("/demo/crm/__oracle/enquiries").json()
    assert len(a) == 24


def test_overdue_uses_fixed_clock() -> None:
    c = client()
    c.post("/demo/__reset")
    assert "Task" in c.get("/demo/projects/overdue").text
