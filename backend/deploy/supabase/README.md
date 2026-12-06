# Versioned diagnostic records on Supabase

Use the [generated core SQL](migrations/0002_lifesci_platform.sql) for a new database or use `python -m src.lifesci db-migrate` with the owner and runtime URLs documented in the [backend guide](../../README.md). The existing schema supports previously persisted diagnostic packets, role assignments, mappings and signatures.

The runtime role has row-level tenant isolation and append-only audit and revision history. The browser uses Supabase Auth and reaches diagnostic records through the API. The prune contains no database teardown migration. On a deployed database, tables from the historical platform remain available to administrators under the deployment's record-retention process.

Regenerate the migration from the Python schema with `python -m src.lifesci supabase-sql`.
