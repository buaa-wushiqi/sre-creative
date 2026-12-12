---
name: kubernetes-pod-churn
description: Correlate database pod restarts and rollout events with database symptoms.
---

# Kubernetes database pod churn

Use when a database pod restarts, becomes unready, or changes nodes near the onset of database symptoms.

## Evidence to collect

1. Read pod status, restart count, readiness conditions, and recent events in the database namespace. Confirm the intended cluster and namespace first.
2. Inspect previous container logs and termination reason. Distinguish OOMKilled, probe failure, eviction, operator reconciliation, and planned rollout.
3. Check PVC attachment, node pressure, resource limits, and operator status. Compare event times with connection errors and replication state.
4. Capture the StatefulSet or operator generation and rollout history before proposing any change.

## Candidate responses

Use the database operator's procedure to repair readiness or storage issues. A generic `kubectl rollout restart` can cause failover or data availability impact and is not an automatic agent action.

## Verify

Confirm stable readiness across multiple checks, no new restarts, healthy replication, and successful application queries.
