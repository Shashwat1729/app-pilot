import pytest
import pytest_asyncio

from apppilot.core.errors import Conflict, InvalidTransition, NotFound, ValidationFailed
from apppilot.db import models as m
from apppilot.db.session import create_all, make_engine, make_sessionmaker
from apppilot.skills.service import SkillService, diff_skills
from apppilot.skills.spec import Action, Execution, Skill, Step, Target


def mk(version="1.0.0", extra=False):
    steps = [Step(id="nav", action=Action.NAVIGATE, value="/x", evidence=["e1"], risk="LOW")]
    if extra:
        steps.append(Step(id="click_go", action=Action.CLICK, target=Target(role="button", name="Go"), evidence=["e2"]))
    return Skill(id="demo-skill", name="Demo skill", version=version, execution=Execution(steps=steps), permissions=["browser_read", "browser_write"] if extra else ["browser_read"],
                 provenance={"source": "demonstration"})


@pytest_asyncio.fixture
async def db():
    eng = make_engine("sqlite+aiosqlite:///:memory:")
    await create_all(eng)
    sm = make_sessionmaker(eng)
    async with sm() as s:
        ws = m.Workspace(name="w"); s.add(ws); await s.flush()
        ws2 = m.Workspace(name="other"); s.add(ws2); await s.flush()
        yield s, ws.id, ws2.id
    await eng.dispose()


async def test_lifecycle_requires_validation_and_human(db):
    s, ws, _ = db
    svc = SkillService(s, ws, "usr_1")
    _, v = await svc.create_draft(mk())
    with pytest.raises(Conflict):
        await svc.approve(v.id, human=True)  # not tested yet
    await svc.record_validation(v.id, passed=True, report={"ok": 1})
    with pytest.raises(Conflict):
        await svc.approve(v.id, human=False)  # agent cannot self-promote
    v = await svc.approve_and_activate(v.id)
    assert v.status == "ACTIVE"
    with pytest.raises(Conflict):  # immutable once published
        await svc.update_draft(v.id, mk())
    with pytest.raises(InvalidTransition):
        await svc._set(*(await svc.get_version(v.id)), __import__("apppilot.skills.spec", fromlist=["SkillStatus"]).SkillStatus.TESTED)


async def test_revision_activate_rollback_and_diff(db):
    s, ws, _ = db
    svc = SkillService(s, ws, "usr_1")
    skill, v1 = await svc.create_draft(mk())
    await svc.record_validation(v1.id, passed=True, report={}); await svc.approve_and_activate(v1.id)
    v2 = await svc.new_revision(v1.id, mk(extra=True), change="add click", bump="minor")
    assert v2.version == "1.1.0" and v2.status == "DRAFT"
    await svc.record_validation(v2.id, passed=True, report={}); await svc.approve_and_activate(v2.id)
    _, v1r = await svc.get_version(v1.id)
    assert v1r.status == "DEPRECATED" and skill.active_version_id == v2.id
    d = diff_skills(Skill.model_validate(v1.spec), Skill.model_validate(v2.spec))
    assert d["steps"]["added"] == ["click_go"] and "browser_write" in d["permissions"]["added"]
    rolled = await svc.rollback("demo-skill")
    assert rolled.version == "1.0.0" and rolled.status == "ACTIVE"
    cands = await svc.candidates()
    assert [c.skill.version for c in cands] == ["1.0.0"]


async def test_duplicate_version_and_invalid_skill_rejected_and_workspace_isolation(db):
    s, ws, ws2 = db
    svc = SkillService(s, ws, "usr_1")
    _, v = await svc.create_draft(mk())
    with pytest.raises(Conflict):
        await svc.create_draft(mk())
    bad = mk(); bad.execution.steps[0].evidence = []
    bad.id = "other-skill"
    with pytest.raises(ValidationFailed):
        await svc.create_draft(bad)
    with pytest.raises(NotFound):  # cross-workspace access
        await SkillService(s, ws2, "usr_2").get_version(v.id)
    with pytest.raises(NotFound):
        await SkillService(s, ws2, "usr_2").get_skill("demo-skill")


async def test_activation_requires_active_dependencies(db):
    from apppilot.skills.spec import Dependency

    s, ws, _ = db
    svc = SkillService(s, ws, "usr_1")
    child = mk()
    child.id = "child-skill"
    child.name = "Child skill"
    child.dependencies = [Dependency(skill_id="demo-skill", version_range=">=1.0")]
    _, cv = await svc.create_draft(child)
    await svc.record_validation(cv.id, passed=True, report={"ok": 1})
    with pytest.raises(Conflict):
        await svc.approve_and_activate(cv.id)  # the dependency does not exist yet
    _, pv = await svc.create_draft(mk())
    await svc.record_validation(pv.id, passed=True, report={"ok": 1})
    await svc.approve_and_activate(pv.id)
    assert (await svc.activate(cv.id)).status == "ACTIVE"  # approved earlier; only activation was blocked


async def test_revalidating_a_tested_version_is_allowed_and_stale_validation_blocks_approval(db):
    s, ws, _ = db
    svc = SkillService(s, ws, "usr_1")
    _, v = await svc.create_draft(mk())
    await svc.record_validation(v.id, passed=True, report={"ok": 1})
    await svc.record_validation(v.id, passed=True, report={"ok": 2})  # regression re-run on a TESTED version must not crash
    _, v = await svc.get_version(v.id)
    assert v.status == "TESTED" and v.validation["spec_hash"] == v.spec_hash
    v.validation = {**v.validation, "spec_hash": "0" * 64}  # the result belongs to a different spec
    with pytest.raises(Conflict):
        await svc.approve(v.id, human=True)
