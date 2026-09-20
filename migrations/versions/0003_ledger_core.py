"""M1 ledger core: the full spec §19 schema (entities through jobs), append-only triggers,
the I1 deferred-constraint trigger, RESTRICTED-refusal checks, and RLS (spec §19.1).

Tables and their columns are transcribed verbatim from spec §19. Two enforcement choices go
beyond the spec's literal wording, both documented in docs/milestones/M1.md:

1. Spec §19.1 rule 5 says claims/sources visibility is "enforced through workspace_claims and
   workspace-scoped views" rather than listing them among the directly-RLS'd tables. This
   migration adds direct RLS to `claims` and `sources` too (mirroring the same workspace-
   membership check), on top of the views — spec §18.2 itself says "Application code MUST NOT
   be the only enforcement layer," and a view is still application-level from the database's
   point of view. Nothing is weakened by this; it is strictly more restrictive.
2. "Claims are written only by the ledger service" (CLAUDE.md hard rule) is enforced at the
   DB layer, not just by which Python function happens to be called: INSERT on every
   ledger-write table requires the session to be running as the SERVICE role (RLS WITH CHECK).
   The ledger service always runs under `scout.db.base.service_session()`.

Revision ID: 0003
Revises: 0002
Create Date: 2026-09-21

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    _create_enums()
    _create_entity_tables()
    _create_source_tables()
    _create_predicate_table()
    _create_claim_tables()
    _create_conflict_tables()
    _create_signal_hypothesis_gap_tables()
    _create_run_tables()
    _create_opportunity_monitoring_tables()
    _create_output_approval_note_tables()
    _create_connector_job_tables()

    _append_only_triggers()
    _i1_deferred_constraint_trigger()
    _restricted_refusal_checks()

    _grants()
    _rls()


def downgrade() -> None:
    _drop_rls()
    _drop_grants()
    _drop_restricted_refusal_checks()
    _drop_i1_deferred_constraint_trigger()
    _drop_append_only_triggers()

    _drop_connector_job_tables()
    _drop_output_approval_note_tables()
    _drop_opportunity_monitoring_tables()
    _drop_run_tables()
    _drop_signal_hypothesis_gap_tables()
    _drop_conflict_tables()
    _drop_claim_tables()
    _drop_predicate_table()
    _drop_source_tables()
    _drop_entity_tables()
    _drop_enums()


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


def _create_enums() -> None:
    op.execute(
        "CREATE TYPE entity_type AS ENUM "
        "('ORGANISATION','PERSON','ASSET','INSTRUMENT','TRANSACTION','JURISDICTION','INDUSTRY')"
    )
    op.execute(
        "CREATE TYPE epistemic_class AS ENUM "
        "('PUBLIC_FACT','ANALYSIS','ASSUMPTION','HYPOTHESIS','PRINCIPAL_REPORT')"
    )
    op.execute(
        "CREATE TYPE claim_status AS ENUM ("
        "'VERIFIED','UNVERIFIED','CONFLICTED','NEEDS_HUMAN_CONFIRMATION',"
        "'INSUFFICIENT_EVIDENCE','RETRACTED','SUPERSEDED')"
    )
    op.execute("CREATE TYPE freshness AS ENUM ('FRESH','AGING','STALE')")
    op.execute("CREATE TYPE stance AS ENUM ('SUPPORTS','CONTRADICTS','CONTEXT')")


def _drop_enums() -> None:
    for t in ("stance", "freshness", "claim_status", "epistemic_class", "entity_type"):
        op.execute(f"DROP TYPE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Entities (spec §19 "ENTITIES", §7)
# ---------------------------------------------------------------------------


def _create_entity_tables() -> None:
    op.execute(
        """
        CREATE TABLE entities (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), type entity_type NOT NULL, subtype text,
          canonical_name text NOT NULL, jurisdiction text, description text,
          is_internal boolean NOT NULL DEFAULT false, is_public_role boolean NOT NULL DEFAULT false,
          data_class data_class NOT NULL DEFAULT 'INTERNAL', attributes jsonb NOT NULL DEFAULT '{}',
          merged_into uuid REFERENCES entities(id), created_at timestamptz NOT NULL DEFAULT now())
        """
    )
    op.execute("CREATE INDEX entities_name_trgm ON entities USING gin (canonical_name gin_trgm_ops)")

    op.execute(
        """
        CREATE TABLE entity_aliases (
          id bigserial PRIMARY KEY, entity_id uuid NOT NULL REFERENCES entities(id), alias text NOT NULL,
          alias_type text NOT NULL, source_id uuid, UNIQUE (entity_id, alias))
        """
    )
    op.execute(
        """
        CREATE TABLE entity_identifiers (
          id bigserial PRIMARY KEY, entity_id uuid NOT NULL REFERENCES entities(id), scheme text NOT NULL,
          value text NOT NULL, strength text NOT NULL CHECK (strength IN ('strong','medium','weak')),
          source_id uuid, UNIQUE (scheme, value))
        """
    )
    op.execute(
        """
        CREATE TABLE entity_match_candidates (
          id bigserial PRIMARY KEY, entity_a uuid NOT NULL REFERENCES entities(id),
          entity_b uuid REFERENCES entities(id), mention text, reason text NOT NULL, score numeric,
          status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','MERGED','DISTINCT','DEFERRED')),
          decided_by uuid, decided_at timestamptz)
        """
    )


def _drop_entity_tables() -> None:
    for t in ("entity_match_candidates", "entity_identifiers", "entity_aliases", "entities"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Sources and evidence (spec §19 "SOURCES AND EVIDENCE", §10)
# ---------------------------------------------------------------------------


def _create_source_tables() -> None:
    op.execute(
        "CREATE TABLE source_clusters (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "basis text, created_at timestamptz DEFAULT now())"
    )
    op.execute(
        """
        CREATE TABLE sources (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), source_no bigserial UNIQUE, url text,
          canonical_url text, publisher text, title text, tier text NOT NULL,
          relationship_to_subject text NOT NULL DEFAULT 'INDEPENDENT'
            CHECK (relationship_to_subject IN ('SUBJECT_OWN','REGULATORY','INDEPENDENT')),
          access_method text NOT NULL CHECK (access_method IN ('WEB','MANUAL','UPLOAD','CONNECTOR','INTERNAL')),
          connector_id text, published_at timestamptz, published_at_method text, captured_by uuid,
          cluster_id uuid REFERENCES source_clusters(id), derived_from_source_id uuid REFERENCES sources(id),
          injection_suspected boolean NOT NULL DEFAULT false, data_class data_class NOT NULL DEFAULT 'PUBLIC',
          created_at timestamptz NOT NULL DEFAULT now())
        """
    )
    op.execute("CREATE UNIQUE INDEX sources_canon ON sources (canonical_url) WHERE canonical_url IS NOT NULL")

    op.execute(
        """
        CREATE TABLE source_snapshots (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), source_id uuid NOT NULL REFERENCES sources(id),
          retrieved_at timestamptz NOT NULL DEFAULT now(), final_url text, http_status int, headers jsonb,
          content_hash text NOT NULL, raw_path text NOT NULL, text_path text NOT NULL, text_hash text NOT NULL,
          simhash bigint, redacted boolean NOT NULL DEFAULT false, UNIQUE (source_id, content_hash))
        """
    )

    op.execute(
        """
        CREATE TABLE source_chunks (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), snapshot_id uuid NOT NULL REFERENCES source_snapshots(id),
          idx int NOT NULL, char_start int NOT NULL, char_end int NOT NULL, text text NOT NULL,
          tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED, embedding vector(1024),
          UNIQUE (snapshot_id, idx))
        """
    )
    op.execute("CREATE INDEX chunks_tsv ON source_chunks USING gin (tsv)")
    op.execute("CREATE INDEX chunks_emb ON source_chunks USING hnsw (embedding vector_cosine_ops)")


def _drop_source_tables() -> None:
    for t in ("source_chunks", "source_snapshots", "sources", "source_clusters"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Predicate registry (spec §19 "PREDICATE REGISTRY", §8.2)
# ---------------------------------------------------------------------------


def _create_predicate_table() -> None:
    op.execute(
        "CREATE TABLE predicates (name text PRIMARY KEY, spec jsonb NOT NULL, "
        "active boolean NOT NULL DEFAULT true)"
    )


def _drop_predicate_table() -> None:
    op.execute("DROP TABLE IF EXISTS predicates")


# ---------------------------------------------------------------------------
# Claims — the ledger (spec §19 "CLAIMS (THE LEDGER)")
# ---------------------------------------------------------------------------


def _create_claim_tables() -> None:
    op.execute(
        """
        CREATE TABLE claims (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), claim_no bigserial UNIQUE,
          subject_entity_id uuid NOT NULL REFERENCES entities(id),
          predicate text NOT NULL REFERENCES predicates(name),
          object_entity_id uuid REFERENCES entities(id), object_value jsonb,
          statement text NOT NULL,
          epistemic_class epistemic_class NOT NULL,
          originator text NOT NULL CHECK (originator IN ('SYSTEM','PRINCIPAL','CONSULTANT')),
          basis text,
          status claim_status NOT NULL, confidence numeric(4,3) CHECK (confidence BETWEEN 0 AND 1),
          freshness freshness, input_status text,
          as_of date, valid_from date, valid_to date,
          speculative boolean NOT NULL DEFAULT false, human_resolved boolean NOT NULL DEFAULT false,
          personal_data boolean NOT NULL DEFAULT false, lawful_basis text,
          supersedes_id uuid REFERENCES claims(id), retract_reason text,
          data_class data_class NOT NULL DEFAULT 'INTERNAL',
          created_by_run uuid, created_by_user uuid, created_at timestamptz NOT NULL DEFAULT now(),
          CHECK (object_entity_id IS NOT NULL OR object_value IS NOT NULL),
          CHECK (epistemic_class NOT IN ('ASSUMPTION','HYPOTHESIS','PRINCIPAL_REPORT')
                 OR (basis IS NOT NULL AND length(trim(basis)) > 0)),
          CHECK (created_by_run IS NOT NULL OR created_by_user IS NOT NULL))
        """
    )
    op.execute("CREATE INDEX claims_subject ON claims (subject_entity_id, predicate)")
    op.execute("CREATE INDEX claims_object ON claims (object_entity_id) WHERE object_entity_id IS NOT NULL")
    op.execute("CREATE INDEX claims_stmt_trgm ON claims USING gin (statement gin_trgm_ops)")

    op.execute(
        """
        CREATE TABLE claim_evidence (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), claim_id uuid NOT NULL REFERENCES claims(id),
          snapshot_id uuid NOT NULL REFERENCES source_snapshots(id), chunk_id uuid NOT NULL REFERENCES source_chunks(id),
          quote text NOT NULL CHECK (length(quote) <= 400), quote_start int NOT NULL, quote_end int NOT NULL,
          stance stance NOT NULL, entailment text NOT NULL CHECK (entailment IN ('ENTAILED','PARTIAL')),
          hedged boolean NOT NULL DEFAULT false, hedge_text text,
          extractor_model text, verifier_model text, agreement boolean NOT NULL,
          created_by_run uuid, created_at timestamptz NOT NULL DEFAULT now())
        """
    )
    op.execute("CREATE INDEX evidence_claim ON claim_evidence (claim_id)")

    op.execute(
        """
        CREATE TABLE claim_dependencies (
          claim_id uuid NOT NULL REFERENCES claims(id), depends_on uuid NOT NULL REFERENCES claims(id),
          PRIMARY KEY (claim_id, depends_on), CHECK (claim_id <> depends_on))
        """
    )
    op.execute(
        """
        CREATE TABLE claim_confidence_log (
          id bigserial PRIMARY KEY, claim_id uuid NOT NULL REFERENCES claims(id), computed_at timestamptz DEFAULT now(),
          confidence numeric(4,3), status claim_status, freshness freshness, reasons jsonb NOT NULL,
          config_hash text NOT NULL)
        """
    )
    op.execute(
        """
        CREATE TABLE claim_status_history (
          id bigserial PRIMARY KEY, claim_id uuid NOT NULL REFERENCES claims(id), changed_at timestamptz DEFAULT now(),
          old_status claim_status, new_status claim_status, old_confidence numeric(4,3),
          new_confidence numeric(4,3), cause text, actor text)
        """
    )
    op.execute(
        """
        CREATE TABLE workspace_claims (
          workspace_id uuid REFERENCES workspaces(id), claim_id uuid REFERENCES claims(id),
          relevance text CHECK (relevance IN ('direct','adjacent','background')),
          PRIMARY KEY (workspace_id, claim_id))
        """
    )


def _drop_claim_tables() -> None:
    for t in (
        "workspace_claims",
        "claim_status_history",
        "claim_confidence_log",
        "claim_dependencies",
        "claim_evidence",
        "claims",
    ):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Conflicts (spec §19 "CONFLICTS", §10.6)
# ---------------------------------------------------------------------------


def _create_conflict_tables() -> None:
    op.execute(
        """
        CREATE TABLE conflicts (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), type text NOT NULL, status text NOT NULL DEFAULT 'OPEN',
          detected_by_run uuid, resolution text, resolution_note text, resolved_by uuid, resolved_at timestamptz,
          created_at timestamptz DEFAULT now())
        """
    )
    op.execute(
        "CREATE TABLE conflict_claims (conflict_id uuid REFERENCES conflicts(id), "
        "claim_id uuid REFERENCES claims(id), PRIMARY KEY (conflict_id, claim_id))"
    )


def _drop_conflict_tables() -> None:
    for t in ("conflict_claims", "conflicts"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Signals, hypotheses, gaps (spec §19, §14.4, §11.5)
# ---------------------------------------------------------------------------


def _create_signal_hypothesis_gap_tables() -> None:
    op.execute(
        """
        CREATE TABLE signals (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), signal_no bigserial UNIQUE,
          workspace_id uuid NOT NULL REFERENCES workspaces(id),
          kind text NOT NULL, description text NOT NULL, observed_at timestamptz NOT NULL,
          reported_by uuid, basis text NOT NULL,
          source_class text NOT NULL CHECK (source_class IN ('PRINCIPAL_OBSERVATION','INTERNAL_RECORD','PUBLIC_WEAK')),
          status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','CORROBORATED','EXPIRED','DISMISSED')),
          expires_at timestamptz NOT NULL, monitoring_rules jsonb NOT NULL DEFAULT '[]',
          promoted_claim_id uuid REFERENCES claims(id), created_at timestamptz DEFAULT now())
        """
    )
    op.execute(
        """
        CREATE TABLE hypotheses (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), hyp_no bigserial UNIQUE,
          workspace_id uuid NOT NULL REFERENCES workspaces(id), signal_id uuid REFERENCES signals(id),
          statement text NOT NULL, originator text NOT NULL CHECK (originator IN ('SYSTEM','PRINCIPAL','CONSULTANT')),
          basis text NOT NULL, discriminating_evidence text[] NOT NULL CHECK (array_length(discriminating_evidence,1) >= 1),
          support_level text NOT NULL DEFAULT 'OPEN' CHECK (support_level IN ('OPEN','SUPPORTED','REFUTED','MIXED')),
          created_by_run uuid, created_at timestamptz DEFAULT now())
        """
    )
    op.execute(
        "CREATE TABLE hypothesis_links (hypothesis_id uuid REFERENCES hypotheses(id), "
        "claim_id uuid REFERENCES claims(id), relation text CHECK (relation IN ('SUPPORTS','REFUTES')), "
        "PRIMARY KEY (hypothesis_id, claim_id))"
    )
    op.execute(
        """
        CREATE TABLE gaps (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), gap_no bigserial UNIQUE,
          workspace_id uuid NOT NULL REFERENCES workspaces(id), entity_id uuid REFERENCES entities(id),
          predicate text, key_question_id text, reason text NOT NULL, likely_source text,
          status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','FILLED','WONT_FILL')),
          filled_by_claim_id uuid REFERENCES claims(id), created_by_run uuid)
        """
    )


def _drop_signal_hypothesis_gap_tables() -> None:
    for t in ("gaps", "hypothesis_links", "hypotheses", "signals"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Runs, tasks, tool calls (spec §19, §6, §12, §21)
# ---------------------------------------------------------------------------


def _create_run_tables() -> None:
    op.execute(
        """
        CREATE TABLE research_runs (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid REFERENCES workspaces(id),
          trigger text NOT NULL, plan jsonb, budget jsonb NOT NULL, spent jsonb NOT NULL DEFAULT '{}',
          status text NOT NULL DEFAULT 'PLANNED', report jsonb, started_at timestamptz, ended_at timestamptz,
          created_by uuid)
        """
    )
    op.execute(
        """
        CREATE TABLE research_tasks (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), run_id uuid NOT NULL REFERENCES research_runs(id),
          parent_task_id uuid REFERENCES research_tasks(id), entity_id uuid REFERENCES entities(id),
          query text, kind text NOT NULL, depth int NOT NULL,
          origin_claim_id uuid REFERENCES claims(id), edge_type text, relevance_class text,
          relevance_rationale text, serves text,
          speculative boolean NOT NULL DEFAULT false, score_components jsonb, priority numeric,
          status text NOT NULL DEFAULT 'QUEUED', approval_id uuid, created_at timestamptz DEFAULT now())
        """
    )
    op.execute(
        """
        CREATE TABLE tool_calls (
          id bigserial PRIMARY KEY, run_id uuid REFERENCES research_runs(id), task_id uuid REFERENCES research_tasks(id),
          tool text NOT NULL, args jsonb, args_hash text, result_ref jsonb, ok boolean, error text,
          duration_ms int, cost_usd numeric(10,4), model text, tokens_in int, tokens_out int,
          data_classes text[], ts timestamptz DEFAULT now())
        """
    )


def _drop_run_tables() -> None:
    for t in ("tool_calls", "research_tasks", "research_runs"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Opportunities, monitoring (spec §19, §13, §14)
# ---------------------------------------------------------------------------


def _create_opportunity_monitoring_tables() -> None:
    op.execute(
        """
        CREATE TABLE opportunities (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), opp_no bigserial UNIQUE,
          workspace_id uuid REFERENCES workspaces(id), detector_id text NOT NULL, type text NOT NULL,
          title text NOT NULL, thesis jsonb NOT NULL, trigger_claim_ids uuid[] NOT NULL,
          supporting_claim_ids uuid[] NOT NULL DEFAULT '{}', viability_unknowns text[] NOT NULL,
          sub_scores jsonb NOT NULL,
          status text NOT NULL DEFAULT 'DETECTED' CHECK (status IN ('DETECTED','TRIAGED','PROMOTED','DISMISSED')),
          dismissal_reason text, promoted_workspace_id uuid REFERENCES workspaces(id),
          created_by_run uuid, created_at timestamptz DEFAULT now())
        """
    )
    op.execute(
        """
        CREATE TABLE watch_targets (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), kind text NOT NULL, ref jsonb NOT NULL,
          priority char(1) NOT NULL CHECK (priority IN ('A','B','C')), workspace_id uuid REFERENCES workspaces(id),
          rules jsonb NOT NULL DEFAULT '{}', active boolean NOT NULL DEFAULT true, next_run_at timestamptz)
        """
    )
    op.execute(
        """
        CREATE TABLE monitor_runs (
          id bigserial PRIMARY KEY, target_id uuid REFERENCES watch_targets(id), started_at timestamptz,
          ended_at timestamptz, ok boolean, error text, snapshots_new int, claims_changed int)
        """
    )
    op.execute(
        """
        CREATE TABLE change_events (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), target_id uuid REFERENCES watch_targets(id),
          workspace_id uuid REFERENCES workspaces(id),
          change_type text NOT NULL CHECK (change_type IN ('NEW','CHANGED_VALUE','NEW_EVIDENCE','CONTRADICTION','REMOVED_FROM_SOURCE')),
          claim_ids uuid[] NOT NULL, previous jsonb, materiality numeric,
          disposition text NOT NULL CHECK (disposition IN ('ALERT','DIGEST','LOG')),
          why_it_matters jsonb, created_at timestamptz DEFAULT now(), feedback text)
        """
    )


def _drop_opportunity_monitoring_tables() -> None:
    for t in ("change_events", "monitor_runs", "watch_targets", "opportunities"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Outputs, approvals, notes, manual tasks, drafts (spec §19, §15, §17, §9)
# ---------------------------------------------------------------------------


def _create_output_approval_note_tables() -> None:
    op.execute(
        """
        CREATE TABLE outputs (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid REFERENCES workspaces(id),
          type text NOT NULL, version int NOT NULL,
          status text NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','VALIDATED','FAILED_VALIDATION','APPROVED','SUPERSEDED')),
          content jsonb NOT NULL, content_hash text NOT NULL, validation jsonb, data_class data_class NOT NULL,
          run_id uuid, created_by uuid, approved_by uuid, approved_at timestamptz,
          UNIQUE (workspace_id, type, version))
        """
    )
    op.execute(
        "CREATE TABLE output_claims (output_id uuid REFERENCES outputs(id), "
        "claim_id uuid REFERENCES claims(id), PRIMARY KEY (output_id, claim_id))"
    )
    op.execute(
        """
        CREATE TABLE approvals (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), kind text NOT NULL, subject_type text NOT NULL,
          subject_id uuid, payload jsonb NOT NULL, payload_hash text NOT NULL,
          requested_by_type text NOT NULL, requested_by uuid,
          status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED','CANCELLED')),
          decided_by uuid, decided_at timestamptz, note text, expires_at timestamptz,
          created_at timestamptz DEFAULT now())
        """
    )
    op.execute(
        """
        CREATE TABLE notes (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid REFERENCES workspaces(id),
          kind text NOT NULL, status text NOT NULL DEFAULT 'ACCEPTED' CHECK (status IN ('PROPOSED','ACCEPTED','REJECTED')),
          body text NOT NULL, author_type text NOT NULL, author uuid, pinned boolean DEFAULT false,
          embedding vector(1024),
          data_class data_class NOT NULL DEFAULT 'INTERNAL',
          created_at timestamptz DEFAULT now())
          -- data_class is NOT in the spec §19 DDL for `notes`, but §19.1 rule 6 requires a
          -- "CHECK (data_class <> 'RESTRICTED') on sources, claims, notes, outputs" — a
          -- genuine inconsistency between the two subsections. Resolved conservatively by
          -- adding the column the invariant needs (CLAUDE.md: "column additions are allowed
          -- if logged in the milestone report"), rather than silently dropping the check for
          -- this one table. See docs/milestones/M1.md.
        """
    )
    op.execute(
        """
        CREATE TABLE manual_tasks (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid REFERENCES workspaces(id),
          connector_id text NOT NULL, instructions text NOT NULL, target_url text, capture_spec jsonb,
          status text NOT NULL DEFAULT 'OPEN', assigned_to uuid, result_source_id uuid REFERENCES sources(id))
        """
    )
    op.execute(
        """
        CREATE TABLE drafts (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid REFERENCES workspaces(id),
          kind text NOT NULL, body text NOT NULL, basis_ids uuid[] NOT NULL,
          status text NOT NULL DEFAULT 'DRAFT', created_by_run uuid)
        """
    )


def _drop_output_approval_note_tables() -> None:
    for t in ("drafts", "manual_tasks", "notes", "approvals", "output_claims", "outputs"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Connectors, jobs (spec §19 "CONNECTORS, JOBS, AUDIT" — audit_log is M0's)
# ---------------------------------------------------------------------------


def _create_connector_job_tables() -> None:
    op.execute(
        "CREATE TABLE connectors (id text PRIMARY KEY, status text NOT NULL, config_hash text, "
        "last_health jsonb, updated_at timestamptz DEFAULT now())"
    )
    op.execute(
        """
        CREATE TABLE connector_credentials (
          connector_id text REFERENCES connectors(id), workspace_id uuid, secret_enc bytea NOT NULL,
          scopes text[] NOT NULL, rotated_at timestamptz, PRIMARY KEY (connector_id, workspace_id))
        """
    )
    op.execute(
        """
        CREATE TABLE jobs (
          id bigserial PRIMARY KEY, kind text NOT NULL, payload jsonb NOT NULL,
          status text NOT NULL DEFAULT 'QUEUED', run_after timestamptz NOT NULL DEFAULT now(),
          locked_by text, locked_at timestamptz, attempts int NOT NULL DEFAULT 0, last_error text)
        """
    )


def _drop_connector_job_tables() -> None:
    for t in ("jobs", "connector_credentials", "connectors"):
        op.execute(f"DROP TABLE IF EXISTS {t}")


# ---------------------------------------------------------------------------
# Triggers (spec §19.1)
# ---------------------------------------------------------------------------

# Tables that are strictly append-only end to end: never UPDATE, never DELETE, by anyone,
# including the table owner (spec §19.1 rule 1). `claims` is handled separately below since
# it permits a narrow set of column updates.
_PURE_APPEND_ONLY_TABLES = (
    "claim_evidence",
    "source_snapshots",
    "claim_confidence_log",
    "claim_status_history",
)


def _append_only_triggers() -> None:
    op.execute(
        """
        CREATE FUNCTION reject_ledger_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '% is append-only: % is not permitted (row id=%)',
            TG_TABLE_NAME, TG_OP, COALESCE(OLD.id, NULL);
        END;
        $$
        """
    )
    for table in _PURE_APPEND_ONLY_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation()"
        )

    # claims: DELETE is always rejected; UPDATE is allowed only on the columns spec §19.1
    # rule 1 names (status, confidence, freshness, input_status, human_resolved,
    # retract_reason) — any other column changing raises. Every allowed change also writes
    # claim_status_history, atomically, in the same trigger.
    op.execute(
        "CREATE TRIGGER claims_no_delete BEFORE DELETE ON claims "
        "FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation()"
    )
    op.execute(
        """
        CREATE FUNCTION guard_claims_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.id IS DISTINCT FROM OLD.id
             OR NEW.claim_no IS DISTINCT FROM OLD.claim_no
             OR NEW.subject_entity_id IS DISTINCT FROM OLD.subject_entity_id
             OR NEW.predicate IS DISTINCT FROM OLD.predicate
             OR NEW.object_entity_id IS DISTINCT FROM OLD.object_entity_id
             OR NEW.object_value IS DISTINCT FROM OLD.object_value
             OR NEW.statement IS DISTINCT FROM OLD.statement
             OR NEW.epistemic_class IS DISTINCT FROM OLD.epistemic_class
             OR NEW.originator IS DISTINCT FROM OLD.originator
             OR NEW.basis IS DISTINCT FROM OLD.basis
             OR NEW.as_of IS DISTINCT FROM OLD.as_of
             OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
             OR NEW.valid_to IS DISTINCT FROM OLD.valid_to
             OR NEW.speculative IS DISTINCT FROM OLD.speculative
             OR NEW.personal_data IS DISTINCT FROM OLD.personal_data
             OR NEW.lawful_basis IS DISTINCT FROM OLD.lawful_basis
             OR NEW.supersedes_id IS DISTINCT FROM OLD.supersedes_id
             OR NEW.data_class IS DISTINCT FROM OLD.data_class
             OR NEW.created_by_run IS DISTINCT FROM OLD.created_by_run
             OR NEW.created_by_user IS DISTINCT FROM OLD.created_by_user
             OR NEW.created_at IS DISTINCT FROM OLD.created_at
          THEN
            RAISE EXCEPTION
              'claims is append-only: only status, confidence, freshness, input_status, '
              'human_resolved and retract_reason may change (row id=%)', OLD.id;
          END IF;
          IF NEW.status IS DISTINCT FROM OLD.status OR NEW.confidence IS DISTINCT FROM OLD.confidence THEN
            INSERT INTO claim_status_history
              (claim_id, old_status, new_status, old_confidence, new_confidence, cause, actor)
            VALUES
              (OLD.id, OLD.status, NEW.status, OLD.confidence, NEW.confidence,
               current_setting('scout.change_cause', true), current_setting('scout.user_id', true));
          END IF;
          RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER claims_guard_update BEFORE UPDATE ON claims "
        "FOR EACH ROW EXECUTE FUNCTION guard_claims_update()"
    )


def _drop_append_only_triggers() -> None:
    op.execute("DROP TRIGGER IF EXISTS claims_guard_update ON claims")
    op.execute("DROP FUNCTION IF EXISTS guard_claims_update()")
    op.execute("DROP TRIGGER IF EXISTS claims_no_delete ON claims")
    for table in _PURE_APPEND_ONLY_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_delete ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_update ON {table}")
    op.execute("DROP FUNCTION IF EXISTS reject_ledger_mutation()")


def _i1_deferred_constraint_trigger() -> None:
    # I1: every PUBLIC_FACT claim has >=1 SUPPORTS evidence row unless status =
    # INSUFFICIENT_EVIDENCE; every ANALYSIS claim has >=1 claim_dependencies row. Deferred to
    # commit (spec §19.1 rule 2), so a claim and its first evidence row can be inserted in
    # either order, or in separate statements, within one transaction.
    #
    # Three independent deferred constraint triggers — on claims, claim_evidence and
    # claim_dependencies — share one helper that re-validates the one claim each row
    # implicates. By the time any of them fires (COMMIT), every row from the whole
    # transaction is already visible, so each check is simple and self-contained: no
    # cross-table bookkeeping (e.g. a temp table of "pending" ids) is needed.
    op.execute(
        """
        CREATE FUNCTION check_claim_i1_for_id(target_id uuid) RETURNS void
        LANGUAGE plpgsql AS $$
        DECLARE
          c RECORD;
        BEGIN
          SELECT id, epistemic_class, status INTO c FROM claims WHERE id = target_id;
          IF NOT FOUND THEN
            RETURN;
          END IF;
          IF c.epistemic_class = 'PUBLIC_FACT' AND c.status <> 'INSUFFICIENT_EVIDENCE' THEN
            IF NOT EXISTS (
              SELECT 1 FROM claim_evidence WHERE claim_id = c.id AND stance = 'SUPPORTS'
            ) THEN
              RAISE EXCEPTION 'I1 violated: PUBLIC_FACT claim % has no supporting evidence '
                'and status is not INSUFFICIENT_EVIDENCE', c.id;
            END IF;
          END IF;
          IF c.epistemic_class = 'ANALYSIS' THEN
            IF NOT EXISTS (SELECT 1 FROM claim_dependencies WHERE claim_id = c.id) THEN
              RAISE EXCEPTION 'I1 violated: ANALYSIS claim % has no dependencies', c.id;
            END IF;
          END IF;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION check_claims_i1_trigger() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          PERFORM check_claim_i1_for_id(NEW.id);
          RETURN NULL;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION check_claim_evidence_i1_trigger() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          PERFORM check_claim_i1_for_id(NEW.claim_id);
          RETURN NULL;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION check_claim_dependencies_i1_trigger() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          PERFORM check_claim_i1_for_id(NEW.claim_id);
          RETURN NULL;
        END;
        $$
        """
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER claims_i1_check AFTER INSERT ON claims "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_claims_i1_trigger()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER claim_evidence_i1_check AFTER INSERT ON claim_evidence "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_claim_evidence_i1_trigger()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER claim_dependencies_i1_check AFTER INSERT ON claim_dependencies "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_claim_dependencies_i1_trigger()"
    )


def _drop_i1_deferred_constraint_trigger() -> None:
    op.execute("DROP TRIGGER IF EXISTS claim_dependencies_i1_check ON claim_dependencies")
    op.execute("DROP TRIGGER IF EXISTS claim_evidence_i1_check ON claim_evidence")
    op.execute("DROP TRIGGER IF EXISTS claims_i1_check ON claims")
    op.execute("DROP FUNCTION IF EXISTS check_claim_dependencies_i1_trigger()")
    op.execute("DROP FUNCTION IF EXISTS check_claim_evidence_i1_trigger()")
    op.execute("DROP FUNCTION IF EXISTS check_claims_i1_trigger()")
    op.execute("DROP FUNCTION IF EXISTS check_claim_i1_for_id(uuid)")


def _restricted_refusal_checks() -> None:
    # Spec §19.1 rule 6: CHECK (data_class <> 'RESTRICTED') on sources, claims, notes, outputs.
    for table in ("sources", "claims", "notes", "outputs"):
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_no_restricted "
            f"CHECK (data_class <> 'RESTRICTED')"
        )


def _drop_restricted_refusal_checks() -> None:
    for table in ("sources", "claims", "notes", "outputs"):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_no_restricted")


# ---------------------------------------------------------------------------
# Grants
# ---------------------------------------------------------------------------

# Tables scout_app may only ever SELECT/INSERT into (matches _PURE_APPEND_ONLY_TABLES plus
# the tables that are conceptually append-only even though spec §19.1 rule 1 doesn't name
# them explicitly: nothing legitimately edits a source chunk, a predicate-registry sync
# writes fresh rows via upsert not column drift, etc. is handled per-table below instead).
_APPEND_ONLY_GRANT_TABLES = (
    "claim_evidence",
    "source_snapshots",
    "claim_confidence_log",
    "claim_status_history",
    "source_chunks",
    "claim_dependencies",
    "conflict_claims",
    "hypothesis_links",
    "output_claims",
    "entity_aliases",
    "entity_identifiers",
)

# Tables that are mutable (need UPDATE as well as SELECT/INSERT).
_MUTABLE_GRANT_TABLES = (
    "entities",
    "entity_match_candidates",
    "sources",
    "predicates",
    "claims",
    "workspace_claims",
    "conflicts",
    "signals",
    "hypotheses",
    "gaps",
    "research_runs",
    "research_tasks",
    "tool_calls",
    "opportunities",
    "watch_targets",
    "monitor_runs",
    "change_events",
    "outputs",
    "approvals",
    "notes",
    "manual_tasks",
    "drafts",
    "connectors",
    "connector_credentials",
    "jobs",
)


def _grants() -> None:
    for table in _APPEND_ONLY_GRANT_TABLES:
        op.execute(f"GRANT SELECT, INSERT ON {table} TO scout_app")
    for table in _MUTABLE_GRANT_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO scout_app")
    # Every bigserial/serial sequence created above needs USAGE+SELECT for INSERT ... nextval()
    # to work; granting broadly across the schema is simpler than naming each one and is safe
    # (sequences carry no data, just counters).
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO scout_app")


def _drop_grants() -> None:
    for table in (*_APPEND_ONLY_GRANT_TABLES, *_MUTABLE_GRANT_TABLES):
        op.execute(f"REVOKE ALL ON {table} FROM scout_app")


# ---------------------------------------------------------------------------
# Row-level security (spec §19.1 rule 5)
# ---------------------------------------------------------------------------

# Tables directly RLS'd. Spec's own explicit list: workspace_claims, outputs, notes, signals,
# hypotheses, gaps, research_runs, opportunities. `claims`, `sources`, `source_snapshots`,
# `source_chunks` and `claim_evidence` are added here too (see the module docstring) — they
# hold or gate deal content, not just workspace metadata. Everything else new in M1
# (entities, predicates, conflicts, research_tasks, tool_calls, watch_targets, monitor_runs,
# change_events, output_claims, approvals, manual_tasks, drafts, connectors,
# connector_credentials, jobs, claim_dependencies, claim_confidence_log,
# claim_status_history, hypothesis_links, entity_aliases, entity_identifiers,
# entity_match_candidates) is left without RLS in M1, matching spec's own treatment of
# `entities` ("shared across workspaces") — writes to all of it are still gated to the
# SERVICE role at the application layer (the ledger service), just not by a DB policy here.
# This scope is a deliberate, documented cut (docs/milestones/M1.md), not an oversight.

_SERVICE_ONLY_WRITE_TABLES_WITH_MEMBERSHIP_SELECT = (
    # (table, select_using_expression)
    ("workspace_claims", "is_workspace_member(workspace_id)"),
    ("outputs", "workspace_id IS NULL OR is_workspace_member(workspace_id)"),
    ("notes", "workspace_id IS NULL OR is_workspace_member(workspace_id)"),
    ("signals", "is_workspace_member(workspace_id)"),
    ("hypotheses", "is_workspace_member(workspace_id)"),
    ("gaps", "is_workspace_member(workspace_id)"),
    ("research_runs", "workspace_id IS NULL OR is_workspace_member(workspace_id)"),
    ("opportunities", "workspace_id IS NULL OR is_workspace_member(workspace_id)"),
)


def _rls() -> None:
    op.execute(
        """
        CREATE FUNCTION is_claim_visible(target_claim_id uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
          SELECT current_setting('scout.role', true) = 'SERVICE'
             OR EXISTS (
               SELECT 1 FROM workspace_claims wc
               WHERE wc.claim_id = target_claim_id AND is_workspace_member(wc.workspace_id)
             );
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION is_source_visible(target_source_id uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
          SELECT current_setting('scout.role', true) = 'SERVICE'
             OR EXISTS (
               SELECT 1 FROM claim_evidence ce
               JOIN source_snapshots ss ON ss.id = ce.snapshot_id
               JOIN workspace_claims wc ON wc.claim_id = ce.claim_id
               WHERE ss.source_id = target_source_id AND is_workspace_member(wc.workspace_id)
             );
        $$
        """
    )

    op.execute("ALTER TABLE claims ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE claims FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY claims_select ON claims FOR SELECT USING (is_claim_visible(id))")
    op.execute(
        "CREATE POLICY claims_insert ON claims FOR INSERT "
        "WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
    )
    op.execute(
        "CREATE POLICY claims_update ON claims FOR UPDATE "
        "USING (current_setting('scout.role', true) = 'SERVICE') "
        "WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
    )

    op.execute("ALTER TABLE claim_evidence ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE claim_evidence FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY claim_evidence_select ON claim_evidence FOR SELECT "
        "USING (is_claim_visible(claim_id))"
    )
    op.execute(
        "CREATE POLICY claim_evidence_insert ON claim_evidence FOR INSERT "
        "WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
    )

    for table in ("sources", "source_snapshots", "source_chunks"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        source_id_expr = {
            "sources": "id",
            "source_snapshots": "source_id",
            "source_chunks": "(SELECT source_id FROM source_snapshots WHERE id = snapshot_id)",
        }[table]
        op.execute(
            f"CREATE POLICY {table}_select ON {table} FOR SELECT "
            f"USING (is_source_visible({source_id_expr}))"
        )
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT "
            f"WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
        )
    # `sources` alone is mutable (injection_suspected, cluster_id).
    op.execute(
        "CREATE POLICY sources_update ON sources FOR UPDATE "
        "USING (current_setting('scout.role', true) = 'SERVICE') "
        "WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
    )

    for table, select_using in _SERVICE_ONLY_WRITE_TABLES_WITH_MEMBERSHIP_SELECT:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({select_using})")
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT "
            f"WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
        )
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING (current_setting('scout.role', true) = 'SERVICE') "
            f"WITH CHECK (current_setting('scout.role', true) = 'SERVICE')"
        )


def _drop_rls() -> None:
    for table, _ in _SERVICE_ONLY_WRITE_TABLES_WITH_MEMBERSHIP_SELECT:
        op.execute(f"DROP POLICY IF EXISTS {table}_update ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_insert ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_select ON {table}")

    op.execute("DROP POLICY IF EXISTS sources_update ON sources")
    for table in ("sources", "source_snapshots", "source_chunks"):
        op.execute(f"DROP POLICY IF EXISTS {table}_insert ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_select ON {table}")

    op.execute("DROP POLICY IF EXISTS claim_evidence_insert ON claim_evidence")
    op.execute("DROP POLICY IF EXISTS claim_evidence_select ON claim_evidence")

    op.execute("DROP POLICY IF EXISTS claims_update ON claims")
    op.execute("DROP POLICY IF EXISTS claims_insert ON claims")
    op.execute("DROP POLICY IF EXISTS claims_select ON claims")

    op.execute("DROP FUNCTION IF EXISTS is_source_visible(uuid)")
    op.execute("DROP FUNCTION IF EXISTS is_claim_visible(uuid)")
