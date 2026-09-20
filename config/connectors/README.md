# Connector definitions

Populated in **M2** (ingest and source audit), per spec §24. Every connector ships with
`status: UNVERIFIED_ENDPOINT` until the M2 source audit visits the real source and confirms
its URL, access method, terms and rate limits (`docs/source_audit.md`).

Not populated in M0. CLAUDE.md and spec §1.4/§0.3 forbid fabricating a source URL, regulator
endpoint or API parameter — nothing is written here until M2 verifies it.
