"""Alembic must produce exactly the schema the ORM models describe (no drift between migrations and models)."""
import os
import subprocess
import sys

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from apppilot.db.models import Base


def test_migrations_match_models(tmp_path):
    db = tmp_path / "m.sqlite"
    env = {**os.environ, "ALEMBIC_URL": f"sqlite+aiosqlite:///{db.as_posix()}"}
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
    eng = create_engine(f"sqlite:///{db.as_posix()}")
    with eng.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": False, "render_as_batch": True}), Base.metadata)
    eng.dispose()
    assert diff == [], f"models and migrations drifted: {diff[:5]}"
