"""Pure Python RBAC permission matrix from docs/blueprint.md Section 11.

Contains no database, network, framework, clock, or LLM dependencies.
"""

from enum import StrEnum
from types import MappingProxyType


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    RIGHTS_REVIEWER = "rights_reviewer"
    MANAGER = "manager"
    VIEWER = "viewer"


class Action(StrEnum):
    MANAGE_MEMBERS = "manage_members"
    EDIT_CATALOG_AND_ASSETS = "edit_catalog_and_assets"
    UPLOAD_AGREEMENTS = "upload_agreements"
    CONFIRM_AND_PUBLISH_RIGHTS = "confirm_and_publish_rights"
    RECORD_APPROVALS_RESOLVE_REVIEWS = "record_approvals_resolve_reviews"
    RUN_CHECKS = "run_checks"
    VIEW_AUDIT_LOG = "view_audit_log"


ALL_ROLES: tuple[Role, ...] = (
    Role.OWNER,
    Role.ADMIN,
    Role.RIGHTS_REVIEWER,
    Role.MANAGER,
    Role.VIEWER,
)

ALL_ACTIONS: tuple[Action, ...] = (
    Action.MANAGE_MEMBERS,
    Action.EDIT_CATALOG_AND_ASSETS,
    Action.UPLOAD_AGREEMENTS,
    Action.CONFIRM_AND_PUBLISH_RIGHTS,
    Action.RECORD_APPROVALS_RESOLVE_REVIEWS,
    Action.RUN_CHECKS,
    Action.VIEW_AUDIT_LOG,
)

# Blueprint Section 11: demo organisations additionally forbid uploads, invites,
# member changes, and live AI calls regardless of role. Invites and member changes
# both fall under MANAGE_MEMBERS; live AI calls are enforced separately by the
# deployment profile (AI_PROVIDER=fixture, GEMINI_API_KEY absent).
DEMO_FORBIDDEN_ACTIONS: frozenset[Action] = frozenset(
    {
        Action.MANAGE_MEMBERS,
        Action.UPLOAD_AGREEMENTS,
    }
)

_ROLE_PERMISSIONS: MappingProxyType[Role, frozenset[Action]] = MappingProxyType(
    {
        Role.OWNER: frozenset(ALL_ACTIONS),
        Role.ADMIN: frozenset(
            {
                Action.MANAGE_MEMBERS,
                Action.EDIT_CATALOG_AND_ASSETS,
                Action.UPLOAD_AGREEMENTS,
                Action.RUN_CHECKS,
                Action.VIEW_AUDIT_LOG,
            }
        ),
        Role.RIGHTS_REVIEWER: frozenset(
            {
                Action.UPLOAD_AGREEMENTS,
                Action.CONFIRM_AND_PUBLISH_RIGHTS,
                Action.RECORD_APPROVALS_RESOLVE_REVIEWS,
                Action.RUN_CHECKS,
                Action.VIEW_AUDIT_LOG,
            }
        ),
        Role.MANAGER: frozenset(
            {
                Action.EDIT_CATALOG_AND_ASSETS,
                Action.UPLOAD_AGREEMENTS,
                Action.RUN_CHECKS,
            }
        ),
        Role.VIEWER: frozenset(
            {
                Action.RUN_CHECKS,
            }
        ),
    }
)


def _coerce_role(value: object) -> Role | None:
    if isinstance(value, Role):
        return value
    if not isinstance(value, str):
        return None
    try:
        return Role(value)
    except ValueError:
        return None


def _coerce_action(value: object) -> Action | None:
    if isinstance(value, Action):
        return value
    if not isinstance(value, str):
        return None
    try:
        return Action(value)
    except ValueError:
        return None


def is_permitted(
    role: Role | str,
    action: Action | str,
    *,
    is_demo: bool = False,
    target_role: Role | str | None = None,
) -> bool:
    """Return True only when the role may perform action under blueprint rules.

    Unknown or malformed role/action/target_role values fail closed (False).
    When action is MANAGE_MEMBERS and role is ADMIN, target_role=OWNER is denied;
    callers mutating or inviting a specific member must pass target_role.
    """
    resolved_role = _coerce_role(role)
    resolved_action = _coerce_action(action)
    if resolved_role is None or resolved_action is None:
        return False

    if is_demo and resolved_action in DEMO_FORBIDDEN_ACTIONS:
        return False

    if resolved_action not in _ROLE_PERMISSIONS[resolved_role]:
        return False

    if resolved_action is Action.MANAGE_MEMBERS and target_role is not None:
        resolved_target = _coerce_role(target_role)
        if resolved_target is None:
            return False
        if resolved_role is Role.ADMIN and resolved_target is Role.OWNER:
            return False

    return True


def capabilities_for(role: Role | str, *, is_demo: bool = False) -> frozenset[Action]:
    """Return the exact set of matrix actions generally permitted for role.

    Unknown or malformed roles fail closed with an empty frozenset.
    """
    resolved_role = _coerce_role(role)
    if resolved_role is None:
        return frozenset()

    allowed = _ROLE_PERMISSIONS[resolved_role]
    if is_demo:
        return allowed - DEMO_FORBIDDEN_ACTIONS
    return allowed
