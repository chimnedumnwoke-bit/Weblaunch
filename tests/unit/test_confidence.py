"""Tests for ledger/confidence.py, written before the implementation (CLAUDE.md rule 3).

Covers every spec §11.3 worked example as a literal unit test, the §11.5 ANALYSIS/ASSUMPTION/
HYPOTHESIS branches, the §11.2 status-rule precedence (evaluated in a fixed order 1-8), and
Hypothesis property tests for monotonicity, caps and status precedence (spec §24 M1 acceptance).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scout.config import load_config
from scout.ledger.confidence import (
    Band,
    ClaimStatus,
    ConfidenceInput,
    Entailment,
    EpistemicClass,
    EvidenceInput,
    RelationshipToSubject,
    Stance,
    compute,
)

REPO_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture(scope="module")
def cfg():
    return load_config(REPO_CONFIG_DIR)


def _ev(
    cluster_id: str,
    tier: str,
    entailment: Entailment = Entailment.ENTAILED,
    stance: Stance = Stance.SUPPORTS,
    relationship: RelationshipToSubject = RelationshipToSubject.INDEPENDENT,
) -> EvidenceInput:
    return EvidenceInput(
        cluster_id=cluster_id,
        tier=tier,
        entailment=entailment,
        stance=stance,
        relationship_to_subject=relationship,
    )


def _public_fact(**overrides: object) -> ConfidenceInput:
    defaults: dict[str, object] = dict(epistemic_class=EpistemicClass.PUBLIC_FACT)
    defaults.update(overrides)
    return ConfidenceInput(**defaults)  # type: ignore[arg-type]


# --- §11.3 worked examples (each row is a named test) -----------------------------------


def test_case_1_audited_accounts_filed_with_registry(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T3"),))
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.VERIFIED
    assert result.confidence == pytest.approx(0.90, abs=1e-3)
    assert result.band is Band.HIGH


def test_case_2_two_independent_outlets(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T11"), _ev("c2", "T12")))
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.VERIFIED
    assert result.confidence == pytest.approx(0.872, abs=1e-3)
    assert result.band is Band.HIGH


def test_case_3_five_outlets_one_press_release_one_cluster(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("wire-1", "T11"), _ev("wire-1", "T11"), _ev("wire-1", "T11"))
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.UNVERIFIED
    assert result.confidence == pytest.approx(0.68, abs=1e-3)
    assert result.band is Band.MEDIUM


def test_case_4_filing_vs_contradicting_article_opens_conflict(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("c1", "T3"),),
        has_open_conflict=True,
        conflicting_claim_supports=(0.68,),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.CONFLICTED
    assert result.confidence == pytest.approx(0.3798, abs=1e-3)
    assert result.band is Band.LOW


def test_case_5_social_post_only(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T15"),))
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.UNVERIFIED
    assert result.confidence == pytest.approx(0.22, abs=1e-3)
    assert result.band is Band.VERY_LOW


def test_case_6_self_reported_reserves_requires_independent_corroboration(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("c1", "T4", relationship=RelationshipToSubject.SUBJECT_OWN),),
        requires_independent_corroboration=True,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.UNVERIFIED
    assert result.confidence == pytest.approx(0.70, abs=1e-3)
    assert result.band is Band.MEDIUM
    assert any("self-reported" in r for r in result.reasons)


def test_case_7_principal_report_no_document(cfg) -> None:
    claim = ConfidenceInput(epistemic_class=EpistemicClass.PRINCIPAL_REPORT)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.UNVERIFIED
    assert result.confidence is not None
    assert result.confidence <= 0.50
    assert any("principal" in r for r in result.reasons)


def test_case_8_hedged_press_claim(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T11", entailment=Entailment.PARTIAL),))
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.UNVERIFIED
    assert result.confidence == pytest.approx(0.408, abs=1e-3)
    assert result.band is Band.LOW


# --- Rule ordering / precedence (§11.2 "evaluated in this order") -----------------------


def test_explicit_retracted_overrides_everything(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("c1", "T3"),),
        explicit_status_override=ClaimStatus.RETRACTED,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.RETRACTED
    assert result.confidence is None
    assert result.band is None


def test_explicit_superseded_overrides_everything(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("c1", "T3"),),
        explicit_status_override=ClaimStatus.SUPERSEDED,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.SUPERSEDED


def test_open_conflict_beats_verified_evidence(cfg) -> None:
    # Strong enough evidence to verify, but an open conflict must still win (rule 2 before 5).
    claim = _public_fact(evidence=(_ev("c1", "T3"),), has_open_conflict=True)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.CONFLICTED


def test_extraction_disagreement_forces_needs_human_confirmation(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T3"),), has_extraction_disagreement=True)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.NEEDS_HUMAN_CONFIRMATION


def test_first_appearance_private_person_forces_needs_human_confirmation(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T3"),), is_first_appearance_private_person=True)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.NEEDS_HUMAN_CONFIRMATION


def test_no_evidence_is_insufficient_evidence(cfg) -> None:
    claim = _public_fact()
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.INSUFFICIENT_EVIDENCE
    assert result.confidence is None
    assert result.band is None


def test_principal_report_never_auto_verifies_even_when_corroborated(cfg) -> None:
    # Corroboration lifts the rule-3 cap, but only PUBLIC_FACT can reach VERIFIED (rule 5
    # says "PUBLIC_FACT is VERIFIED only if..." — PRINCIPAL_REPORT claims require an explicit
    # CLAIM_PROMOTION approval (spec §17.1), never an automatic upgrade from the engine.
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
        principal_report_corroborated=True,
        evidence=(_ev("c1", "T3"), _ev("c2", "T2")),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is not ClaimStatus.VERIFIED


def test_verified_requires_independent_corroboration_when_predicate_demands_it(cfg) -> None:
    # Band A evidence alone would verify, but SUBJECT_OWN-only support must not, when the
    # predicate requires independent corroboration (e.g. reserves, capacity, offtake).
    claim = _public_fact(
        evidence=(_ev("c1", "T2", relationship=RelationshipToSubject.SUBJECT_OWN),),
        requires_independent_corroboration=True,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is not ClaimStatus.VERIFIED


def test_verified_with_regulatory_relationship_satisfies_independent_corroboration(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("c1", "T2", relationship=RelationshipToSubject.REGULATORY),),
        requires_independent_corroboration=True,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.VERIFIED


def test_context_stance_evidence_does_not_affect_support_or_contra(cfg) -> None:
    with_context = _public_fact(
        evidence=(_ev("c1", "T3"), _ev("c2", "T11", stance=Stance.CONTEXT))
    )
    without_context = _public_fact(evidence=(_ev("c1", "T3"),))
    r1 = compute(with_context, cfg.tiers, cfg.confidence)
    r2 = compute(without_context, cfg.tiers, cfg.confidence)
    assert r1.confidence == pytest.approx(r2.confidence)
    assert r1.status is r2.status


def test_unknown_tier_key_raises() -> None:
    from scout.config import ConfidenceConfig, TiersConfig

    tiers = TiersConfig.model_validate(
        {"tiers": {"T1": {"label": "x", "band": "A", "weight": 0.9}}}
    )
    conf = ConfidenceConfig.model_validate(
        {
            "directness": {"ENTAILED": 1.0, "PARTIAL": 0.6},
            "support_cap": 0.99,
            "contradiction_penalty": 0.85,
            "verified": {
                "band_a_min_s": 0.75,
                "bands_bc_min_clusters": 2,
                "bands_bc_min_support": 0.85,
            },
            "caps": {"bands_de_only": 0.40, "principal_report": 0.50},
            "bands": {"HIGH": 0.85, "MEDIUM": 0.60, "LOW": 0.30},
            "analysis": {"assumption_decay": 0.90},
            "conflict_open_if_contra_cluster_s_at_least": 0.30,
            "freshness": {"fresh_below_ttl_fraction": 0.5},
        }
    )
    claim = _public_fact(evidence=(_ev("c1", "T999"),))
    with pytest.raises(ValueError, match="T999"):
        compute(claim, tiers, conf)


# --- §11.5: ASSUMPTION / HYPOTHESIS / ANALYSIS -------------------------------------------


def test_assumption_has_no_confidence_number(cfg) -> None:
    claim = ConfidenceInput(epistemic_class=EpistemicClass.ASSUMPTION)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.confidence is None
    assert result.band is None
    assert result.status is not ClaimStatus.VERIFIED


def test_hypothesis_has_no_confidence_number(cfg) -> None:
    claim = ConfidenceInput(epistemic_class=EpistemicClass.HYPOTHESIS)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.confidence is None
    assert result.band is None
    assert result.status is not ClaimStatus.VERIFIED


def test_assumption_explicit_retraction_still_applies(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ASSUMPTION, explicit_status_override=ClaimStatus.RETRACTED
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.RETRACTED


def test_analysis_explicit_retraction_still_applies(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        explicit_status_override=ClaimStatus.RETRACTED,
        dependency_statuses=(ClaimStatus.VERIFIED,),
        dependency_confidences=(0.9,),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.RETRACTED
    assert result.confidence is None


def test_analysis_confidence_is_min_of_dependencies(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.VERIFIED, ClaimStatus.VERIFIED),
        dependency_confidences=(0.90, 0.70),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.confidence == pytest.approx(0.70, abs=1e-3)
    assert result.status is not ClaimStatus.VERIFIED
    assert result.input_status == "ALL_VERIFIED"


def test_analysis_confidence_decays_per_assumption_dependency(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.VERIFIED,),
        dependency_confidences=(0.90,),
        assumption_dependency_count=2,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.confidence == pytest.approx(0.90 * (0.90**2), abs=1e-3)
    assert result.input_status == "HAS_ASSUMPTIONS"


def test_analysis_inherits_conflicted_from_dependency(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.VERIFIED, ClaimStatus.CONFLICTED),
        dependency_confidences=(0.90, 0.40),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.CONFLICTED
    assert result.input_status == "HAS_CONFLICTED"


def test_analysis_flags_principal_reported_dependency(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.UNVERIFIED,),
        dependency_confidences=(0.50,),
        dependency_epistemic_classes=(EpistemicClass.PRINCIPAL_REPORT,),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.input_status == "HAS_PRINCIPAL_REPORTED"


def test_analysis_mixed_when_neither_all_verified_nor_special(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.VERIFIED, ClaimStatus.UNVERIFIED),
        dependency_confidences=(0.90, 0.40),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.input_status == "MIXED"


def test_analysis_never_verified(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.VERIFIED,),
        dependency_confidences=(1.0,),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is not ClaimStatus.VERIFIED


def test_analysis_with_no_numeric_dependency_has_no_confidence(cfg) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.ANALYSIS,
        dependency_statuses=(ClaimStatus.UNVERIFIED,),
        dependency_confidences=(None,),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.confidence is None


# --- I10: confidence never comes from a model's self-report ------------------------------


def test_no_self_reported_confidence_field_exists_anywhere_in_the_input_schema() -> None:
    disallowed = {"self_reported_confidence", "model_confidence", "reported_confidence"}
    fields = set(ConfidenceInput.model_fields) | set(EvidenceInput.model_fields)
    assert not (fields & disallowed)


# --- Property-based tests (Hypothesis): monotonicity, caps, status precedence -----------

_TIER_KEYS = ["T1", "T2", "T3", "T4", "T9", "T11", "T14", "T15", "T17"]

_evidence_strategy = st.builds(
    EvidenceInput,
    cluster_id=st.text(alphabet="abcdefgh", min_size=1, max_size=3),
    tier=st.sampled_from(_TIER_KEYS),
    entailment=st.sampled_from(list(Entailment)),
    stance=st.sampled_from([Stance.SUPPORTS, Stance.CONTRADICTS]),
    relationship_to_subject=st.sampled_from(list(RelationshipToSubject)),
)


@settings(max_examples=200, deadline=None)
@given(evidence=st.lists(_evidence_strategy, max_size=6))
def test_confidence_always_in_unit_interval(cfg, evidence: list[EvidenceInput]) -> None:
    claim = _public_fact(evidence=tuple(evidence))
    result = compute(claim, cfg.tiers, cfg.confidence)
    if result.confidence is not None:
        assert 0.0 <= result.confidence <= 1.0


@settings(max_examples=200, deadline=None)
@given(evidence=st.lists(_evidence_strategy, max_size=6))
def test_principal_report_uncorroborated_always_capped(
    cfg, evidence: list[EvidenceInput]
) -> None:
    claim = ConfidenceInput(
        epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
        principal_report_corroborated=False,
        evidence=tuple(evidence),
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    if result.confidence is not None:
        assert result.confidence <= cfg.confidence.caps.principal_report + 1e-9


@settings(max_examples=100, deadline=None)
@given(
    base_tier=st.sampled_from(["T14", "T15", "T17"]),
    extra_clusters=st.integers(min_value=0, max_value=3),
)
def test_bands_de_only_always_capped(cfg, base_tier: str, extra_clusters: int) -> None:
    evidence = tuple(
        _ev(f"c{i}", base_tier, relationship=RelationshipToSubject.INDEPENDENT)
        for i in range(extra_clusters + 1)
    )
    claim = _public_fact(evidence=evidence)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.confidence is not None
    assert result.confidence <= cfg.confidence.caps.bands_de_only + 1e-9


@settings(max_examples=200, deadline=None)
@given(
    support_tier=st.sampled_from(["T1", "T2", "T3"]),
    extra_contra=_evidence_strategy,
)
def test_adding_a_contradicting_cluster_never_increases_confidence(
    cfg, support_tier: str, extra_contra: EvidenceInput
) -> None:
    base = _public_fact(evidence=(_ev("s1", support_tier),))
    contra = extra_contra.model_copy(update={"stance": Stance.CONTRADICTS, "cluster_id": "x1"})
    more = _public_fact(evidence=(_ev("s1", support_tier), contra))
    r_base = compute(base, cfg.tiers, cfg.confidence)
    r_more = compute(more, cfg.tiers, cfg.confidence)
    if r_base.confidence is not None and r_more.confidence is not None:
        assert r_more.confidence <= r_base.confidence + 1e-9


@settings(max_examples=200, deadline=None)
@given(
    support_tier=st.sampled_from(["T10", "T11", "T12", "T13"]),
    extra_tier=st.sampled_from(_TIER_KEYS),
)
def test_adding_an_independent_supporting_cluster_never_decreases_support(
    cfg, support_tier: str, extra_tier: str
) -> None:
    base = _public_fact(evidence=(_ev("s1", support_tier),))
    more = _public_fact(evidence=(_ev("s1", support_tier), _ev("s2", extra_tier)))
    r_base = compute(base, cfg.tiers, cfg.confidence)
    r_more = compute(more, cfg.tiers, cfg.confidence)
    if r_base.confidence is not None and r_more.confidence is not None:
        assert r_more.confidence >= r_base.confidence - 1e-9


def test_status_precedence_explicit_override_beats_conflict_beats_disagreement(cfg) -> None:
    # A single input triggering every possible rule simultaneously must resolve to the
    # highest-precedence one (explicit override, per §11.2's "evaluated in this order").
    claim = _public_fact(
        evidence=(_ev("c1", "T3"),),
        explicit_status_override=ClaimStatus.RETRACTED,
        has_open_conflict=True,
        has_extraction_disagreement=True,
        is_first_appearance_private_person=True,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.RETRACTED


def test_status_precedence_conflict_beats_disagreement(cfg) -> None:
    claim = _public_fact(
        evidence=(_ev("c1", "T3"),),
        has_open_conflict=True,
        has_extraction_disagreement=True,
    )
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.CONFLICTED


def test_status_precedence_disagreement_beats_verified(cfg) -> None:
    claim = _public_fact(evidence=(_ev("c1", "T3"),), has_extraction_disagreement=True)
    result = compute(claim, cfg.tiers, cfg.confidence)
    assert result.status is ClaimStatus.NEEDS_HUMAN_CONFIRMATION
