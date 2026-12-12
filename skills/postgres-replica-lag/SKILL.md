---
name: postgres-replica-lag
description: Diagnose PostgreSQL replication lag and identify safe read-only checks.
---

# PostgreSQL replica lag

Use when read replicas return stale data or WAL retention grows.

## Evidence to collect

1. On the primary, inspect `pg_stat_replication` for each replica's state, sync state, and sent, write, flush, and replay LSNs. Convert LSN differences into bytes; do not equate them with seconds of user-visible lag.
2. On the replica, inspect `pg_stat_wal_receiver`, replay timestamp, and replay pause state. A quiet primary can make timestamp-based lag look misleading.
3. Check primary WAL generation rate, replica CPU, I/O, network, long-running read queries, and replication slot retention.
4. Check Kubernetes pod scheduling, PVC I/O pressure, restarts, and network events around the onset.

## Candidate responses

Escalate to the database operator's runbook for a replica restart or rebuild. Rebuilds can amplify load and lose a recovery point. This agent keeps those steps advisory; it does not perform them automatically.

## Verify

Track replay LSN progress and application read freshness over multiple snapshots. Confirm WAL retention falls after the replica catches up.
