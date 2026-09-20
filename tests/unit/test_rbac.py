"""RBAC tests, written before the implementation (CLAUDE.md rule 3).

Encodes the role capability table (spec §2) and the approval matrix (spec §17.1, §17.2).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.config import load_config
from scout.security.rbac import Action, ApprovalContext, Role, can_approve, has_permission

REPO_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture(scope="module")
def approvals_cfg():
    return load_config(REPO_CONFIG_DIR).approvals


def test_owner_has_every_permission() -> None:
    for action in Action:
        assert has_permission(Role.OWNER, action)


def test_viewer_is_read_only() -> None:
    assert has_permission(Role.VIEWER, Action.WORKSPACE_READ)
    assert has_permission(Role.VIEWER, Action.UI_LOGIN)
    assert not has_permission(Role.VIEWER, Action.WORKSPACE_WRITE)
    assert not has_permission(Role.VIEWER, Action.MEMBER_MANAGE)
    assert not has_permission(Role.VIEWER, Action.USER_ADMIN)
    assert not has_permission(Role.VIEWER, Action.KILLSWITCH)


def test_analyst_can_create_and_run_research_and_resolve_conflicts() -> None:
    assert has_permission(Role.ANALYST, Action.WORKSPACE_READ)
    assert has_permission(Role.ANALYST, Action.WORKSPACE_WRITE)
    assert has_permission(Role.ANALYST, Action.CONFLICT_RESOLVE)
    assert has_permission(Role.ANALYST, Action.UI_LOGIN)


def test_analyst_cannot_administer_users_credentials_or_killswitch() -> None:
    assert not has_permission(Role.ANALYST, Action.USER_ADMIN)
    assert not has_permission(Role.ANALYST, Action.CONNECTOR_CREDENTIALS_MANAGE)
    assert not has_permission(Role.ANALYST, Action.KILLSWITCH)


def test_service_has_no_ui_login() -> None:
    assert not has_permission(Role.SERVICE, Action.UI_LOGIN)


def test_service_has_internal_access() -> None:
    assert has_permission(Role.SERVICE, Action.WORKSPACE_READ)
    assert has_permission(Role.SERVICE, Action.WORKSPACE_WRITE)


# --- Approval matrix (spec §17.1) ------------------------------------------------


def test_owner_can_approve_every_kind(approvals_cfg) -> None:
    for kind in approvals_cfg.approvals:
        assert can_approve(Role.OWNER, kind, approvals_cfg)


def test_analyst_cannot_approve_export_connector_use_person_profile_or_schema_change(
    approvals_cfg,
) -> None:
    for kind in ("EXPORT", "CONNECTOR_USE", "PERSON_PROFILE", "SCHEMA_CHANGE"):
        assert not can_approve(Role.ANALYST, kind, approvals_cfg)


def test_analyst_can_approve_conflict_resolution(approvals_cfg) -> None:
    assert can_approve(Role.ANALYST, "CONFLICT_RESOLUTION", approvals_cfg)


def test_analyst_can_approve_research_budget_up_to_2x_default(approvals_cfg) -> None:
    ctx = ApprovalContext(over_2x_default_budget=False)
    assert can_approve(Role.ANALYST, "RESEARCH_BUDGET", approvals_cfg, context=ctx)


def test_analyst_cannot_approve_research_budget_over_2x_default(approvals_cfg) -> None:
    ctx = ApprovalContext(over_2x_default_budget=True)
    assert not can_approve(Role.ANALYST, "RESEARCH_BUDGET", approvals_cfg, context=ctx)


def test_analyst_can_approve_expansion_when_non_person_non_credentialed(approvals_cfg) -> None:
    ctx = ApprovalContext(targets_person_or_credentialed=False)
    assert can_approve(Role.ANALYST, "EXPANSION", approvals_cfg, context=ctx)


def test_analyst_cannot_approve_expansion_targeting_a_private_person(approvals_cfg) -> None:
    ctx = ApprovalContext(targets_person_or_credentialed=True)
    assert not can_approve(Role.ANALYST, "EXPANSION", approvals_cfg, context=ctx)


def test_analyst_cannot_approve_signal_promotion(approvals_cfg) -> None:
    ctx = ApprovalContext(is_signal_promotion=True)
    assert not can_approve(Role.ANALYST, "CLAIM_PROMOTION", approvals_cfg, context=ctx)


def test_analyst_can_approve_non_signal_claim_promotion(approvals_cfg) -> None:
    ctx = ApprovalContext(is_signal_promotion=False)
    assert can_approve(Role.ANALYST, "CLAIM_PROMOTION", approvals_cfg, context=ctx)


def test_viewer_and_service_can_never_approve_anything(approvals_cfg) -> None:
    for kind in approvals_cfg.approvals:
        assert not can_approve(Role.VIEWER, kind, approvals_cfg)
        assert not can_approve(Role.SERVICE, kind, approvals_cfg)


def test_requester_cannot_approve_own_person_profile_connector_use_or_schema_change(
    approvals_cfg,
) -> None:
    # spec §17.2 rule 3
    for kind in ("PERSON_PROFILE", "CONNECTOR_USE", "SCHEMA_CHANGE"):
        assert not can_approve(
            Role.OWNER, kind, approvals_cfg, requester_id="u1", approver_id="u1"
        )


def test_a_different_owner_can_approve_self_restricted_kinds(approvals_cfg) -> None:
    for kind in ("PERSON_PROFILE", "CONNECTOR_USE", "SCHEMA_CHANGE"):
        assert can_approve(
            Role.OWNER, kind, approvals_cfg, requester_id="u1", approver_id="u2"
        )


def test_self_request_restriction_does_not_apply_to_other_kinds(approvals_cfg) -> None:
    # e.g. CONFLICT_RESOLUTION has no requester restriction in the spec
    assert can_approve(
        Role.OWNER, "CONFLICT_RESOLUTION", approvals_cfg, requester_id="u1", approver_id="u1"
    )


def test_unknown_approval_kind_raises(approvals_cfg) -> None:
    with pytest.raises(ValueError, match="unknown approval kind"):
        can_approve(Role.OWNER, "NOT_A_REAL_KIND", approvals_cfg)
