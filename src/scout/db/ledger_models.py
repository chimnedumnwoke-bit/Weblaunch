"""SQLAlchemy models for the M1 ledger core (spec §19, §7, §8, §10).

Scope note: M1's Python code (the ledger service, entity resolver, conflict detector,
predicate sync) only ever reads or writes entities/aliases/identifiers/match-candidates,
sources/snapshots/chunks/clusters, predicates, claims/evidence/dependencies/confidence-log/
status-history/workspace-claims, and conflicts/conflict-claims. The migration creates every
spec §19 table (signals, hypotheses, research_runs, opportunities, outputs, connectors, jobs,
...) so the schema is complete from M1 as the spec requires, but this module only models the
subset M1's own code touches — the rest get their ORM models in the milestone that starts
writing to them, per CLAUDE.md's "one milestone at a time." Documented in docs/milestones/M1.md.

Enum types are created by the migration (``create_type=False``), matching ``db/models.py``.
``source_chunks.embedding`` (a pgvector column) is intentionally left unmapped: no M1 code
computes or reads embeddings.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import FetchedValue, ForeignKey, Numeric, Text, func
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from scout.db.base import Base

EntityTypeEnum = ENUM(
    "ORGANISATION",
    "PERSON",
    "ASSET",
    "INSTRUMENT",
    "TRANSACTION",
    "JURISDICTION",
    "INDUSTRY",
    name="entity_type",
    create_type=False,
)
EpistemicClassEnum = ENUM(
    "PUBLIC_FACT",
    "ANALYSIS",
    "ASSUMPTION",
    "HYPOTHESIS",
    "PRINCIPAL_REPORT",
    name="epistemic_class",
    create_type=False,
)
ClaimStatusEnum = ENUM(
    "VERIFIED",
    "UNVERIFIED",
    "CONFLICTED",
    "NEEDS_HUMAN_CONFIRMATION",
    "INSUFFICIENT_EVIDENCE",
    "RETRACTED",
    "SUPERSEDED",
    name="claim_status",
    create_type=False,
)
FreshnessEnum = ENUM("FRESH", "AGING", "STALE", name="freshness", create_type=False)
StanceEnum = ENUM("SUPPORTS", "CONTRADICTS", "CONTEXT", name="stance", create_type=False)
DataClassEnum = ENUM(
    "PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED", name="data_class", create_type=False
)


class Entity(Base):
    __tablename__ = "entities"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    type: Mapped[str] = mapped_column(EntityTypeEnum, nullable=False)
    subtype: Mapped[str | None] = mapped_column(Text)
    canonical_name: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    is_internal: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    is_public_role: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    data_class: Mapped[str] = mapped_column(
        DataClassEnum, nullable=False, server_default="INTERNAL"
    )
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    merged_into: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id"))
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())


class EntityAlias(Base):
    __tablename__ = "entity_aliases"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id"), nullable=False)
    alias: Mapped[str] = mapped_column(Text, nullable=False)
    alias_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class EntityIdentifier(Base):
    __tablename__ = "entity_identifiers"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id"), nullable=False)
    scheme: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    strength: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class EntityMatchCandidate(Base):
    __tablename__ = "entity_match_candidates"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entity_a: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id"), nullable=False)
    entity_b: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id"))
    mention: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float | None] = mapped_column(Numeric)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="OPEN")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = mapped_column()


class SourceCluster(Base):
    __tablename__ = "source_clusters"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    basis: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    source_no: Mapped[int] = mapped_column(server_default=FetchedValue())
    url: Mapped[str | None] = mapped_column(Text)
    canonical_url: Mapped[str | None] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    tier: Mapped[str] = mapped_column(Text, nullable=False)
    relationship_to_subject: Mapped[str] = mapped_column(Text, nullable=False, server_default="INDEPENDENT")
    access_method: Mapped[str] = mapped_column(Text, nullable=False)
    connector_id: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column()
    published_at_method: Mapped[str | None] = mapped_column(Text)
    captured_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("source_clusters.id"))
    derived_from_source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id"))
    injection_suspected: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    data_class: Mapped[str] = mapped_column(DataClassEnum, nullable=False, server_default="PUBLIC")
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())


class SourceSnapshot(Base):
    __tablename__ = "source_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id"), nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    final_url: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column()
    headers: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    raw_path: Mapped[str] = mapped_column(Text, nullable=False)
    text_path: Mapped[str] = mapped_column(Text, nullable=False)
    text_hash: Mapped[str] = mapped_column(Text, nullable=False)
    simhash: Mapped[int | None] = mapped_column()
    redacted: Mapped[bool] = mapped_column(nullable=False, server_default="false")


class SourceChunk(Base):
    __tablename__ = "source_chunks"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_snapshots.id"), nullable=False
    )
    idx: Mapped[int] = mapped_column(nullable=False)
    char_start: Mapped[int] = mapped_column(nullable=False)
    char_end: Mapped[int] = mapped_column(nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # `embedding vector(1024)` and the generated `tsv` column are intentionally unmapped —
    # no M1 code writes either.


class Predicate(Base):
    __tablename__ = "predicates"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    active: Mapped[bool] = mapped_column(nullable=False, server_default="true")


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    claim_no: Mapped[int] = mapped_column(server_default=FetchedValue())
    subject_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id"), nullable=False
    )
    predicate: Mapped[str] = mapped_column(Text, ForeignKey("predicates.name"), nullable=False)
    object_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entities.id")
    )
    object_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    epistemic_class: Mapped[str] = mapped_column(EpistemicClassEnum, nullable=False)
    originator: Mapped[str] = mapped_column(Text, nullable=False)
    basis: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(ClaimStatusEnum, nullable=False)
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    freshness: Mapped[str | None] = mapped_column(FreshnessEnum)
    input_status: Mapped[str | None] = mapped_column(Text)
    as_of: Mapped[date | None] = mapped_column()
    valid_from: Mapped[date | None] = mapped_column()
    valid_to: Mapped[date | None] = mapped_column()
    speculative: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    human_resolved: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    personal_data: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    lawful_basis: Mapped[str | None] = mapped_column(Text)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("claims.id")
    )
    retract_reason: Mapped[str | None] = mapped_column(Text)
    data_class: Mapped[str] = mapped_column(
        DataClassEnum, nullable=False, server_default="INTERNAL"
    )
    created_by_run: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_by_user: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())


class ClaimEvidence(Base):
    __tablename__ = "claim_evidence"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("claims.id"), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_snapshots.id"), nullable=False
    )
    chunk_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chunks.id"), nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    quote_start: Mapped[int] = mapped_column(nullable=False)
    quote_end: Mapped[int] = mapped_column(nullable=False)
    stance: Mapped[str] = mapped_column(StanceEnum, nullable=False)
    entailment: Mapped[str] = mapped_column(Text, nullable=False)
    hedged: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    hedge_text: Mapped[str | None] = mapped_column(Text)
    extractor_model: Mapped[str | None] = mapped_column(Text)
    verifier_model: Mapped[str | None] = mapped_column(Text)
    agreement: Mapped[bool] = mapped_column(nullable=False)
    created_by_run: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())


class ClaimDependency(Base):
    __tablename__ = "claim_dependencies"

    claim_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("claims.id"), primary_key=True
    )
    depends_on: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("claims.id"), primary_key=True
    )


class ClaimConfidenceLog(Base):
    __tablename__ = "claim_confidence_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    claim_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("claims.id"), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    status: Mapped[str | None] = mapped_column(ClaimStatusEnum)
    freshness: Mapped[str | None] = mapped_column(FreshnessEnum)
    reasons: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    config_hash: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimStatusHistory(Base):
    __tablename__ = "claim_status_history"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    claim_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("claims.id"), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    old_status: Mapped[str | None] = mapped_column(ClaimStatusEnum)
    new_status: Mapped[str | None] = mapped_column(ClaimStatusEnum)
    old_confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    new_confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    cause: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str | None] = mapped_column(Text)


class WorkspaceClaim(Base):
    __tablename__ = "workspace_claims"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id"), primary_key=True
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("claims.id"), primary_key=True
    )
    relevance: Mapped[str | None] = mapped_column(Text)


class Conflict(Base):
    __tablename__ = "conflicts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="OPEN")
    detected_by_run: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolution: Mapped[str | None] = mapped_column(Text)
    resolution_note: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolved_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ConflictClaim(Base):
    __tablename__ = "conflict_claims"

    conflict_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conflicts.id"), primary_key=True
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("claims.id"), primary_key=True
    )
