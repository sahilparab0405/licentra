import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE
from app.core.security import SESSION_COOKIE_NAME, hash_token
from app.jobs import queue
from app.jobs.schemas import ClaimedJob, JobResponse, JobStage, JobStatus
from app.jobs.worker import EmbeddedJobWorker
from app.main import create_app
from app.modules.identity.permissions import Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)

_ORIGIN = "http://localhost:5173"
_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra_test"
_SECRET_KEY = "test-secret-key-at-least-32-chars-long"
_PROXY_SECRET = "test-proxy-secret-value"


def _make_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "database_url": _DB_URL,
        "app_origin": _ORIGIN,
        "secret_key": _SECRET_KEY,
    }
    data.update(overrides)
    return Settings(**data)  # type: ignore[arg-type]


def _make_demo_settings(**overrides: object) -> Settings:
    return _make_settings(
        deployment_profile="demo",
        demo_enabled=True,
        uploads_enabled=False,
        registration_enabled=False,
        ai_provider="fixture",
        proxy_shared_secret=_PROXY_SECRET,
        **overrides,
    )


def _make_full_settings(**overrides: object) -> Settings:
    return _make_settings(
        deployment_profile="full",
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,
        **overrides,
    )


def _fake_engine() -> tuple[MagicMock, MagicMock]:
    engine = MagicMock()
    conn = MagicMock()
    tx = MagicMock()
    tx.is_active = True
    conn.begin.return_value = tx
    engine.connect.return_value.__enter__.return_value = conn
    engine.begin.return_value.__enter__.return_value = conn
    return engine, conn


def _session_fixtures(
    *,
    role: Role = Role.VIEWER,
    is_demo: bool = False,
) -> tuple[str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord]:
    now = datetime.now(UTC)
    raw_token = "t" * 43
    token_hash = hash_token(raw_token)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Test Org",
        timezone="UTC",
        is_demo=is_demo,
        expires_at=now + timedelta(hours=24) if is_demo else None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=token_hash,
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
        user_id=uuid.uuid4(),
        email="member@example.com",
        display_name="Member",
        is_active=True,
    )
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=is_demo,
        org_expires_at=org.expires_at,
        role=role.value,
        created_at=now,
    )
    return raw_token, sess, org, mem


def _job_response(org_id: uuid.UUID, **overrides: object) -> JobResponse:
    now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
    data: dict[str, object] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "type": "custom_extensible_job",
        "status": JobStatus.QUEUED,
        "stage": None,
        "attempts": 0,
        "max_attempts": 4,
        "run_after": now,
        "last_error_code": None,
        "started_at": None,
        "finished_at": None,
        "created_at": now,
    }
    data.update(overrides)
    return JobResponse(**data)  # type: ignore[arg-type]


def _iter_routes(routes: list[object]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for route in routes:
        orig_router = getattr(route, "original_router", None)
        if orig_router is not None:
            pairs.extend(_iter_routes(list(getattr(orig_router, "routes", ()))))
            continue
        path = getattr(route, "path", "")
        methods: set[str] = getattr(route, "methods", set())
        if path.startswith("/api/v1/jobs"):
            for method in sorted(methods):
                pairs.append((method, path))
    return pairs


def test_job_route_registered_once_get_only() -> None:
    engine, _conn = _fake_engine()
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )
    job_pairs = _iter_routes(list(app.routes))
    assert job_pairs == [("GET", "/api/v1/jobs/{job_id}")]

    job_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/jobs")
    }
    assert job_paths == {"/api/v1/jobs/{job_id}": ["get"]}


@pytest.mark.parametrize(
    ("role", "is_demo"),
    [
        (Role.OWNER, False),
        (Role.ADMIN, False),
        (Role.RIGHTS_REVIEWER, False),
        (Role.MANAGER, False),
        (Role.VIEWER, False),
        (Role.VIEWER, True),
    ],
)
def test_get_job_allows_active_org_members_and_redacts_internal_fields(
    role: Role,
    is_demo: bool,
) -> None:
    engine, _conn = _fake_engine()
    raw_token, sess, org, mem = _session_fixtures(role=role, is_demo=is_demo)
    job = _job_response(org.id, stage=None, status=JobStatus.QUEUED)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        TestClient(app, base_url=_ORIGIN) as client,
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.jobs.queue.get_job_by_id", return_value=job) as mock_get,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        resp = client.get(f"/api/v1/jobs/{job.id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == str(job.id)
    assert body["org_id"] == str(org.id)
    assert body["type"] == "custom_extensible_job"
    assert body["status"] == "queued"
    assert body["stage"] is None
    for forbidden in ("lease_token", "payload", "dedupe_key", "locked_until", "heartbeat_at"):
        assert forbidden not in body
    assert mock_get.call_args.kwargs == {"org_id": org.id, "job_id": job.id}


def test_get_job_unauth_401_and_missing_or_cross_tenant_404() -> None:
    engine, _conn = _fake_engine()
    raw_token, sess, org, mem = _session_fixtures(role=Role.VIEWER)
    missing_id = uuid.uuid4()
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with TestClient(app, base_url=_ORIGIN) as client:
        unauth = client.get(f"/api/v1/jobs/{missing_id}")
        assert unauth.status_code == 401
        assert unauth.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        with (
            patch(
                "app.modules.identity.repository.get_active_session_by_token_hash",
                return_value=sess,
            ),
            patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
            patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
            patch("app.jobs.queue.get_job_by_id", return_value=None) as mock_get,
        ):
            not_found = client.get(f"/api/v1/jobs/{missing_id}")

    assert not_found.status_code == 404
    assert not_found.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert not_found.json()["code"] == "job_not_found"
    assert mock_get.call_args.kwargs == {"org_id": org.id, "job_id": missing_id}


def test_get_job_by_id_maps_explicit_columns() -> None:
    conn = MagicMock()
    now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
    job_id = uuid.uuid4()
    org_id = uuid.uuid4()
    res = MagicMock()
    res.one_or_none.return_value = (
        job_id,
        org_id,
        "process_document",
        "running",
        "validate",
        1,
        4,
        now,
        None,
        now,
        None,
        now,
    )
    conn.execute.return_value = res

    found = queue.get_job_by_id(conn, org_id=org_id, job_id=job_id)
    assert found is not None
    assert found.id == job_id
    assert found.status is JobStatus.RUNNING
    assert found.stage is JobStage.VALIDATE

    res.one_or_none.return_value = None
    assert queue.get_job_by_id(conn, org_id=org_id, job_id=job_id) is None


def test_lifespan_worker_mode_gating_and_shutdown_order() -> None:
    # Injected engine (unit-test pattern) does not auto-spawn a background worker.
    injected_engine, _injected_conn = _fake_engine()
    app_inj = create_app(
        settings=_make_full_settings(),
        engine=injected_engine,
        startup_check=lambda _e: None,
    )
    with patch("app.jobs.queue.claim_next_job") as mock_claim:
        with TestClient(app_inj, base_url=_ORIGIN):
            assert app_inj.state.job_worker is None
        mock_claim.assert_not_called()

    # local, demo, and full+WORKER_MODE=off stay off even when owns_engine=True.
    for settings in (
        _make_settings(),
        _make_demo_settings(),
        _make_full_settings(worker_mode="off"),
    ):
        owned_off, _owned_off_conn = _fake_engine()
        with (
            patch("app.main.load_settings", return_value=settings),
            patch("app.main.create_db_engine", return_value=owned_off),
            patch("app.jobs.queue.claim_next_job") as mock_claim,
        ):
            app_off = create_app(startup_check=lambda _e: None)
            with TestClient(app_off, base_url=_ORIGIN):
                worker: EmbeddedJobWorker = app_off.state.job_worker
                assert worker.is_running is False
            mock_claim.assert_not_called()
            assert app_off.state.job_worker is None

    # full default (embedded) starts after startup_check and stops before engine.dispose().
    events: list[str] = []

    def _rec_start() -> bool:
        events.append("worker_start")
        return True

    def _rec_stop() -> None:
        events.append("worker_stop")

    def _rec_dispose() -> None:
        events.append("engine_dispose")

    mock_worker = MagicMock(spec=EmbeddedJobWorker)
    mock_worker.start.side_effect = _rec_start
    mock_worker.stop.side_effect = _rec_stop
    owned_engine, _owned_conn = _fake_engine()
    owned_engine.dispose.side_effect = _rec_dispose

    def _startup_ok(_eng: object) -> None:
        events.append("startup_check")

    with (
        patch("app.main.load_settings", return_value=_make_full_settings()),
        patch("app.main.create_db_engine", return_value=owned_engine),
        patch("app.main.EmbeddedJobWorker", return_value=mock_worker),
    ):
        app_full = create_app(startup_check=_startup_ok)
        with TestClient(app_full, base_url=_ORIGIN):
            events.append("serving")
        assert app_full.state.job_worker is None

    assert events == ["startup_check", "worker_start", "serving", "worker_stop", "engine_dispose"]

    # Failed startup_check must not start the worker.
    fail_worker = MagicMock(spec=EmbeddedJobWorker)
    engine_fail, _conn_fail = _fake_engine()
    app_fail = create_app(
        settings=_make_full_settings(),
        engine=engine_fail,
        job_worker=fail_worker,
        startup_check=lambda _e: (_ for _ in ()).throw(RuntimeError("bad role")),
    )
    with pytest.raises(RuntimeError, match="bad role"), TestClient(app_fail, base_url=_ORIGIN):
        pass
    fail_worker.start.assert_not_called()
    fail_worker.stop.assert_not_called()
    assert app_fail.state.job_worker is fail_worker


def test_lifespan_empty_handler_registry_still_claims_and_fails_unknown_type() -> None:
    """Clarification: empty {} handler registry does not prevent claiming jobs."""
    owned_engine, _owned_conn = _fake_engine()
    claimed = ClaimedJob(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        type="unregistered_type",
        payload={"document_id": str(uuid.uuid4())},
        stage=None,
        attempts=1,
        max_attempts=4,
        lease_token=uuid.uuid4(),
        locked_until=datetime.now(UTC) + timedelta(seconds=120),
    )
    with (
        patch("app.main.load_settings", return_value=_make_full_settings(worker_mode="off")),
        patch("app.main.create_db_engine", return_value=owned_engine),
    ):
        app = create_app(startup_check=lambda _e: None)
        with TestClient(app, base_url=_ORIGIN):
            worker: EmbeddedJobWorker = app.state.job_worker
            with (
                patch("app.jobs.queue.claim_next_job", return_value=claimed),
                patch(
                    "app.jobs.queue.fail_or_retry_job",
                    return_value=JobStatus.FAILED,
                ) as mock_fail,
            ):
                assert worker.run_once() is True

    assert mock_fail.call_args.kwargs["error_code"] == "unknown_job_type"
    assert mock_fail.call_args.kwargs["permanent"] is True
