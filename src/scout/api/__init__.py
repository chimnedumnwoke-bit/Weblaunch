"""FastAPI application: auth/RBAC, workspaces, ledger service, approvals, outputs (spec §3, §22).

M0 wires up authentication only (POST /auth/login, /auth/totp, /auth/logout). The rest of the
API surface in spec §22 is built alongside the features it serves, starting M1.
"""
