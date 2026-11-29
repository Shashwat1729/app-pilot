from datetime import date

from apppilot.skills.matching import Candidate, rank, reliability
from apppilot.skills.params import resolve
from apppilot.skills.spec import Action, AppRef, Execution, InputSpec, Skill, Step


def mk(slug, name, desc, app="mini-crm", inputs=None):
    return Skill(id=slug, name=name, description=desc, applications=[AppRef(id=app)], inputs=inputs or [],
                 intent_phrases=[name],
                 execution=Execution(steps=[Step(id="nav", action=Action.NAVIGATE, value="/", evidence=["e"])]))


def test_ranking_prefers_relevant_skill_and_explains():
    a = mk("process-enquiry", "Process customer enquiry", "Find an enquiry, categorize it and update the status")
    b = mk("compare-products", "Compare products", "Compare two catalogue products", app="product-catalogue")
    r = rank("update the status of the enquiry for Priya", [Candidate(a, "process-enquiry", "v1"), Candidate(b, "compare-products", "v2")], application="mini-crm")
    assert r[0].candidate.skill_slug == "process-enquiry" and r[0].score > 0.4
    assert r[1].excluded and "built for" in r[1].explanation
    assert "reliability" in r[0].components


def test_reliability_shrinks_with_few_samples():
    assert reliability(0, 0) == 0.5 and reliability(1, 1) < reliability(50, 50) < 1.0


def test_param_resolution_and_missing():
    s = mk("process-enquiry", "Process", "x", inputs=[
        InputSpec(name="customer_name", derived_from_demo="Priya Nair"),
        InputSpec(name="status", type="enum", enum=["Pending", "In progress", "Resolved"]),
        InputSpec(name="note", description="Note", required=True)])
    r = resolve(s, 'Mark the enquiry for Daniel Okafor as resolved with the note "Refund issued"')
    assert r.values == {"customer_name": "Daniel Okafor", "status": "Resolved", "note": "Refund issued"} and not r.missing
    r2 = resolve(s, "Please handle the enquiry for Mei Chen")
    assert r2.values["customer_name"] == "Mei Chen" and set(r2.missing) == {"status", "note"}


def test_date_phrase():
    s = mk("x-skill", "Xylo", "y", inputs=[InputSpec(name="since", type="date")])
    assert resolve(s, "pending enquiries from yesterday", today=date(2025, 3, 15)).values["since"] == "2025-03-14"


# ---- optional semantic component ---------------------------------------------------------------
import pytest  # noqa: E402

from apppilot.skills.matching import semantic_scores  # noqa: E402


class FakeEmbedder:
    """Maps paraphrase words onto shared concept axes, as a real embedding model would."""
    CONCEPTS = {"ticket": 0, "enquiry": 0, "issue": 0, "handle": 1, "process": 1, "resolve": 1, "invoice": 2, "bill": 2}

    async def embed(self, texts):
        out = []
        for t in texts:
            v = [0.0, 0.0, 0.0]
            for w in t.lower().split():
                if w in self.CONCEPTS:
                    v[self.CONCEPTS[w]] += 1
            out.append(v)
        return out


class BrokenEmbedder:
    async def embed(self, texts):
        raise RuntimeError("model missing")


@pytest.mark.asyncio
async def test_semantic_matches_paraphrase_without_shared_words_and_degrades_safely():
    from tests.test_skill_service import mk
    cand = Candidate(skill=mk(), skill_slug="demo-skill", version_id="v1")
    cand.skill.name, cand.skill.description = "Process enquiry", "Handle an enquiry"
    query = "resolve that ticket issue"  # no lexical overlap with the skill text
    assert not rank(query, [cand])[0].relevant
    sem = await semantic_scores(FakeEmbedder(), query, [cand])
    r = rank(query, [cand], semantic=sem)[0]
    assert r.relevant and r.components["semantic"] > 0.55 and "embedding similarity" in r.explanation
    assert await semantic_scores(BrokenEmbedder(), query, [cand]) is None  # → caller falls back to lexical
