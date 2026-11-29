import json
from pathlib import Path

from apppilot.skills.spec import Skill


def test_committed_schema_matches_model():
    p = Path(__file__).resolve().parents[2] / "docs" / "schema" / "skill-spec.schema.json"
    assert json.loads(p.read_text(encoding="utf-8")) == json.loads(json.dumps(Skill.model_json_schema())), \
        "run `cd backend && uv run python ../scripts/export_schema.py`"
