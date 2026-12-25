# Runbook: frontend-ready-availability

SLO frontend /ready probe availability. Alert definition: `infra/monitoring/alerts/slo.json` (`frontend-ready-availability`; package operations.slo frontend-ready-availability (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The frontend `/ready` uptime check (`frontend-ready`) fails more often than the 199/200 objective allows (rolling 28 days, PD-79). The frontend `/ready` reports ready only when the API is ready.

## Severity

SEV-2. A breach of the objective goes to the daily digest (`sev2-daily-digest`). A fast burn under the package's page policy (burn rate 14.4 over 1 hour, confirmed for 5 minutes) pages as SEV-1 (`sev1-page`); a slow burn under the ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`).

## First 15 minutes

1. Probe `https://qantumlearn.academy/ready` by hand and read its `api_status`.
2. If the API is not ready, follow `service-outage` and `api-availability`.

## Mitigate

- Roll back the frontend revision by digest ([deployment.md](../deployment.md), Rollback).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The check passes for 30 minutes.

## Record

- The failing window and the cause.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
