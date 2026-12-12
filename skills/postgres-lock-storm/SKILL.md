---
name: postgres-lock-storm
description: Diagnose PostgreSQL lock chains and choose bounded backend intervention.
---

# PostgreSQL lock storm

Use when blocked sessions or lock waits rise together. Treat a blocker as a candidate cause until query age, transaction state, and application ownership are checked.

## Evidence to collect

1. Map each blocked PID to `pg_blocking_pids(pid)` and record wait duration and service identity. Distinguish row locks from DDL locks and advisory locks.
2. Inspect blocker state, transaction age, wait event, query fingerprint, user, and client address from `pg_stat_activity`. Query text may contain secrets; redact literals before sharing it.
3. Check whether one blocker fans out to many waiters. Compare the chain with recent deploys and migration jobs.
4. Confirm that the blocked work is business critical before intervention.

## Candidate responses

If an active long query is the blocker, the guarded `cancel_query` action may interrupt the query while preserving its session. If an idle transaction is blocking work, `terminate_idle_transaction` may release locks by closing the session. Both have user impact. Use an explicit action ID and apply flag through the CLI; the executor must recheck live PID, state, age, and blocking relationship. Do not terminate a backend merely because its PID appears in an old snapshot.

## Verify

Take a new snapshot. Confirm blocked PIDs fall, transaction completion resumes, and application error rate improves. If the lock chain returns, inspect application transaction boundaries and migration design rather than repeating termination.
