---
name: postgres-storage-pressure
description: Diagnose database and persistent volume growth without unsafe cleanup.
---

# PostgreSQL storage pressure

Use when a database, WAL directory, or Kubernetes PVC nears capacity.

## Evidence to collect

1. Compare `pg_database_size` with prior snapshots and PVC free bytes. Database size alone does not include every filesystem consumer.
2. Measure relation and index sizes by owner; check autovacuum progress, dead tuples, and long-running transactions that prevent cleanup.
3. Check WAL retention from replication slots, archiving failures, and delayed replicas.
4. Separate data, WAL, temp files, and container filesystem usage before choosing a response.

## Candidate responses

Plan a PVC expansion or application-level retention change through the owning team. Never delete files directly from PostgreSQL's data directory. `VACUUM FULL` and index rebuilds need space and locks, so they are outside automatic remediation.

## Verify

Observe free space and growth rate across multiple intervals, verify replicas and backups remain healthy, and ensure the write workload has recovered.
