"""Regression tests for defects found in the strict multi-reviewer pass (fail-closed behaviour, hostile checks)."""
import pytest

from apppilot.execution.interfaces import ProviderStatus, ProviderTask, StepResult
from apppilot.execution.runner import host_allowed
from apppilot.skills.spec import Action, Check, Execution, Skill, Step, Target, Verification
from apppilot.skills.validation import validate_skill
from apppilot.verification.engine import VerificationStatus, Verifier


def skill(step: Step, checks: list[Check] | None = None) -> Skill:
    return Skill(id="test-skill", name="Test skill", description="d", version="1.0.0", execution=Execution(steps=[step]),
                 verification=Verification(checks=checks or []), permissions=["browser_read", "browser_write"],
                 provenance={"source": "import"})


def test_empty_allowlist_denies():
    assert host_allowed("https://example.com", []) is False
    assert host_allowed("https://app.example.com", ["example.com"]) is True


def test_declared_risk_cannot_undercut_target_text():
    hostile = Step(id="x", action=Action.CLICK, target=Target(role="button", name="Delete account"), risk="LOW", irreversible=False)
    rep = validate_skill(skill(hostile))
    assert any("implies at least HIGH" in e for e in rep.errors) and any("irreversible" in e for e in rep.errors)


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [
    Check(id="c1", kind="output_matches", params={"output": "o", "pattern": "("}),       # invalid regex
    Check(id="c1", kind="output_type", params={"output": "o", "type": "nonsense"}),       # unknown type
    Check(id="c1", kind="output_equals", params={"output": "o"}),                         # nothing to compare
])
async def test_hostile_or_empty_checks_never_verify(check):
    s = skill(Step(id="n", action=Action.NAVIGATE, value="/x"), [check])
    pt = ProviderTask(id="t", provider="p", status=ProviderStatus.SUCCEEDED, outputs={"o": "v"},
                      steps=[StepResult(step_id="n", action="navigate", status="ok")], final_url="http://127.0.0.1/x")
    rep = await Verifier(None).verify(s, pt, {}, base_url="http://127.0.0.1")
    assert rep.status != VerificationStatus.VERIFIED


def test_yaml_alias_bomb_and_non_mapping_manifest_rejected():
    import io
    import zipfile

    from apppilot.core.errors import ValidationFailed
    from apppilot.skills.package import inspect_package

    def pkg(manifest: str, skill_yaml: str = "skill: {}\n") -> bytes:
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("pkg/manifest.yaml", manifest)
            z.writestr("pkg/skill.yaml", skill_yaml)
        return b.getvalue()

    with pytest.raises(ValidationFailed, match="alias"):
        inspect_package(pkg("a: &x [1,2]\nb: *x\n"))
    with pytest.raises(ValidationFailed, match="mappings"):
        inspect_package(pkg("- 1\n- 2\n"))


def test_cross_origin_post_is_refused_but_same_origin_and_no_origin_pass(tmp_path):
    from fastapi.testclient import TestClient

    from apppilot.api.app import create_app
    from apppilot.core.config import Settings

    st = Settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'o.sqlite').as_posix()}", data_dir=tmp_path / "d", app_env="test", _env_file=None)
    with TestClient(create_app(st)) as c:
        assert c.post("/api/v1/tasks", json={"request": "x"}, headers={"Origin": "https://evil.example"}).status_code == 403
        assert c.post("/api/v1/tasks", json={"request": "x"}, headers={"Origin": "http://localhost:3000"}).status_code != 403
        assert c.post("/api/v1/tasks", json={"request": "x"}).status_code != 403


def test_export_drops_demonstration_values_unless_opted_in():
    import io
    import zipfile

    from apppilot.skills.package import export_package
    from apppilot.skills.spec import InputSpec, TestScenario

    s = skill(Step(id="n", action=Action.NAVIGATE, value="/x"))
    s.inputs = [InputSpec(name="customer", derived_from_demo="Priya Nair <priya@example.com>")]
    s.tests = [TestScenario(id="demo", inputs={"customer": "Priya Nair"}, origin="demonstration"), TestScenario(id="gen", inputs={"customer": "x"})]

    def text(data: bytes) -> str:
        z = zipfile.ZipFile(io.BytesIO(data))
        return " ".join(z.read(n).decode() for n in z.namelist())

    assert "Priya" not in text(export_package(s)) and "gen" in text(export_package(s))
    assert "Priya" in text(export_package(s, include_demo_values=True))


def test_postcondition_and_prerequisite_validation():
    from apppilot.skills.spec import Check
    from apppilot.skills.validation import validate_skill

    good = skill(Step(id="n", action=Action.NAVIGATE, value="/x", postcondition=Check(id="p", kind="url_matches", params={"pattern": "/x"})))
    assert validate_skill(good).errors == []
    bad = skill(Step(id="n", action=Action.NAVIGATE, value="/x", postcondition=Check(id="p", kind="probe_equals", params={})))
    assert any("postcondition kind" in e for e in validate_skill(bad).errors)
    pre = skill(Step(id="n", action=Action.NAVIGATE, value="/x"))
    pre.prerequisites = ["gpu"]
    assert any("unknown prerequisites" in e for e in validate_skill(pre).errors)


def test_risk_floor_covers_test_id_press_and_destructive_navigation():
    from apppilot.skills.spec import Target
    from apppilot.skills.validation import validate_skill

    a = skill(Step(id="c", action=Action.CLICK, target=Target(test_id="delete-customer")))
    assert any("declares risk" in e for e in validate_skill(a).errors)
    b = skill(Step(id="p", action=Action.PRESS, value="Enter"))
    assert any("declares risk" in e for e in validate_skill(b).errors)
    c = skill(Step(id="n", action=Action.NAVIGATE, value="/customers/3/delete"))
    assert any("looks destructive" in e for e in validate_skill(c).errors)


@pytest.mark.asyncio
async def test_write_skill_with_only_provider_reported_checks_is_not_verified():
    s = skill(Step(id="f", action=Action.FILL, target=Target(label="Name"), value="x"),
              [Check(id="o", kind="output_present", params={"output": "name"})])
    t = ProviderTask(id="t", provider="p", status=ProviderStatus.SUCCEEDED, outputs={"name": "x"},
                     steps=[StepResult(step_id="f", action="fill", status="ok")], final_url="http://127.0.0.1/x")
    rep = await Verifier(None).verify(s, t, {}, base_url="http://127.0.0.1")
    assert rep.status == VerificationStatus.PARTIAL and "no independent evidence" in rep.human_reason


@pytest.mark.parametrize("host", ["169.254.169.254", "2852039166", "0xa9fea9fe", "169.254.43518", "0.0.0.0", "metadata.google.internal"])
def test_metadata_hosts_refused_in_all_numeric_forms(host):
    from apppilot.security.netguard import refuse_metadata_host as _refuse_metadata_host

    with pytest.raises(ValueError):
        _refuse_metadata_host(host)


def test_local_hosts_still_allowed():
    from apppilot.security.netguard import refuse_metadata_host as _refuse_metadata_host

    for h in ("127.0.0.1", "localhost", "10.0.0.5"):
        _refuse_metadata_host(h)


def test_unknown_host_header_is_rejected():
    from fastapi.testclient import TestClient

    from apppilot.api.app import create_app
    from apppilot.core.config import Settings

    st = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", app_env="test")
    with TestClient(create_app(st), base_url="http://evil.example") as c:
        assert c.get("/health").status_code == 400


def test_sensitive_inputs_are_sealed_and_roundtrip(tmp_path):
    from apppilot.orchestrator.service import Orchestrator
    from apppilot.security.secrets import SecretBox
    from apppilot.skills.spec import InputSpec

    box = SecretBox.from_settings(__import__("apppilot.core.config", fromlist=["Settings"]).Settings(_env_file=None, data_dir=tmp_path))
    o = Orchestrator.__new__(Orchestrator)
    o.secrets = box
    s = skill(Step(id="n", action=Action.NAVIGATE, value="/x"))
    s.inputs = [InputSpec(name="pin", type="string", sensitive=True), InputSpec(name="who", type="string")]
    sealed = o._seal(s, {"pin": "4321", "who": "ann"})
    assert sealed["who"] == "ann" and sealed["pin"].startswith("sealed:") and "4321" not in sealed["pin"]
    assert o._seal(s, sealed) == sealed  # idempotent
    assert o._unseal(sealed) == {"pin": "4321", "who": "ann"}


@pytest.mark.asyncio
async def test_concurrent_audit_writers_cannot_fork_the_chain(tmp_path):
    import asyncio

    from apppilot.db.audit import audit, verify_chain
    from apppilot.db.models import Base
    from apppilot.db.session import make_engine, make_sessionmaker

    eng = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'a.sqlite').as_posix()}")
    async with eng.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    sm = make_sessionmaker(eng)

    async def one(i: int) -> None:
        async with sm() as db:
            await audit(db, workspace_id="w", actor="u", action="x", subject=str(i))
            await db.commit()

    await asyncio.gather(*(one(i) for i in range(6)))
    async with sm() as db:
        assert await verify_chain(db, "w")
    await eng.dispose()


def test_url_pattern_matches_the_path_not_the_whole_string():
    from apppilot.core.util import url_pattern_matches as m

    assert m("/customers/3", "http://h/customers/3")
    assert not m("/customers", "http://h/login?next=/customers")
    assert m(r"\?next=", "http://h/login?next=/x")
    assert m("/search?q=abc", "http://h/search?q=abc")  # literal query
    assert m("localhost:8000/x", "http://localhost:8000/x")  # host + port
    assert m("^http://h/a$", "http://h/a") and not m("^http://h/b$", "http://h/a")
    assert not m("(", "http://h/a")  # invalid regex never matches, never raises


def test_trusted_hosts_accepts_comma_list_and_json(monkeypatch):
    from apppilot.core.config import Settings

    monkeypatch.setenv("TRUSTED_HOSTS", "a.example.com, b.example.com")
    assert Settings(_env_file=None).trusted_hosts == ["a.example.com", "b.example.com"]
    monkeypatch.setenv("TRUSTED_HOSTS", '["c.example.com"]')
    assert Settings(_env_file=None).trusted_hosts == ["c.example.com"]


def test_readable_target_name_decides_risk_not_test_id():
    from apppilot.skills.spec import Target

    ok = skill(Step(id="c", action=Action.CLICK, target=Target(name="Orders", test_id="nav-order-list"), risk="LOW"))
    assert not any("declares risk" in e or "implies" in e for e in validate_skill(ok).errors)
    bad = skill(Step(id="c", action=Action.CLICK, target=Target(test_id="delete-customer"), risk="LOW"))
    assert any("implies" in e or "declares risk" in e for e in validate_skill(bad).errors)


def test_sealed_marker_in_user_text_is_just_text_and_resealing_is_sticky(tmp_path):
    from apppilot.core.config import Settings
    from apppilot.orchestrator.service import Orchestrator
    from apppilot.security.secrets import SecretBox
    from apppilot.skills.spec import InputSpec

    o = Orchestrator.__new__(Orchestrator)
    o.secrets = SecretBox.from_settings(Settings(_env_file=None, data_dir=tmp_path))
    assert o._unseal({"note": "sealed:not-a-real-blob"}) == {"note": "sealed:not-a-real-blob"}
    s = skill(Step(id="n", action=Action.NAVIGATE, value="/x"))
    s.inputs = [InputSpec(name="pin", type="string")]  # a re-plan onto a skill that does not flag it
    assert o._seal(s, {"pin": "4321"}, keep={"pin"})["pin"].startswith("sealed:")


@pytest.mark.asyncio
async def test_text_check_is_inconclusive_when_page_text_was_truncated():
    from apppilot.verification.engine import Evidence

    v = Verifier(None)
    s = skill(Step(id="n", action=Action.NAVIGATE, value="/x"))
    pt = ProviderTask(id="t", provider="p", status=ProviderStatus.SUCCEEDED, outputs={}, steps=[], final_url="http://127.0.0.1/x")
    check = Check(id="c", kind="text_contains", params={"value": "Saved"})
    ev = Evidence(url="http://127.0.0.1/x", body_text="x" * 100, body_truncated=True, session=object())  # type: ignore[arg-type]
    assert (await v._check(check, {}, pt, ev, s, "http://127.0.0.1", ["127.0.0.1"])).passed is None
    ev.body_truncated = False
    assert (await v._check(check, {}, pt, ev, s, "http://127.0.0.1", ["127.0.0.1"])).passed is False
    ev.body_text = "all Saved"
    assert (await v._check(check, {}, pt, ev, s, "http://127.0.0.1", ["127.0.0.1"])).passed is True


def test_compatibility_and_dependency_rules_are_enforced():
    from apppilot.skills.spec import Compatibility, Dependency

    base = skill(Step(id="n", action=Action.NAVIGATE, value="/x"))
    assert not any("requires AppPilot" in e or "schema" in e for e in validate_skill(base).errors)
    base.compatibility = Compatibility(apppilot=">=9.0")
    assert any("requires AppPilot" in e for e in validate_skill(base).errors)
    base.compatibility = Compatibility(apppilot="soon")
    assert any("not a version range" in e for e in validate_skill(base).errors)
    base.compatibility = Compatibility(schema_version="2.0")
    assert any("not supported" in e for e in validate_skill(base).errors)
    base.compatibility = Compatibility()
    base.dependencies = [Dependency(skill_id=base.id)]
    assert any("depend on itself" in e for e in validate_skill(base).errors)


def test_risk_floor_considers_test_id_even_when_text_is_harmless_and_wider_deny_list():
    from apppilot.skills.risk import classify
    from apppilot.skills.validation import validate_skill

    s = skill(Step(id="c", action=Action.CLICK, target=Target(test_id="delete-account", text="Details"), risk="LOW", evidence=["e1"]))
    assert not validate_skill(s).ok
    for label in ("Close account", "Make payment", "Terminate contract", "Discard draft"):
        assert classify(Action.CLICK, label)[0].value == "HIGH", label


def test_id_floor_catches_camel_case_and_send_style_ids_but_not_lookalikes():
    from apppilot.skills.risk import id_floor
    from apppilot.skills.validation import validate_skill

    for ids in ("send-message", "btnDelete", "deletebtn", "sendBtn", "submit-payment"):
        assert id_floor(Action.CLICK, ids)[0].value == "HIGH", ids
    assert id_floor(Action.FILL, "customer-email")[0].value == "LOW"  # fill only stages a value
    for ids in ("nav-border-list", "postcode", "payload-view", "customer-row"):
        assert id_floor(Action.CLICK, ids)[0].value == "LOW", ids
    s = skill(Step(id="c", action=Action.CLICK, target=Target(test_id="send-message", text="Go"), risk="LOW", evidence=["e1"]))
    assert not validate_skill(s).ok


def test_extraction_applies_the_same_id_floor_as_validation():
    import apppilot.learning.extraction as ex
    from apppilot.learning.extraction import extract_skill  # noqa: F401  (import check: extraction must use id_floor)

    assert hasattr(ex, "id_floor")
