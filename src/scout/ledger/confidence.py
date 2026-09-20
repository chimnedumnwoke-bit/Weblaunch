"""The confidence engine (spec §11): a pure function from evidence to (confidence, status,
band, reasons). No I/O, no model self-report ever enters this file (I10) — every input is a
plain, already-resolved value; every threshold and weight comes from ``config/tiers.yaml`` and
``config/confidence.yaml`` (CLAUDE.md: "config over code").

:func:`compute` is the sole entry point. It branches on ``epistemic_class`` first:

* ``ASSUMPTION`` / ``HYPOTHESIS`` — no confidence number at all (spec §11.5).
* ``ANALYSIS`` — confidence derived from dependency claims, never evidence (spec §11.5).
* ``PUBLIC_FACT`` / ``PRINCIPAL_REPORT`` — the evidence-based formula (spec §11.1-11.2),
  applying the eight hard-cap/status rules **in the exact order the spec lists them**; the
  first rule that matches wins.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from math import prod

from pydantic import BaseModel, ConfigDict

from scout.config import ConfidenceConfig, TiersConfig


class EpistemicClass(StrEnum):
    PUBLIC_FACT = "PUBLIC_FACT"
    ANALYSIS = "ANALYSIS"
    ASSUMPTION = "ASSUMPTION"
    HYPOTHESIS = "HYPOTHESIS"
    PRINCIPAL_REPORT = "PRINCIPAL_REPORT"


class ClaimStatus(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    CONFLICTED = "CONFLICTED"
    NEEDS_HUMAN_CONFIRMATION = "NEEDS_HUMAN_CONFIRMATION"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    RETRACTED = "RETRACTED"
    SUPERSEDED = "SUPERSEDED"


class Band(StrEnum):
    """Confidence bands (spec §11.2): HIGH >= 0.85; MEDIUM 0.60-0.849; LOW 0.30-0.599;
    VERY_LOW < 0.30. Not to be confused with a source's tier band (A-E, config/tiers.yaml).
    """

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    VERY_LOW = "VERY_LOW"


class Entailment(StrEnum):
    ENTAILED = "ENTAILED"
    PARTIAL = "PARTIAL"


class Stance(StrEnum):
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    CONTEXT = "CONTEXT"


class RelationshipToSubject(StrEnum):
    SUBJECT_OWN = "SUBJECT_OWN"
    REGULATORY = "REGULATORY"
    INDEPENDENT = "INDEPENDENT"


class InputStatus(StrEnum):
    """ANALYSIS-only (spec §11.5)."""

    ALL_VERIFIED = "ALL_VERIFIED"
    MIXED = "MIXED"
    HAS_ASSUMPTIONS = "HAS_ASSUMPTIONS"
    HAS_CONFLICTED = "HAS_CONFLICTED"
    HAS_PRINCIPAL_REPORTED = "HAS_PRINCIPAL_REPORTED"


class EvidenceInput(BaseModel):
    """One supporting/contradicting/context evidence row, already resolved to what the
    formula needs — no snapshot text, no quotes: this module never touches source content.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    cluster_id: str
    tier: str
    entailment: Entailment
    stance: Stance
    relationship_to_subject: RelationshipToSubject = RelationshipToSubject.INDEPENDENT


class ConfidenceInput(BaseModel):
    """Everything :func:`compute` needs about one claim. Deliberately flat and I/O-free:
    the caller (the ledger service) resolves entity/predicate/evidence lookups; this model
    carries only already-resolved booleans, numbers and evidence rows.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    epistemic_class: EpistemicClass

    # Rule 1: explicit human/ledger action. Only RETRACTED/SUPERSEDED are meaningful here.
    explicit_status_override: ClaimStatus | None = None

    # Rule 2.
    has_open_conflict: bool = False
    # Each open conflicting claim's own `support` value, used as an extra contra data point
    # (spec §11.3 case 4: the conflicting claim's support becomes this claim's contra).
    conflicting_claim_supports: tuple[float, ...] = ()

    # Rule 3 (PRINCIPAL_REPORT only).
    principal_report_corroborated: bool = False

    # Rule 4.
    has_extraction_disagreement: bool = False
    is_first_appearance_private_person: bool = False

    # Rule 5 (PUBLIC_FACT only).
    requires_independent_corroboration: bool = False

    # Evidence-based formula input (PUBLIC_FACT / PRINCIPAL_REPORT).
    evidence: tuple[EvidenceInput, ...] = ()

    # ANALYSIS-only inputs (spec §11.5).
    dependency_statuses: tuple[ClaimStatus, ...] = ()
    dependency_confidences: tuple[float | None, ...] = ()
    dependency_epistemic_classes: tuple[EpistemicClass, ...] = ()
    assumption_dependency_count: int = 0


class ConfidenceResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    confidence: float | None
    status: ClaimStatus
    band: Band | None
    reasons: tuple[str, ...] = ()
    input_status: str | None = None  # ANALYSIS only (spec §11.5)


def _band_for(confidence: float, cfg: ConfidenceConfig) -> Band:
    if confidence >= cfg.bands.HIGH:
        return Band.HIGH
    if confidence >= cfg.bands.MEDIUM:
        return Band.MEDIUM
    if confidence >= cfg.bands.LOW:
        return Band.LOW
    return Band.VERY_LOW


def _combine(values: Iterable[float]) -> float:
    """``1 - Π(1 - v)`` — spec §11.1. Returns 0.0 for an empty input (no evidence -> no
    contribution), never raises on an empty product.
    """
    values = list(values)
    if not values:
        return 0.0
    return 1.0 - prod(1.0 - v for v in values)


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _resolve_tier(tier: str, tiers: TiersConfig) -> tuple[float, str]:
    spec = tiers.tiers.get(tier)
    if spec is None:
        raise ValueError(f"unknown tier: {tier!r} is not in config/tiers.yaml")
    return spec.weight, spec.band


def _directness(entailment: Entailment, cfg: ConfidenceConfig) -> float:
    return cfg.directness.ENTAILED if entailment is Entailment.ENTAILED else cfg.directness.PARTIAL


def compute(claim: ConfidenceInput, tiers: TiersConfig, cfg: ConfidenceConfig) -> ConfidenceResult:
    """Pure function: (claim, evidence, contradictions, config) -> ConfidenceResult.

    ``claim`` bundles what the spec's signature calls claim/evidence/contradictions into one
    validated input. No database access, no model call, no self-reported confidence anywhere
    in this call graph (I10).
    """
    if claim.epistemic_class in (EpistemicClass.ASSUMPTION, EpistemicClass.HYPOTHESIS):
        return _compute_no_confidence_class(claim)
    if claim.epistemic_class is EpistemicClass.ANALYSIS:
        return _compute_analysis(claim, cfg)
    return _compute_evidence_based(claim, tiers, cfg)


def _compute_no_confidence_class(claim: ConfidenceInput) -> ConfidenceResult:
    # Spec §11.5: "ASSUMPTION claim: no confidence number" / "HYPOTHESIS ...: no confidence
    # number." Neither is ever a fact claim, so status defaults to UNVERIFIED — the spec does
    # not name an explicit status for these classes; UNVERIFIED is the conservative choice
    # (never implies confirmation) and is documented as such in docs/milestones/M1.md.
    if claim.explicit_status_override in (ClaimStatus.RETRACTED, ClaimStatus.SUPERSEDED):
        return ConfidenceResult(
            confidence=None,
            status=claim.explicit_status_override,
            band=None,
            reasons=(f"explicit status override: {claim.explicit_status_override.value}",),
        )
    return ConfidenceResult(
        confidence=None,
        status=ClaimStatus.UNVERIFIED,
        band=None,
        reasons=(
            f"epistemic_class is {claim.epistemic_class.value}: no confidence number is "
            "computed (spec §11.5)",
        ),
    )


def _compute_analysis(claim: ConfidenceInput, cfg: ConfidenceConfig) -> ConfidenceResult:
    if claim.explicit_status_override in (ClaimStatus.RETRACTED, ClaimStatus.SUPERSEDED):
        return ConfidenceResult(
            confidence=None,
            status=claim.explicit_status_override,
            band=None,
            reasons=(f"explicit status override: {claim.explicit_status_override.value}",),
        )

    numeric = [c for c in claim.dependency_confidences if c is not None]
    has_conflicted_dep = ClaimStatus.CONFLICTED in claim.dependency_statuses
    has_principal_reported_dep = (
        EpistemicClass.PRINCIPAL_REPORT in claim.dependency_epistemic_classes
    )
    all_verified = bool(claim.dependency_statuses) and all(
        s is ClaimStatus.VERIFIED for s in claim.dependency_statuses
    )

    if has_conflicted_dep:
        input_status = InputStatus.HAS_CONFLICTED
    elif (
        all_verified
        and claim.assumption_dependency_count == 0
        and not has_principal_reported_dep
    ):
        input_status = InputStatus.ALL_VERIFIED
    elif claim.assumption_dependency_count > 0:
        input_status = InputStatus.HAS_ASSUMPTIONS
    elif has_principal_reported_dep:
        input_status = InputStatus.HAS_PRINCIPAL_REPORTED
    else:
        input_status = InputStatus.MIXED

    if not numeric:
        confidence = None
        reasons = ("no confidence-bearing dependency (all ASSUMPTION/HYPOTHESIS)",)
    else:
        base = min(numeric)
        confidence = round(
            _clamp(base * (cfg.analysis.assumption_decay**claim.assumption_dependency_count)), 3
        )
        reasons = (
            f"min(dependency confidences)={base} decayed by "
            f"{cfg.analysis.assumption_decay}^{claim.assumption_dependency_count}",
        )

    # Spec §11.5: "If any dependency is CONFLICTED, the analysis inherits CONFLICTED." ANALYSIS
    # "is never VERIFIED" (spec §11.5); UNVERIFIED is the conservative default otherwise —
    # documented in docs/milestones/M1.md alongside the ASSUMPTION/HYPOTHESIS status choice.
    status = ClaimStatus.CONFLICTED if has_conflicted_dep else ClaimStatus.UNVERIFIED

    return ConfidenceResult(
        confidence=confidence,
        status=status,
        band=_band_for(confidence, cfg) if confidence is not None else None,
        reasons=reasons,
        input_status=input_status.value,
    )


def _compute_evidence_based(
    claim: ConfidenceInput, tiers: TiersConfig, cfg: ConfidenceConfig
) -> ConfidenceResult:
    if claim.explicit_status_override in (ClaimStatus.RETRACTED, ClaimStatus.SUPERSEDED):
        return ConfidenceResult(
            confidence=None,
            status=claim.explicit_status_override,
            band=None,
            reasons=(f"explicit status override: {claim.explicit_status_override.value}",),
        )

    supporting: dict[str, float] = {}
    tier_band_by_cluster: dict[str, str] = {}
    relationship_by_cluster: dict[str, set[RelationshipToSubject]] = {}
    contradicting: dict[str, float] = {}

    for e in claim.evidence:
        weight, tier_band = _resolve_tier(e.tier, tiers)
        s = weight * _directness(e.entailment, cfg)
        if e.stance is Stance.SUPPORTS:
            if s > supporting.get(e.cluster_id, -1.0):
                supporting[e.cluster_id] = s
                tier_band_by_cluster[e.cluster_id] = tier_band
            relationship_by_cluster.setdefault(e.cluster_id, set()).add(
                e.relationship_to_subject
            )
        elif e.stance is Stance.CONTRADICTS:
            contradicting[e.cluster_id] = max(contradicting.get(e.cluster_id, 0.0), s)
        # CONTEXT rows contribute to neither support nor contra (spec §11.1 only mentions
        # supporting and contradicting cluster values).

    support_values = list(supporting.values())
    support = min(_combine(support_values), cfg.support_cap) if support_values else 0.0

    contra_values = list(contradicting.values()) + list(claim.conflicting_claim_supports)
    contra = _combine(contra_values)

    confidence = round(_clamp(support * (1.0 - cfg.contradiction_penalty * contra)), 3)
    band = _band_for(confidence, cfg)
    reasons: list[str] = [f"support={support:.3f} contra={contra:.3f}"]

    # Rule 2.
    if claim.has_open_conflict:
        reasons.append("open conflict -> CONFLICTED")
        return ConfidenceResult(
            confidence=confidence, status=ClaimStatus.CONFLICTED, band=band, reasons=tuple(reasons)
        )

    # Rule 3 (PRINCIPAL_REPORT only).
    if (
        claim.epistemic_class is EpistemicClass.PRINCIPAL_REPORT
        and not claim.principal_report_corroborated
    ):
        capped = min(confidence, cfg.caps.principal_report)
        reasons.append("principal_reported: no independent corroborating cluster")
        return ConfidenceResult(
            confidence=capped,
            status=ClaimStatus.UNVERIFIED,
            band=_band_for(capped, cfg),
            reasons=tuple(reasons),
        )

    # Rule 4.
    if claim.has_extraction_disagreement or claim.is_first_appearance_private_person:
        if claim.has_extraction_disagreement:
            reasons.append("extraction/verification disagreement")
        if claim.is_first_appearance_private_person:
            reasons.append("personal_data claim about a non-public-role person, first appearance")
        return ConfidenceResult(
            confidence=confidence,
            status=ClaimStatus.NEEDS_HUMAN_CONFIRMATION,
            band=band,
            reasons=tuple(reasons),
        )

    indep_ok = True
    if claim.requires_independent_corroboration:
        indep_ok = any(
            RelationshipToSubject.INDEPENDENT in rels or RelationshipToSubject.REGULATORY in rels
            for rels in relationship_by_cluster.values()
        )
        if not indep_ok and support_values:
            reasons.append(
                "self-reported: predicate requires independent corroboration but only "
                "SUBJECT_OWN support was found"
            )

    # Rule 5 (PUBLIC_FACT only).
    if claim.epistemic_class is EpistemicClass.PUBLIC_FACT:
        band_a_ok = any(
            tier_band_by_cluster[c] == "A" and supporting[c] >= cfg.verified.band_a_min_s
            for c in supporting
        )
        bc_clusters = [c for c in supporting if tier_band_by_cluster[c] in ("B", "C")]
        bc_ok = (
            len(bc_clusters) >= cfg.verified.bands_bc_min_clusters
            and support >= cfg.verified.bands_bc_min_support
        )
        if (band_a_ok or bc_ok) and indep_ok:
            reasons.append("VERIFIED: " + ("band A" if band_a_ok else "2+ independent B/C"))
            return ConfidenceResult(
                confidence=confidence,
                status=ClaimStatus.VERIFIED,
                band=band,
                reasons=tuple(reasons),
            )

    # Rule 6: all supporting clusters in Bands D-E.
    if support_values and all(tier_band_by_cluster[c] in ("D", "E") for c in supporting):
        capped = min(confidence, cfg.caps.bands_de_only)
        reasons.append("all supporting clusters in bands D-E")
        return ConfidenceResult(
            confidence=capped,
            status=ClaimStatus.UNVERIFIED,
            band=_band_for(capped, cfg),
            reasons=tuple(reasons),
        )

    # Rule 7: some support, not enough to verify.
    if support_values:
        return ConfidenceResult(
            confidence=confidence, status=ClaimStatus.UNVERIFIED, band=band, reasons=tuple(reasons)
        )

    # Rule 8: no supporting evidence at all.
    reasons.append("no supporting evidence")
    return ConfidenceResult(
        confidence=None, status=ClaimStatus.INSUFFICIENT_EVIDENCE, band=None, reasons=tuple(reasons)
    )
