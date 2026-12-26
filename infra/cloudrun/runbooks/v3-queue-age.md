# Runbook: v3-queue-age

SLO V3 queue age. Alert definition: `infra/monitoring/alerts/slo.json` (`v3-queue-age`; package operations.slo v3-queue-age (PD-37)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `v3.status` reports the open items' age p90 (`queue.age_p90_s`) above the 72-hour SLO (259200 s; `v3.slo.queue_age_slo_s`, PD-37). It needs the hourly status job (DI-95).

## Severity

SEV-2. A breach of the objective goes to the daily digest (`sev2-daily-digest`).

## First 15 minutes

1. Run `python -m app.workers.v3_queue status` and read `queue`.

## Mitigate

- Work the queue (claim and adjudicate; Phase 6 runbook in [deployment.md](../deployment.md)); while D-18 is open the reviewer pool is one person.
- The queue age describes the whole environment, not one release. During a canary a breach holds the stage (`shared_ot_miss`) and is by itself no reason to roll back.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The age p90 falls below the SLO on the next status line.

## Record

- The age, the open count and the cause.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
