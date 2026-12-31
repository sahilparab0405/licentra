import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import pytest

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0008_claim_next_job.py"
)


@dataclass
class _CapturedSQL:
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0008", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_0008_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0008_claim_next_job"
    assert mig.down_revision == "0007_jobs"


def test_migration_0008_upgrade_and_downgrade_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    mig = _load_migration()
    up = _CapturedSQL()
    monkeypatch.setattr(mig, "_require_dispatch_set_role", lambda: None)
    monkeypatch.setattr(mig.op, "execute", up.sql.append)
    mig.upgrade()

    assert up.sql[0] == "GRANT CREATE ON SCHEMA public TO licentra_dispatch"
    assert up.sql[1] == "SET LOCAL ROLE licentra_dispatch"
    fn_sql = up.sql[2]
    assert "CREATE FUNCTION public.claim_next_job(p_lease_seconds integer DEFAULT 120)" in fn_sql
    assert "SECURITY DEFINER" in fn_sql
    assert "SET search_path = pg_catalog, pg_temp" in fn_sql
    assert "FOR UPDATE OF j SKIP LOCKED" in fn_sql
    assert "lease_expired_max_attempts" in fn_sql
    assert "max_attempts_exceeded" in fn_sql
    code_lines = [line for line in fn_sql.splitlines() if not line.lstrip().startswith("--")]
    code_only = "\n".join(code_lines)
    assert "RETURNING" not in code_only
    assert "org_id =" not in fn_sql.split("UPDATE public.jobs", 1)[1]
    assert up.sql[3:] == [
        "REVOKE ALL ON FUNCTION public.claim_next_job(integer) FROM PUBLIC",
        "GRANT EXECUTE ON FUNCTION public.claim_next_job(integer) TO licentra_app",
        "RESET ROLE",
        "REVOKE CREATE ON SCHEMA public FROM licentra_dispatch",
    ]

    down = _CapturedSQL()
    monkeypatch.setattr(mig.op, "execute", down.sql.append)
    mig.downgrade()
    assert down.sql == [
        "SET LOCAL ROLE licentra_dispatch",
        "REVOKE EXECUTE ON FUNCTION public.claim_next_job(integer) FROM licentra_app",
        "DROP FUNCTION IF EXISTS public.claim_next_job(integer)",
        "RESET ROLE",
    ]


def test_claim_function_only_updates_dispatch_granted_columns() -> None:
    mig = _load_migration()
    fn_sql: str = mig._CLAIM_NEXT_JOB_SQL
    allowed_cols = {
        "status",
        "attempts",
        "lease_token",
        "locked_until",
        "last_error_code",
        "started_at",
        "finished_at",
    }
    updates = fn_sql.split("UPDATE public.jobs AS j\n")[1:]
    assert len(updates) == 2
    for chunk in updates:
        set_block = chunk.split("SET ", 1)[1].split("WHERE ", 1)[0]
        for line in set_block.splitlines():
            stripped = line.strip()
            if "=" in stripped and not stripped.startswith(("WHEN ", "ELSE ", "END")):
                col = stripped.split("=", 1)[0].strip()
                assert col in allowed_cols, f"Unexpected updated column: {col}"
