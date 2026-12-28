import ast
from pathlib import Path

import pytest

from app.modules.identity import permissions
from app.modules.identity.permissions import (
    ALL_ACTIONS,
    ALL_ROLES,
    DEMO_FORBIDDEN_ACTIONS,
    Action,
    Role,
    capabilities_for,
    is_permitted,
)

# Exact 35-cell matrix copied verbatim from docs/blueprint.md Section 11 (lines 320-328).
_EXPECTED_MATRIX: list[tuple[Role, Action, bool]] = [
    # owner
    (Role.OWNER, Action.MANAGE_MEMBERS, True),
    (Role.OWNER, Action.EDIT_CATALOG_AND_ASSETS, True),
    (Role.OWNER, Action.UPLOAD_AGREEMENTS, True),
    (Role.OWNER, Action.CONFIRM_AND_PUBLISH_RIGHTS, True),
    (Role.OWNER, Action.RECORD_APPROVALS_RESOLVE_REVIEWS, True),
    (Role.OWNER, Action.RUN_CHECKS, True),
    (Role.OWNER, Action.VIEW_AUDIT_LOG, True),
    # admin (member management excludes targeting owners; tested separately below)
    (Role.ADMIN, Action.MANAGE_MEMBERS, True),
    (Role.ADMIN, Action.EDIT_CATALOG_AND_ASSETS, True),
    (Role.ADMIN, Action.UPLOAD_AGREEMENTS, True),
    (Role.ADMIN, Action.CONFIRM_AND_PUBLISH_RIGHTS, False),
    (Role.ADMIN, Action.RECORD_APPROVALS_RESOLVE_REVIEWS, False),
    (Role.ADMIN, Action.RUN_CHECKS, True),
    (Role.ADMIN, Action.VIEW_AUDIT_LOG, True),
    # rights_reviewer
    (Role.RIGHTS_REVIEWER, Action.MANAGE_MEMBERS, False),
    (Role.RIGHTS_REVIEWER, Action.EDIT_CATALOG_AND_ASSETS, False),
    (Role.RIGHTS_REVIEWER, Action.UPLOAD_AGREEMENTS, True),
    (Role.RIGHTS_REVIEWER, Action.CONFIRM_AND_PUBLISH_RIGHTS, True),
    (Role.RIGHTS_REVIEWER, Action.RECORD_APPROVALS_RESOLVE_REVIEWS, True),
    (Role.RIGHTS_REVIEWER, Action.RUN_CHECKS, True),
    (Role.RIGHTS_REVIEWER, Action.VIEW_AUDIT_LOG, True),
    # manager
    (Role.MANAGER, Action.MANAGE_MEMBERS, False),
    (Role.MANAGER, Action.EDIT_CATALOG_AND_ASSETS, True),
    (Role.MANAGER, Action.UPLOAD_AGREEMENTS, True),
    (Role.MANAGER, Action.CONFIRM_AND_PUBLISH_RIGHTS, False),
    (Role.MANAGER, Action.RECORD_APPROVALS_RESOLVE_REVIEWS, False),
    (Role.MANAGER, Action.RUN_CHECKS, True),
    (Role.MANAGER, Action.VIEW_AUDIT_LOG, False),
    # viewer
    (Role.VIEWER, Action.MANAGE_MEMBERS, False),
    (Role.VIEWER, Action.EDIT_CATALOG_AND_ASSETS, False),
    (Role.VIEWER, Action.UPLOAD_AGREEMENTS, False),
    (Role.VIEWER, Action.CONFIRM_AND_PUBLISH_RIGHTS, False),
    (Role.VIEWER, Action.RECORD_APPROVALS_RESOLVE_REVIEWS, False),
    (Role.VIEWER, Action.RUN_CHECKS, True),
    (Role.VIEWER, Action.VIEW_AUDIT_LOG, False),
]


def test_exact_roles_and_actions_inventory() -> None:
    assert [role.value for role in ALL_ROLES] == [
        "owner",
        "admin",
        "rights_reviewer",
        "manager",
        "viewer",
    ]
    assert [action.value for action in ALL_ACTIONS] == [
        "manage_members",
        "edit_catalog_and_assets",
        "upload_agreements",
        "confirm_and_publish_rights",
        "record_approvals_resolve_reviews",
        "run_checks",
        "view_audit_log",
    ]
    assert len(_EXPECTED_MATRIX) == 35
    assert {(r, a) for r, a, _ in _EXPECTED_MATRIX} == {
        (r, a) for r in ALL_ROLES for a in ALL_ACTIONS
    }
    assert DEMO_FORBIDDEN_ACTIONS == frozenset({Action.MANAGE_MEMBERS, Action.UPLOAD_AGREEMENTS})


@pytest.mark.parametrize(("role", "action", "expected"), _EXPECTED_MATRIX)
def test_permission_matrix_all_35_cells(role: Role, action: Action, expected: bool) -> None:
    assert is_permitted(role, action) is expected
    # String values must behave identically to enum values.
    assert is_permitted(role.value, action.value) is expected


@pytest.mark.parametrize("target_role", ALL_ROLES)
def test_owner_can_manage_all_roles(target_role: Role) -> None:
    assert is_permitted(Role.OWNER, Action.MANAGE_MEMBERS, target_role=target_role) is True
    assert is_permitted(Role.OWNER, Action.MANAGE_MEMBERS, target_role=target_role.value) is True


@pytest.mark.parametrize("target_role", ALL_ROLES)
def test_admin_cannot_manage_owner_but_can_manage_non_owners(target_role: Role) -> None:
    expected = target_role is not Role.OWNER
    assert is_permitted(Role.ADMIN, Action.MANAGE_MEMBERS, target_role=target_role) is expected
    assert (
        is_permitted(Role.ADMIN, Action.MANAGE_MEMBERS, target_role=target_role.value) is expected
    )


@pytest.mark.parametrize(
    "actor_role",
    [Role.RIGHTS_REVIEWER, Role.MANAGER, Role.VIEWER],
)
@pytest.mark.parametrize("target_role", ALL_ROLES)
def test_non_admin_roles_cannot_manage_any_member(actor_role: Role, target_role: Role) -> None:
    assert is_permitted(actor_role, Action.MANAGE_MEMBERS, target_role=target_role) is False


@pytest.mark.parametrize(("role", "action", "normal_expected"), _EXPECTED_MATRIX)
def test_demo_org_restrictions_across_all_roles_and_actions(
    role: Role,
    action: Action,
    normal_expected: bool,
) -> None:
    expected = False if action in DEMO_FORBIDDEN_ACTIONS else normal_expected
    assert is_permitted(role, action, is_demo=True) is expected


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("target_role", ALL_ROLES)
def test_demo_org_forbids_member_management_even_with_target_role(
    role: Role,
    target_role: Role,
) -> None:
    assert is_permitted(role, Action.MANAGE_MEMBERS, is_demo=True, target_role=target_role) is False


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("is_demo", [False, True])
def test_capabilities_for_matches_is_permitted(role: Role, is_demo: bool) -> None:
    caps = capabilities_for(role, is_demo=is_demo)
    expected = frozenset(
        action for action in ALL_ACTIONS if is_permitted(role, action, is_demo=is_demo)
    )
    assert caps == expected
    assert capabilities_for(role.value, is_demo=is_demo) == expected


@pytest.mark.parametrize("bad_role", ["", "OWNER", "superadmin", " owner ", None, 123])
def test_invalid_role_fails_closed(bad_role: object) -> None:
    for action in ALL_ACTIONS:
        assert is_permitted(bad_role, action) is False  # type: ignore[arg-type]
        assert is_permitted(bad_role, action, is_demo=True) is False  # type: ignore[arg-type]
    assert capabilities_for(bad_role) == frozenset()  # type: ignore[arg-type]
    assert capabilities_for(bad_role, is_demo=True) == frozenset()  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_action", ["", "RUN_CHECKS", "delete_org", "invite", None, 42])
def test_invalid_action_fails_closed(bad_action: object) -> None:
    for role in ALL_ROLES:
        assert is_permitted(role, bad_action) is False  # type: ignore[arg-type]
        assert is_permitted(role, bad_action, is_demo=True) is False  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_target", ["", "OWNER", "superadmin", " owner ", 999])
def test_invalid_target_role_fails_closed_for_manage_members(bad_target: object) -> None:
    assert (
        is_permitted(Role.OWNER, Action.MANAGE_MEMBERS, target_role=bad_target)  # type: ignore[arg-type]
        is False
    )
    assert (
        is_permitted(Role.ADMIN, Action.MANAGE_MEMBERS, target_role=bad_target)  # type: ignore[arg-type]
        is False
    )


def test_target_role_does_not_alter_non_member_actions() -> None:
    assert is_permitted(Role.ADMIN, Action.RUN_CHECKS, target_role=Role.OWNER) is True
    assert is_permitted(Role.VIEWER, Action.RUN_CHECKS, target_role=Role.OWNER) is True


def test_permissions_module_is_pure_stdlib_python() -> None:
    module_path = Path(permissions.__file__)
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".")[0])
    assert imported_roots == {"enum", "types"}
