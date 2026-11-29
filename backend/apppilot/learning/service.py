"""Learning service: demonstration → draft skill → validation on unseen inputs → TESTED.

A skill is promoted to TESTED only if every generated scenario passes *independent verification*
(and, when an application adapter exists, its outputs equal the application's ground truth).
Without an adapter or user-supplied inputs only the demonstration-replay scenario can run, which is
reported as weak evidence rather than success on unseen data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.core.errors import Conflict, NotFound
from apppilot.core.util import utcnow
from apppilot.db import models as m
from apppilot.db.usage import model_spend_usd, model_usage
from apppilot.execution.interfaces import ExecutionProvider, ProviderStatus, TaskRequest
from apppilot.learning.adapters import ApplicationAdapter
from apppilot.learning.extraction import ExtractionOptions, ExtractionReport, extract_skill
from apppilot.security.permissions import enforce, evaluate
from apppilot.skills.service import SkillService
from apppilot.skills.spec import Skill, TestScenario
from apppilot.traces.schema import Trace
from apppilot.verification.engine import VerificationStatus, Verifier


@dataclass
class ScenarioResult:
    id: str
    origin: str
    passed: bool
    detail: str
    inputs: dict[str, Any]
    verification: str = "UNVERIFIED"
    ground_truth_match: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class ValidationReport:
    passed: bool
    results: list[ScenarioResult] = field(default_factory=list)
    unseen_tested: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "unseen_tested": self.unseen_tested, "warnings": self.warnings,
                "results": [r.to_dict() for r in self.results], "at": utcnow().isoformat()}


class LearningService:
    def __init__(self, db: AsyncSession, ws: str, user: str, provider: ExecutionProvider, verifier: Verifier,
                 adapter: ApplicationAdapter | None = None, moss_budget_usd: float | None = None) -> None:
        self.moss_budget_usd = moss_budget_usd
        self._model_calls: list[dict[str, Any]] = []  # saved after the browser runs, so no write transaction spans them
        self.db, self.ws, self.user = db, ws, user
        self.provider, self.verifier, self.adapter = provider, verifier, adapter
        self.skills = SkillService(db, ws, user)

    async def learn_from_trace(self, trace: Trace, opts: ExtractionOptions, *, mode: str = "browser",
                               demonstration: m.Demonstration | None = None) -> tuple[m.Demonstration, m.SkillVersion, ExtractionReport]:
        """Pass `demonstration` to attach the skill to an existing row so provenance never points at a deleted record."""
        skill, rep = extract_skill(trace, opts)
        demo = demonstration or m.Demonstration(workspace_id=self.ws, application_slug=opts.application_id, mode=mode, intent=trace.intent or opts.name)
        demo.status, demo.trace_hash, demo.event_count = "EXTRACTED", trace.content_hash(), len(trace.events)
        demo.extraction_report = dict(rep.__dict__) if hasattr(rep, "__dict__") else {}
        self.db.add(demo)
        await self.db.flush()
        skill.provenance.demonstration_id = demo.id
        _, v = await self.skills.create_draft(skill, change="extracted from demonstration")
        demo.skill_version_id = v.id
        return demo, v, rep

    async def _app(self, slug: str) -> m.Application:
        a = (await self.db.execute(select(m.Application).where(m.Application.workspace_id == self.ws, m.Application.slug == slug))).scalar_one_or_none()
        if not a:
            raise NotFound(f"application '{slug}' is not registered")
        return a

    async def validate(self, version_id: str, *, extra_inputs: list[dict[str, Any]] | None = None, unseen: int = 2,
                       approved_steps: set[str] | None = None, allow_replay_only: bool = False) -> ValidationReport:
        """`approved_steps` are HIGH-risk/irreversible step ids a human approved for this validation.
        They are granted automatically ONLY inside a resettable demo sandbox; on any other application the
        caller must pass them (the API records that as an Approval). `allow_replay_only` lets a human accept
        a skill that was only replayed on its own demonstration (weak evidence, recorded as such)."""
        _, ver = await self.skills.get_version(version_id)
        if ver.status not in {"DRAFT", "VALIDATING", "TESTED"}:  # never run a browser suite whose result cannot be recorded
            raise Conflict(f"version is {ver.status}; only DRAFT/TESTED versions can be validated")
        spec_hash = ver.spec_hash
        skill = Skill.model_validate(ver.spec)
        app = await self._app(skill.applications[0].id if skill.applications else "")
        allowed = list(app.allowed_domains) or [urlparse(app.base_url).hostname or ""]
        # validation drives the real application, so it needs the same grant as a task (step approvals are handled below)
        enforce(evaluate(skill, granted=app.granted_permissions, allowed_domains=app.allowed_domains,
                         base_url_host=urlparse(app.base_url).hostname))
        was_reset = bool(app.is_demo and self.adapter and await self.adapter.reset(app.base_url))
        sandbox = was_reset
        grant = {s.id for s in skill.execution.steps if s.risk.rank >= 2 or s.irreversible} if sandbox else set(approved_steps or ())
        scenarios: list[TestScenario] = list(skill.tests)
        demo_inputs = scenarios[0].inputs if scenarios else {}
        if self.adapter and sandbox:  # never invent records on a real application
            for k, row in enumerate(await self.adapter.unseen_inputs(skill, app.base_url, demo_inputs, unseen)):
                scenarios.append(TestScenario(id=f"unseen_{k + 1}", description="generated from an unseen application record", inputs=row, origin="generated"))
        for k, row in enumerate(extra_inputs or []):
            scenarios.append(TestScenario(id=f"user_{k + 1}", description="supplied by the user", inputs=row, origin="user"))
        rep = ValidationReport(passed=False)
        if not was_reset:
            rep.warnings.append("The application sandbox could not be reset; the demonstration replay may be state-dependent "
                                "because the original recording already changed that record.")
        if not any(s.origin in {"generated", "user"} for s in scenarios):
            rep.warnings.append("No unseen-input scenarios could be generated (no application adapter and no user inputs). "
                                "Only the demonstration replay was tested, which does not prove generalisation.")
        try:
            for sc in scenarios:
                rep.results.append(await self._run_one(skill, sc, app.base_url, allowed, grant))
        except BaseException:
            if sandbox and self.adapter:  # an aborted validation must not leave the demo sandbox dirty
                await self.adapter.reset(app.base_url)
            raise
        for call in self._model_calls:
            self.db.add(model_usage(self.ws, None, "verification", call))
        self._model_calls = []
        rep.unseen_tested = sum(1 for r in rep.results if r.origin in {"generated", "user"} and r.passed)
        all_ok = bool(rep.results) and all(r.passed for r in rep.results)
        if all_ok and rep.unseen_tested == 0 and not allow_replay_only:
            rep.warnings.append("Not promoted: no unseen-input scenario passed. Supply test inputs, or explicitly accept replay-only evidence.")
        rep.passed = all_ok and (rep.unseen_tested > 0 or allow_replay_only)
        if rep.passed and rep.unseen_tested == 0:
            rep.warnings.append("WEAK EVIDENCE: promoted on demonstration replay only (accepted by a human).")
        for r in rep.results:
            trow = (await self.db.execute(select(m.SkillTest).where(m.SkillTest.version_id == version_id, m.SkillTest.scenario_id == r.id))).scalar_one_or_none()
            if trow is None:
                trow = m.SkillTest(version_id=version_id, scenario_id=r.id, inputs=r.inputs, origin=r.origin)
                self.db.add(trow)
            trow.last_status, trow.last_run_at, trow.last_detail = ("PASSED" if r.passed else "FAILED"), utcnow(), r.to_dict()
        if sandbox and self.adapter:
            await self.adapter.reset(app.base_url)  # leave the demo sandbox as we found it (seed state)
        _, now = await self.skills.get_version(version_id)
        await self.db.refresh(now)  # the identity map may hold a stale copy; read what is really stored
        if now.spec_hash != spec_hash:  # edited while the suite ran: the result belongs to a different spec
            raise Conflict("the skill was edited during validation; re-run validation on the current version")
        await self.skills.record_validation(version_id, passed=rep.passed, report=rep.to_dict())
        return rep

    async def _run_one(self, skill: Skill, sc: TestScenario, base_url: str, allowed: list[str], grant: set[str]) -> ScenarioResult:
        req = TaskRequest(skill=skill, inputs=sc.inputs, base_url=base_url, allowed_hosts=allowed, approved_step_ids=sorted(grant), timeout_s=120)
        pt = await self.provider.create_task(req)
        pt = await self.provider.wait_for_completion(pt.id, 150)
        if pt.status != ProviderStatus.SUCCEEDED:
            return ScenarioResult(sc.id, sc.origin, False, f"run {pt.status.value}: {pt.error}", sc.inputs)
        allow_model = True
        if self.moss_budget_usd is not None:
            unsaved = sum(c.get("cost_usd") or 0 for c in self._model_calls)
            allow_model = await model_spend_usd(self.db, self.ws) + unsaved < self.moss_budget_usd
        vr = await self.verifier.verify(skill, pt, sc.inputs, base_url=base_url, allowed_hosts=allowed, allow_model=allow_model)
        self._model_calls += vr.model_calls
        ok = vr.status == VerificationStatus.VERIFIED
        detail = "independently verified" if ok else f"verification {vr.status.value}: {vr.human_reason}"
        gt: bool | None = None
        expected = dict(sc.expected_outputs)
        if self.adapter and sc.origin != "demonstration":
            expected = {**(await self.adapter.ground_truth(skill, base_url, sc.inputs)), **expected}
        if expected:
            mism = {k: (pt.outputs.get(k), v) for k, v in expected.items() if str(pt.outputs.get(k)) != str(v)}
            gt = not mism
            if mism:
                ok, detail = False, f"outputs differ from expected/ground truth: {mism}"
        return ScenarioResult(sc.id, sc.origin, ok, detail, sc.inputs, vr.status.value, gt)
