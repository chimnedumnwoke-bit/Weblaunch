"""Role-based access control (spec §2, §17).

``Role`` mirrors the database enum ``user_role`` (spec §19: OWNER, ANALYST, VIEWER, SERVICE).
Two layers are enforced here, matching the spec's own split:

* :func:`has_permission` — the static capability table of spec §2 (what a role can generally do).
* :func:`can_approve` — the approval matrix of spec §17.1, driven by ``config/approvals.yaml``
  rather than hard-coded, plus the requester/approver rule of §17.2.3.

RBAC is enforcement-in-depth alongside PostgreSQL row-level security (spec §18.2: "Application
code MUST NOT be the only enforcement layer"), not a replacement for it — the RLS policies in
the M0 baseline migration are the layer that cannot be bypassed by a bug here.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel

from scout.config import ApprovalsConfig


class Role(StrEnum):
    OWNER = "OWNER"
    ANALYST = "ANALYST"
    VIEWER = "VIEWER"
    SERVICE = "SERVICE"


class Action(StrEnum):
    UI_LOGIN = "ui_login"
    WORKSPACE_READ = "workspace_read"
    WORKSPACE_WRITE = "workspace_write"
    WORKSPACE_CREATE = "workspace_create"
    MEMBER_MANAGE = "member_manage"
    CONFLICT_RESOLVE = "conflict_resolve"
    CONNECTOR_CREDENTIALS_MANAGE = "connector_credentials_manage"
    USER_ADMIN = "user_admin"
    KILLSWITCH = "killswitch"


# Spec §2 capability table.
_PERMISSIONS: dict[Role, frozenset[Action]] = {
    Role.OWNER: frozenset(Action),
    Role.ANALYST: frozenset(
        {
            Action.UI_LOGIN,
            Action.WORKSPACE_READ,
            Action.WORKSPACE_WRITE,
            Action.CONFLICT_RESOLVE,
        }
    ),
    Role.VIEWER: frozenset({Action.UI_LOGIN, Action.WORKSPACE_READ}),
    # "SERVICE: Internal only; no UI login." Everything else an internal worker/scheduler
    # needs is granted; the one thing explicitly withheld is UI_LOGIN.
    Role.SERVICE: frozenset(a for a in Action if a is not Action.UI_LOGIN),
}


def has_permission(role: Role, action: Action) -> bool:
    return action in _PERMISSIONS[role]


class PermissionDenied(Exception):
    def __init__(self, role: Role, action: Action) -> None:
        self.role = role
        self.action = action
        super().__init__(f"role {role.value} may not perform {action.value}")


def require_permission(role: Role, action: Action) -> None:
    if not has_permission(role, action):
        raise PermissionDenied(role, action)


# --- Approval matrix (spec §17.1, §17.2) ------------------------------------------------

# Tokens used in config/approvals.yaml's `who_may_approve` lists that name a conditional
# ANALYST eligibility, and the ApprovalContext flag each one is gated by.
_ANALYST_CONDITIONAL_TOKENS = {
    "ANALYST_UP_TO_2X_DEFAULT": "over_2x_default_budget",
    "ANALYST_FOR_NON_PERSON_NON_CREDENTIALED": "targets_person_or_credentialed",
    "ANALYST_NOT_FOR_SIGNALS": "is_signal_promotion",
}

# Spec §17.2 rule 3: "Requesters cannot approve their own PERSON_PROFILE, CONNECTOR_USE or
# SCHEMA_CHANGE." (approval kind names, not the who_may_approve tokens above.)
_NO_SELF_APPROVAL_KINDS = frozenset({"PERSON_PROFILE", "CONNECTOR_USE", "SCHEMA_CHANGE"})


class ApprovalContext(BaseModel):
    """Flags that disambiguate the conditional ANALYST grants in config/approvals.yaml."""

    over_2x_default_budget: bool = False
    targets_person_or_credentialed: bool = False
    is_signal_promotion: bool = False


def can_approve(
    role: Role,
    kind: str,
    cfg: ApprovalsConfig,
    *,
    requester_id: str | None = None,
    approver_id: str | None = None,
    context: ApprovalContext | None = None,
) -> bool:
    """Whether ``role`` may decide an approval of ``kind`` (spec §17.1, §17.2).

    Raises ``ValueError`` if ``kind`` is not a known approval kind — an unrecognised kind is
    a config/code mismatch, not a "no", and must not be silently denied.
    """
    spec = cfg.approvals.get(kind)
    if spec is None:
        raise ValueError(f"unknown approval kind: {kind}")

    if (
        requester_id is not None
        and approver_id is not None
        and kind in _NO_SELF_APPROVAL_KINDS
        and requester_id == approver_id
    ):
        return False

    if role in (Role.VIEWER, Role.SERVICE):
        return False

    context = context or ApprovalContext()
    tokens = spec.who_may_approve

    if role is Role.OWNER:
        return "OWNER" in tokens

    # role is ANALYST
    for who in tokens:
        if who == "ANALYST":
            return True
        flag_name = _ANALYST_CONDITIONAL_TOKENS.get(who)
        if flag_name is not None and not getattr(context, flag_name):
            return True
    return False
