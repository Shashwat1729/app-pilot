"""Writes docs/schema/skill-spec.schema.json from the pydantic model.  Run: cd backend && uv run python ../scripts/export_schema.py"""
import json
from pathlib import Path

from apppilot.skills.spec import Skill

out = Path(__file__).resolve().parent.parent / "docs" / "schema" / "skill-spec.schema.json"
out.write_text(json.dumps(Skill.model_json_schema(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
print("wrote", out)
