"""M0 baseline: extensions, users/workspaces/workspace_members/audit_log (spec §19), the
least-privilege scout_app runtime role, RLS skeleton on workspaces/workspace_members
(spec §18.2, §19.1 rule 5), and append-only enforcement on audit_log (spec §19.1 rule 1).

Full §19 schema (claims, evidence, entities, ...) and full RLS coverage (workspace_claims,
outputs, notes, signals, ...) land in M1's own migration — this is the scaffold M0 needs for
auth, RBAC and the audit chain, not the whole ledger.

Revision ID: 0001
Revises:
Create Date: 2026-09-20

"""

from __future__ import annotations

import os
from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Dev-only default; production MUST set SCOUT_APP_DB_PASSWORD before running migrations
# (spec §18.6 / CLAUDE.md: "Secrets only from the environment or Docker secrets").
_DEV_DEFAULT_APP_PASSWORD = "scout_app_dev_password"  # noqa: S105


def upgrade() -> None:
    # --- Extensions (spec §19) ------------------------------------------------------
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE EXTENSION IF NOT EXISTS citext")

    # --- Enums needed by the M0 baseline tables (remaining §19 enums arrive with the
    # tables that use them, in M1) ---------------------------------------------------
    op.execute("CREATE TYPE data_class AS ENUM ('PUBLIC','INTERNAL','CONFIDENTIAL','RESTRICTED')")
    op.execute("CREATE TYPE user_role  AS ENUM ('OWNER','ANALYST','VIEWER','SERVICE')")

    # --- Tables (spec §19, transcribed verbatim) --------------------------------------
    op.execute(
        """
        CREATE TABLE users (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          email citext UNIQUE NOT NULL,
          name text NOT NULL,
          role user_role NOT NULL,
          password_hash text NOT NULL,
          totp_secret_enc bytea NOT NULL,
          active boolean NOT NULL DEFAULT true,
          created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE workspaces (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          code text UNIQUE NOT NULL,
          name text NOT NULL,
          kind text NOT NULL CHECK (kind IN ('LIVE','PROSPECTIVE','CLIENT_PROGRAMME')),
          bannerman_role text,
          stage text,
          thesis text,
          key_questions jsonb NOT NULL DEFAULT '[]',
          confidential_terms text[] NOT NULL DEFAULT '{}',
          confidentiality text NOT NULL DEFAULT 'NORMAL'
            CHECK (confidentiality IN ('NORMAL','STRICT')),
          data_class data_class NOT NULL DEFAULT 'CONFIDENTIAL',
          purpose text NOT NULL,
          status text NOT NULL DEFAULT 'ACTIVE',
          created_by uuid REFERENCES users(id),
          created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE workspace_members (
          workspace_id uuid REFERENCES workspaces(id),
          user_id uuid REFERENCES users(id),
          role user_role NOT NULL,
          PRIMARY KEY (workspace_id, user_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE audit_log (
          id bigserial PRIMARY KEY,
          ts timestamptz NOT NULL DEFAULT now(),
          actor_type text NOT NULL,
          actor_id text,
          action text NOT NULL,
          object_type text,
          object_id text,
          data jsonb,
          prev_hash text NOT NULL,
          hash text NOT NULL
        )
        """
    )

    # --- Append-only enforcement (spec §19.1 rule 1): "audit_log allows no updates";
    # DELETE is likewise never legitimate on an append-only ledger table. ------------
    op.execute(
        """
        CREATE FUNCTION reject_audit_log_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'audit_log is append-only: % is not permitted (row id=%)',
            TG_OP, COALESCE(OLD.id, NULL);
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_log_no_update
        BEFORE UPDATE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION reject_audit_log_mutation()
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_log_no_delete
        BEFORE DELETE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION reject_audit_log_mutation()
        """
    )

    # --- Least-privilege runtime role (spec §18.2: "Service accounts use separate DB
    # roles with the minimum table privileges"). The API/worker connect as this role
    # (DATABASE_URL_APP), never as the migration owner — see scout.db.base. -----------
    # CREATE ROLE is DDL and does not accept bind parameters; the password comes from the
    # environment (an operator secret, not user input), so plain SQL-literal escaping is
    # sufficient and bind params are not available here regardless.
    app_password = os.environ.get("SCOUT_APP_DB_PASSWORD", _DEV_DEFAULT_APP_PASSWORD)
    escaped_password = app_password.replace("'", "''")
    op.execute(f"CREATE ROLE scout_app LOGIN PASSWORD '{escaped_password}'")
    op.execute("GRANT USAGE ON SCHEMA public TO scout_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON users TO scout_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON workspaces TO scout_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON workspace_members TO scout_app")
    # audit_log: append-only at the privilege level too, not just via trigger (defence in
    # depth) — no UPDATE, no DELETE grant at all.
    op.execute("GRANT SELECT, INSERT ON audit_log TO scout_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE audit_log_id_seq TO scout_app")

    # --- RLS skeleton (spec §18.2, §19.1 rule 5) --------------------------------------
    # current_scout_user_id() reads the per-transaction session variable set by
    # scout.db.base.rls_session(); returns NULL (never raises) when unset, e.g. for a
    # session that hasn't authenticated.
    op.execute(
        """
        CREATE FUNCTION current_scout_user_id() RETURNS uuid
        LANGUAGE sql STABLE AS $$
          SELECT NULLIF(current_setting('scout.user_id', true), '')::uuid;
        $$
        """
    )
    # is_workspace_member() is SECURITY DEFINER, owned by the migration/owner role (a
    # superuser in the dev docker-compose setup, so it bypasses RLS on the table it
    # queries). This is the standard escape from the self-referential-RLS problem: a
    # policy on workspace_members that queried workspace_members directly, under RLS,
    # could not see the very row it needs to authorize. Spec §18.2 names this pattern
    # explicitly for recomputation; the same pattern is used here for membership checks.
    op.execute(
        """
        CREATE FUNCTION is_workspace_member(target_workspace_id uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
          SELECT EXISTS (
            SELECT 1 FROM workspace_members wm
            WHERE wm.workspace_id = target_workspace_id
              AND wm.user_id = current_scout_user_id()
          );
        $$
        """
    )

    op.execute("ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspaces FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_members ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_members FORCE ROW LEVEL SECURITY")

    # SELECT includes a SERVICE bypass alongside membership: internal workers (monitors, the
    # digest job) run as SERVICE and legitimately read across workspaces (spec §14); RBAC
    # (scout.security.rbac) already grants SERVICE this at the application layer — this is
    # the matching DB-level allowance, not a wider one.
    op.execute(
        """
        CREATE POLICY workspaces_select ON workspaces
        FOR SELECT USING (
          is_workspace_member(id) OR current_setting('scout.role', true) = 'SERVICE'
        )
        """
    )
    op.execute(
        """
        CREATE POLICY workspaces_update ON workspaces
        FOR UPDATE USING (is_workspace_member(id)) WITH CHECK (is_workspace_member(id))
        """
    )
    op.execute(
        """
        CREATE POLICY workspaces_delete ON workspaces
        FOR DELETE USING (is_workspace_member(id))
        """
    )
    # Workspace creation is a bootstrap case (no membership row can exist yet): the
    # creator's own session may insert only a workspace it marks itself as creating.
    # The application then inserts the creator's OWNER membership row in the same
    # transaction via the SERVICE-role bootstrap path below.
    op.execute(
        """
        CREATE POLICY workspaces_insert ON workspaces
        FOR INSERT WITH CHECK (
          created_by = current_scout_user_id()
          OR current_setting('scout.role', true) = 'SERVICE'
        )
        """
    )

    op.execute(
        """
        CREATE POLICY workspace_members_select ON workspace_members
        FOR SELECT USING (
          is_workspace_member(workspace_id) OR current_setting('scout.role', true) = 'SERVICE'
        )
        """
    )
    # Adding/changing/removing a member requires the acting session to already be an
    # OWNER member of that workspace, OR to be the trusted internal SERVICE role used for
    # the one-shot bootstrap insert when a workspace is first created (spec §2: SERVICE is
    # "Internal only" — a worker/scheduler identity, not a human bypass).
    op.execute(
        """
        CREATE POLICY workspace_members_insert ON workspace_members
        FOR INSERT WITH CHECK (
          (is_workspace_member(workspace_id) AND current_setting('scout.role', true) = 'OWNER')
          OR current_setting('scout.role', true) = 'SERVICE'
        )
        """
    )
    op.execute(
        """
        CREATE POLICY workspace_members_update ON workspace_members
        FOR UPDATE
        USING (is_workspace_member(workspace_id) AND current_setting('scout.role', true) = 'OWNER')
        WITH CHECK (
          is_workspace_member(workspace_id) AND current_setting('scout.role', true) = 'OWNER'
        )
        """
    )
    op.execute(
        """
        CREATE POLICY workspace_members_delete ON workspace_members
        FOR DELETE
        USING (is_workspace_member(workspace_id) AND current_setting('scout.role', true) = 'OWNER')
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS workspace_members_delete ON workspace_members")
    op.execute("DROP POLICY IF EXISTS workspace_members_update ON workspace_members")
    op.execute("DROP POLICY IF EXISTS workspace_members_insert ON workspace_members")
    op.execute("DROP POLICY IF EXISTS workspace_members_select ON workspace_members")
    op.execute("DROP POLICY IF EXISTS workspaces_insert ON workspaces")
    op.execute("DROP POLICY IF EXISTS workspaces_delete ON workspaces")
    op.execute("DROP POLICY IF EXISTS workspaces_update ON workspaces")
    op.execute("DROP POLICY IF EXISTS workspaces_select ON workspaces")

    op.execute("DROP FUNCTION IF EXISTS is_workspace_member(uuid)")
    op.execute("DROP FUNCTION IF EXISTS current_scout_user_id()")

    op.execute("REVOKE ALL ON SEQUENCE audit_log_id_seq FROM scout_app")
    op.execute("REVOKE ALL ON audit_log FROM scout_app")
    op.execute("REVOKE ALL ON workspace_members FROM scout_app")
    op.execute("REVOKE ALL ON workspaces FROM scout_app")
    op.execute("REVOKE ALL ON users FROM scout_app")
    op.execute("REVOKE USAGE ON SCHEMA public FROM scout_app")
    op.execute("DROP ROLE IF EXISTS scout_app")

    op.execute("DROP TRIGGER IF EXISTS audit_log_no_delete ON audit_log")
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_update ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS reject_audit_log_mutation()")

    op.execute("DROP TABLE IF EXISTS audit_log")
    op.execute("DROP TABLE IF EXISTS workspace_members")
    op.execute("DROP TABLE IF EXISTS workspaces")
    op.execute("DROP TABLE IF EXISTS users")

    op.execute("DROP TYPE IF EXISTS user_role")
    op.execute("DROP TYPE IF EXISTS data_class")
