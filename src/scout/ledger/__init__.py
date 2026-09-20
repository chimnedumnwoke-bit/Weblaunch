"""The ledger: the only writer of claims, evidence and the audit log (spec §3, §18.7).

M0 provides the hash-chained audit log only (`audit.py`). Claims, evidence, confidence and
conflict detection are built in M1.
"""
