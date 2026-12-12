---
name: postgres-slow-queries
description: Triage latency regressions using query fingerprints and plan evidence.
---

# PostgreSQL slow queries

Use when database query age or application request latency rises.

## Evidence to collect

1. Identify query fingerprints and owners. Aggregate duration and call count from `pg_stat_statements` when available; avoid publishing raw SQL literals.
2. Check whether waits are CPU, I/O, locks, client reads, or network. A slow backend may itself be blocked.
3. Compare statistics changes, recent schema changes, row counts, and plan estimates.
4. Capture `EXPLAIN` without `ANALYZE` on production first. `EXPLAIN ANALYZE` executes the statement and may have side effects or substantial cost.

## Candidate responses

Consider an index, query rewrite, statistics refresh, or capacity change after measuring cost. A query cancellation is eligible only when the guarded plan shows it is actively blocking other sessions and live preconditions still match.

## Verify

Compare latency distribution, CPU and I/O, query plans, and error rate after a change. Check that performance of other queries did not regress.
