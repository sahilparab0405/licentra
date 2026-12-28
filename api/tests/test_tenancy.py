import ast
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine, text

from app.core import tenancy
from app.core.tenancy import (
    ORG_CONTEXT_SETTING,
    USER_CONTEXT_SETTING,
    apply_transaction_context,
    normalize_context_id,
    tenant_begin,
    tenant_connect,
)


class _FakeTransaction:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.is_active = True
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True
        self.is_active = False
        self._events.append("commit")

    def rollback(self) -> None:
        self.rolled_back = True
        self.is_active = False
        self._events.append("rollback")


class _FakeConnection:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.executed: list[tuple[str, dict[str, Any] | None]] = []
        self.closed = False
        self.transactions: list[_FakeTransaction] = []

    def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> None:
        sql = str(stmt)
        self.executed.append((sql, params))
        self.events.append(f"exec:{sql}")

    def begin(self) -> _FakeTransaction:
        tx = _FakeTransaction(self.events)
        self.transactions.append(tx)
        self.events.append("begin")
        return tx


class _FakeEngine:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.connections: list[_FakeConnection] = []
        self.begin_entered = 0
        self.connect_entered = 0

    @contextmanager
    def begin(self) -> Any:
        self.begin_entered += 1
        conn = _FakeConnection(self.events)
        self.connections.append(conn)
        tx = conn.begin()
        try:
            yield conn
        except BaseException:
            if tx.is_active:
                tx.rollback()
            raise
        else:
            if tx.is_active:
                tx.commit()
        finally:
            conn.closed = True
            self.events.append("close")

    @contextmanager
    def connect(self) -> Any:
        self.connect_entered += 1
        conn = _FakeConnection(self.events)
        self.connections.append(conn)
        try:
            yield conn
        finally:
            conn.closed = True
            self.events.append("close")


def test_normalize_context_id_canonical_uuid_and_none() -> None:
    sample = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert normalize_context_id(None) == ""
    assert normalize_context_id(sample) == str(sample)
    assert normalize_context_id(str(sample).upper()) == str(sample)
    assert normalize_context_id(sample.hex) == str(sample)


@pytest.mark.parametrize(
    "bad_value",
    [
        "",
        "   ",
        "not-a-uuid",
        " 12345678-1234-5678-1234-567812345678",
        "12345678-1234-5678-1234-567812345678 ",
        "12345678-1234-5678-1234-567812345678'; DROP TABLE users; --",
        12345,
        True,
        object(),
    ],
)
def test_normalize_context_id_rejects_invalid_values(bad_value: object) -> None:
    with pytest.raises(ValueError):
        normalize_context_id(bad_value, name=ORG_CONTEXT_SETTING)  # type: ignore[arg-type]


def test_invalid_uuid_rejected_before_opening_connection() -> None:
    engine = _FakeEngine()
    with pytest.raises(ValueError, match=ORG_CONTEXT_SETTING):
        with tenant_begin(engine, org_id="bad-org", user_id=None):  # type: ignore[arg-type]
            pytest.fail("Should not enter tenant_begin body with invalid org_id")
    with pytest.raises(ValueError, match=USER_CONTEXT_SETTING):
        with tenant_connect(engine, org_id=None, user_id="bad-user"):  # type: ignore[arg-type]
            pytest.fail("Should not enter tenant_connect body with invalid user_id")
    assert engine.begin_entered == 0
    assert engine.connect_entered == 0


def test_tenant_begin_sets_both_local_params_first_and_commits() -> None:
    fake_engine = _FakeEngine()
    engine = cast(Engine, fake_engine)
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()

    with tenant_begin(engine, org_id=str(org_id).upper(), user_id=user_id) as conn:
        conn.execute(text("SELECT 1"))

    assert fake_engine.begin_entered == 1
    fake_conn = fake_engine.connections[0]
    assert fake_conn.closed is True
    assert len(fake_conn.executed) == 3

    sql0, p0 = fake_conn.executed[0]
    sql1, p1 = fake_conn.executed[1]
    assert sql0 == "SELECT set_config('app.org_id', :value, true)"
    assert p0 == {"value": str(org_id)}
    assert str(org_id) not in sql0
    assert sql1 == "SELECT set_config('app.user_id', :value, true)"
    assert p1 == {"value": str(user_id)}
    assert str(user_id) not in sql1
    assert fake_conn.executed[2][0] == "SELECT 1"

    assert fake_conn.transactions[0].committed is True
    assert fake_conn.transactions[0].rolled_back is False
    assert fake_engine.events == [
        "begin",
        "exec:SELECT set_config('app.org_id', :value, true)",
        "exec:SELECT set_config('app.user_id', :value, true)",
        "exec:SELECT 1",
        "commit",
        "close",
    ]


def test_tenant_begin_normalizes_none_to_empty_string_and_rolls_back_on_error() -> None:
    fake_engine = _FakeEngine()
    with pytest.raises(RuntimeError, match="boom"):
        with tenant_begin(cast(Engine, fake_engine), org_id=None, user_id=None) as conn:
            conn.execute(text("SELECT 1"))
            raise RuntimeError("boom")

    fake_conn = fake_engine.connections[0]
    assert fake_conn.executed[0] == (
        "SELECT set_config('app.org_id', :value, true)",
        {"value": ""},
    )
    assert fake_conn.executed[1] == (
        "SELECT set_config('app.user_id', :value, true)",
        {"value": ""},
    )
    assert fake_conn.transactions[0].committed is False
    assert fake_conn.transactions[0].rolled_back is True
    assert fake_conn.closed is True


def test_tenant_connect_rolls_back_on_normal_exit_and_never_commits() -> None:
    fake_engine = _FakeEngine()
    org_id = uuid.uuid4()

    with tenant_connect(cast(Engine, fake_engine), org_id=org_id, user_id=None) as conn:
        conn.execute(text("SELECT 1"))

    assert fake_engine.connect_entered == 1
    fake_conn = fake_engine.connections[0]
    assert fake_conn.executed[0] == (
        "SELECT set_config('app.org_id', :value, true)",
        {"value": str(org_id)},
    )
    assert fake_conn.executed[1] == (
        "SELECT set_config('app.user_id', :value, true)",
        {"value": ""},
    )
    assert fake_conn.transactions[0].committed is False
    assert fake_conn.transactions[0].rolled_back is True
    assert fake_conn.transactions[0].is_active is False
    assert fake_conn.closed is True


def test_tenant_connect_rolls_back_and_closes_on_exception() -> None:
    fake_engine = _FakeEngine()
    with pytest.raises(RuntimeError, match="read-fail"):
        with tenant_connect(cast(Engine, fake_engine), org_id=None, user_id=uuid.uuid4()) as conn:
            conn.execute(text("SELECT 1"))
            raise RuntimeError("read-fail")

    fake_conn = fake_engine.connections[0]
    assert fake_conn.transactions[0].committed is False
    assert fake_conn.transactions[0].rolled_back is True
    assert fake_conn.transactions[0].is_active is False
    assert fake_conn.closed is True


def test_apply_transaction_context_never_commits_or_rolls_back() -> None:
    events: list[str] = []
    fake_conn = _FakeConnection(events)
    tx = fake_conn.begin()
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()

    apply_transaction_context(fake_conn, org_id=org_id, user_id=user_id)  # type: ignore[arg-type]

    assert tx.is_active is True
    assert tx.committed is False
    assert tx.rolled_back is False
    assert fake_conn.executed == [
        ("SELECT set_config('app.org_id', :value, true)", {"value": str(org_id)}),
        ("SELECT set_config('app.user_id', :value, true)", {"value": str(user_id)}),
    ]


def test_tenancy_module_has_no_contextvar_or_session_level_set() -> None:
    source_path = Path(tenancy.__file__)
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".")[0])

    assert "contextvars" not in imported_roots
    assert "SET app." not in source
    assert "set_config('app.org_id', :value, false)" not in source
    assert "set_config('app.user_id', :value, false)" not in source
