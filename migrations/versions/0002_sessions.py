"""Sessions and pending_logins: server-side sessions with mandatory TOTP (spec §18.2).

Not part of spec §19's authoritative schema — these two small tables are the engineering
support needed to implement "server-side sessions" and the two-step login flow spec §22
describes (POST /auth/login, then POST /auth/totp) as a real API, not just a policy statement.
Logged here and in docs/milestones/M0.md per CLAUDE.md's spirit on schema additions.

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-20

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE pending_logins (
          token text PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id),
          created_at timestamptz NOT NULL DEFAULT now(),
          expires_at timestamptz NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE sessions (
          id text PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id),
          role user_role NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          last_seen_at timestamptz NOT NULL DEFAULT now(),
          expires_at timestamptz NOT NULL
        )
        """
    )

    # No RLS: neither table is workspace-ACL data, both are system-internal to the auth flow.
    # Full DML (including DELETE) is needed for expiry cleanup and logout.
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON pending_logins TO scout_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON sessions TO scout_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON sessions FROM scout_app")
    op.execute("REVOKE ALL ON pending_logins FROM scout_app")
    op.execute("DROP TABLE IF EXISTS sessions")
    op.execute("DROP TABLE IF EXISTS pending_logins")
