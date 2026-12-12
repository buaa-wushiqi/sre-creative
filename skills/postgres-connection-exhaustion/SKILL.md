---
name: postgres-connection-exhaustion
description: Diagnose connection saturation across PostgreSQL, pools, and Kubernetes workloads.
---

# PostgreSQL connection exhaustion

Use when total connections approach `max_connections`, login attempts fail, or pool queues grow.

## Evidence to collect

1. Compare total and active sessions to `max_connections`, accounting for reserved superuser connections.
2. Group `pg_stat_activity` by database, application name, user, state, and client. Look for a sudden increase in idle sessions or idle transactions.
3. Compare pool size times pod replicas with database capacity. Check PgBouncer and operator limits if present.
4. Correlate pod restarts or rollout surge with connection churn and authentication errors.

## Candidate responses

Reduce pool sizes or rollout surge through the owning deployment after capacity analysis. Avoid blindly raising `max_connections`; memory and process limits may worsen the outage. The agent should not kill healthy sessions just to reduce the count. If idle transactions also block others, use the lock storm workflow for a scoped action.

## Verify

Confirm new connections succeed, total session count stays below the operational budget, and latency plus errors recover. Record the pool and replica values that produced the stable state.
