import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import Connection, Engine, delete, insert, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.core.db import create_db_engine, verify_runtime_role
from app.core.security import generate_opaque_token, hash_password, hash_token
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.identity.models import Invite, Membership, Organization, Session, User
from app.modules.identity.permissions import ALL_ROLES

pytestmark = pytest.mark.postgres


def _app_engine() -> Engine:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run PostgreSQL org/membership DB tests.")
    return create_db_engine(url)


def _insert_user(conn: Connection, *, label: str = "user") -> uuid.UUID:
    user_id = uuid.uuid4()
    conn.execute(
        insert(User).values(
            id=user_id,
            email=f"{label}.{uuid.uuid4().hex[:10]}@example.com",
            display_name=f"Test {label}",
            password_hash=hash_password("StrongTestPass!123"),
        )
    )
    return user_id


def test_org_tables_owned_by_owner_no_sequences_and_runtime_privs() -> None:
    engine = _app_engine()
    try:
        verify_runtime_role(engine)
        with engine.connect() as conn:
            owner_rows = conn.execute(
                text(
                    "SELECT tablename, tableowner FROM pg_tables "
                    "WHERE schemaname = 'public' "
                    "AND tablename IN ('organizations', 'memberships', 'invites')"
                )
            ).all()
            owners: dict[str, str] = {str(row[0]): str(row[1]) for row in owner_rows}
            assert owners == {
                "organizations": "licentra_owner",
                "memberships": "licentra_owner",
                "invites": "licentra_owner",
            }

            sequences = (
                conn.execute(
                    text(
                        "SELECT seq.relname FROM pg_class seq "
                        "JOIN pg_namespace seq_ns ON seq_ns.oid = seq.relnamespace "
                        "JOIN pg_depend dep ON dep.objid = seq.oid "
                        "JOIN pg_class tbl ON tbl.oid = dep.refobjid "
                        "JOIN pg_namespace tbl_ns ON tbl_ns.oid = tbl.relnamespace "
                        "WHERE seq.relkind = 'S' "
                        "AND seq_ns.nspname = 'public' "
                        "AND dep.classid = 'pg_class'::regclass "
                        "AND dep.refclassid = 'pg_class'::regclass "
                        "AND dep.deptype IN ('a', 'i') "
                        "AND tbl_ns.nspname = 'public' "
                        "AND tbl.relname IN ('organizations', 'memberships', 'invites')"
                    )
                )
                .scalars()
                .all()
            )
            assert sequences == []

            for tbl in ("organizations", "memberships", "invites"):
                privs = conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'SELECT'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'INSERT'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'UPDATE'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'DELETE'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'TRUNCATE'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'REFERENCES'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'TRIGGER')"
                    ),
                    {"t": tbl},
                ).one()
                assert tuple(privs) == (True, True, True, True, False, False, False)

            schema_create = conn.execute(
                text("SELECT has_schema_privilege('licentra_app', 'public', 'CREATE')")
            ).scalar_one()
            assert schema_create is False

        for stmt in (
            "ALTER TABLE organizations ADD COLUMN should_fail text",
            "DROP TABLE invites",
            "TRUNCATE TABLE memberships",
            "SELECT version_num FROM alembic_version",
        ):
            with pytest.raises(ProgrammingError) as exc_info:
                with engine.begin() as conn:
                    conn.execute(text(stmt))
            assert isinstance(exc_info.value.orig, InsufficientPrivilege)
    finally:
        engine.dispose()


def test_catalog_constraints_and_indexes_match_t05_design() -> None:
    engine = _app_engine()
    try:
        with engine.connect() as conn:
            constraints = {
                str(name)
                for name in conn.execute(
                    text(
                        "SELECT con.conname FROM pg_constraint con "
                        "JOIN pg_class rel ON rel.oid = con.conrelid "
                        "JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace "
                        "WHERE nsp.nspname = 'public' "
                        "AND rel.relname IN ('organizations', 'memberships', 'invites', 'sessions')"
                    )
                )
                .scalars()
                .all()
            }
            for expected in (
                "ck_organizations_demo_expires_at",
                "fk_organizations_created_by_users",
                "ck_memberships_role",
                "uq_memberships_org_user",
                "uq_memberships_org_id",
                "fk_memberships_org_id_organizations",
                "fk_memberships_user_id_users",
                "fk_memberships_created_by_users",
                "ck_invites_role",
                "uq_invites_token_hash",
                "uq_invites_org_id",
                "fk_invites_org_id_organizations",
                "fk_invites_created_by_users",
                "fk_sessions_active_org_id_organizations",
            ):
                assert expected in constraints

            indexes = {
                str(name)
                for name in conn.execute(
                    text(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ('organizations', 'memberships', 'invites')"
                    )
                )
                .scalars()
                .all()
            }
            for expected_idx in (
                "ix_organizations_expires_at",
                "ix_memberships_user_id",
                "ix_invites_org_id",
            ):
                assert expected_idx in indexes
    finally:
        engine.dispose()


def test_organization_defaults_and_demo_expiry_check() -> None:
    engine = _app_engine()
    org_id = uuid.uuid4()
    demo_org_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(hours=24)
    try:
        with tenant_begin(engine, org_id=org_id) as conn:
            conn.execute(insert(Organization).values(id=org_id, name="Acme Agency"))
            row = conn.execute(
                select(
                    Organization.timezone,
                    Organization.is_demo,
                    Organization.expires_at,
                    Organization.created_at,
                    Organization.created_by,
                ).where(Organization.id == org_id)
            ).one()
            assert row[0] == "UTC"
            assert row[1] is False
            assert row[2] is None
            assert row[3] is not None
            assert row[4] is None

        with tenant_begin(engine, org_id=demo_org_id) as conn:
            conn.execute(
                insert(Organization).values(
                    id=demo_org_id,
                    name="Demo Sandbox",
                    is_demo=True,
                    expires_at=expires,
                )
            )

        bad_org_1 = uuid.uuid4()
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=bad_org_1) as conn:
                conn.execute(insert(Organization).values(id=bad_org_1))

        bad_org_2 = uuid.uuid4()
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=bad_org_2) as conn:
                conn.execute(
                    insert(Organization).values(
                        id=bad_org_2,
                        name="Unbounded Demo",
                        is_demo=True,
                        expires_at=None,
                    )
                )
    finally:
        for oid in (org_id, demo_org_id):
            with tenant_begin(engine, org_id=oid) as conn:
                conn.execute(delete(Organization).where(Organization.id == oid))
        engine.dispose()


def test_memberships_roles_uniqueness_and_cascades() -> None:
    engine = _app_engine()
    user_ids: list[uuid.UUID] = []
    org_ids: list[uuid.UUID] = []
    try:
        with engine.begin() as conn:
            creator_id = _insert_user(conn, label="creator")
            member_id = _insert_user(conn, label="member")
            user_ids.extend([creator_id, member_id])
            role_users = [(role, _insert_user(conn, label=role.value)) for role in ALL_ROLES]
            user_ids.extend(uid for _, uid in role_users)

        org1 = uuid.uuid4()
        org2 = uuid.uuid4()
        org_ids.extend([org1, org2])
        m1_id = uuid.uuid4()

        with tenant_begin(engine, org_id=org1, user_id=creator_id) as conn:
            conn.execute(
                insert(Organization).values(id=org1, name="Org One", created_by=creator_id)
            )
            for role, uid in role_users:
                conn.execute(
                    insert(Membership).values(
                        id=uuid.uuid4(),
                        org_id=org1,
                        user_id=uid,
                        role=role.value,
                        created_by=creator_id,
                    )
                )
            conn.execute(
                insert(Membership).values(
                    id=m1_id,
                    org_id=org1,
                    user_id=member_id,
                    role="viewer",
                    created_by=creator_id,
                )
            )

        with tenant_begin(engine, org_id=org2, user_id=creator_id) as conn:
            conn.execute(
                insert(Organization).values(id=org2, name="Org Two", created_by=creator_id)
            )
            conn.execute(
                insert(Membership).values(
                    id=uuid.uuid4(),
                    org_id=org2,
                    user_id=member_id,
                    role="manager",
                    created_by=creator_id,
                )
            )

        # Duplicate (org_id, user_id) rejected.
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=org1) as conn:
                conn.execute(
                    insert(Membership).values(
                        id=uuid.uuid4(),
                        org_id=org1,
                        user_id=member_id,
                        role="admin",
                    )
                )

        # Duplicate (org_id, id) rejected.
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=org1) as conn:
                conn.execute(
                    insert(Membership).values(
                        id=m1_id,
                        org_id=org1,
                        user_id=creator_id,
                        role="owner",
                    )
                )

        # Invalid role rejected.
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=org2) as conn:
                conn.execute(
                    insert(Membership).values(
                        id=uuid.uuid4(),
                        org_id=org2,
                        user_id=creator_id,
                        role="superadmin",
                    )
                )

        # Deleting creator sets created_by to NULL without deleting org or membership.
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == creator_id))
        with tenant_connect(engine, org_id=org1) as conn:
            org_cb = conn.execute(
                select(Organization.created_by).where(Organization.id == org1)
            ).scalar_one()
            mem_cb = conn.execute(
                select(Membership.created_by).where(Membership.id == m1_id)
            ).scalar_one()
            assert org_cb is None
            assert mem_cb is None

        # Deleting member cascades to their memberships.
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == member_id))
        with tenant_connect(engine, org_id=org1) as conn:
            left = conn.execute(select(Membership.id).where(Membership.user_id == member_id)).all()
            assert left == []

        # Deleting organization cascades to its memberships.
        with tenant_begin(engine, org_id=org1) as conn:
            conn.execute(delete(Organization).where(Organization.id == org1))
        with tenant_connect(engine, org_id=org1) as conn:
            remaining = conn.execute(select(Membership.id).where(Membership.org_id == org1)).all()
            assert remaining == []
    finally:
        for oid in org_ids:
            with tenant_begin(engine, org_id=oid) as conn:
                conn.execute(delete(Organization).where(Organization.id == oid))
        if user_ids:
            with engine.begin() as conn:
                conn.execute(delete(User).where(User.id.in_(user_ids)))
        engine.dispose()


def test_invites_token_uniqueness_roles_and_cascades() -> None:
    engine = _app_engine()
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(days=7)
    try:
        with engine.begin() as conn:
            user_id = _insert_user(conn, label="inviter")
        with tenant_begin(engine, org_id=org_id, user_id=user_id) as conn:
            conn.execute(
                insert(Organization).values(id=org_id, name="Invite Org", created_by=user_id)
            )

            invite_ids: list[uuid.UUID] = []
            first_hash = ""
            for role in ALL_ROLES:
                inv_id = uuid.uuid4()
                tok_hash = hash_token(generate_opaque_token())
                if not first_hash:
                    first_hash = tok_hash
                invite_ids.append(inv_id)
                conn.execute(
                    insert(Invite).values(
                        id=inv_id,
                        org_id=org_id,
                        token_hash=tok_hash,
                        role=role.value,
                        expires_at=expires,
                        created_by=user_id,
                    )
                )

            used_at_val = conn.execute(
                select(Invite.used_at).where(Invite.id == invite_ids[0])
            ).scalar_one()
            assert used_at_val is None

        # Duplicate token_hash rejected.
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=org_id) as conn:
                conn.execute(
                    insert(Invite).values(
                        id=uuid.uuid4(),
                        org_id=org_id,
                        token_hash=first_hash,
                        role="viewer",
                        expires_at=expires,
                    )
                )

        # Duplicate (org_id, id) rejected.
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=org_id) as conn:
                conn.execute(
                    insert(Invite).values(
                        id=invite_ids[0],
                        org_id=org_id,
                        token_hash=hash_token(generate_opaque_token()),
                        role="viewer",
                        expires_at=expires,
                    )
                )

        # Invalid role rejected.
        with pytest.raises(IntegrityError):
            with tenant_begin(engine, org_id=org_id) as conn:
                conn.execute(
                    insert(Invite).values(
                        id=uuid.uuid4(),
                        org_id=org_id,
                        token_hash=hash_token(generate_opaque_token()),
                        role="OWNER",
                        expires_at=expires,
                    )
                )

        # Deleting creator sets invites.created_by to NULL.
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))
        with tenant_connect(engine, org_id=org_id) as conn:
            cb = conn.execute(
                select(Invite.created_by).where(Invite.id == invite_ids[0])
            ).scalar_one()
            assert cb is None

        # Deleting organization cascades to invites.
        with tenant_begin(engine, org_id=org_id) as conn:
            conn.execute(delete(Organization).where(Organization.id == org_id))
        with tenant_connect(engine, org_id=org_id) as conn:
            left = conn.execute(select(Invite.id).where(Invite.org_id == org_id)).all()
            assert left == []
    finally:
        with tenant_begin(engine, org_id=org_id) as conn:
            conn.execute(delete(Organization).where(Organization.id == org_id))
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))
        engine.dispose()


def test_session_active_org_fk_and_on_delete_set_null() -> None:
    engine = _app_engine()
    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    session_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(hours=24)
    try:
        with engine.begin() as conn:
            user_id = _insert_user(conn, label="sessorg")
        with tenant_begin(engine, org_id=org_id, user_id=user_id) as conn:
            conn.execute(
                insert(Organization).values(id=org_id, name="Session Org", created_by=user_id)
            )
            conn.execute(
                insert(Session).values(
                    id=session_id,
                    user_id=user_id,
                    token_hash=hash_token(generate_opaque_token()),
                    active_org_id=org_id,
                    expires_at=expires,
                )
            )

        # Nonexistent active_org_id rejected by FK.
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    insert(Session).values(
                        id=uuid.uuid4(),
                        user_id=user_id,
                        token_hash=hash_token(generate_opaque_token()),
                        active_org_id=uuid.uuid4(),
                        expires_at=expires,
                    )
                )

        # Deleting org sets sessions.active_org_id to NULL without deleting session.
        with tenant_begin(engine, org_id=org_id) as conn:
            conn.execute(delete(Organization).where(Organization.id == org_id))
        with engine.connect() as conn:
            active_org = conn.execute(
                select(Session.active_org_id).where(Session.id == session_id)
            ).scalar_one()
            assert active_org is None
    finally:
        with tenant_begin(engine, org_id=org_id) as conn:
            conn.execute(delete(Organization).where(Organization.id == org_id))
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))
        engine.dispose()
