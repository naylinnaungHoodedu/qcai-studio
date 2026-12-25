# Runbook: api-availability

SLO API availability. Alert definition: `infra/monitoring/alerts/slo.json` (`api-availability`; package operations.slo api-availability (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The share of `http.request` lines with `status` below 500, among lines whose status is not 4xx, burns the 199/200 objective (rolling 28 days; package `operations.slo`, PD-79).

## Severity

SEV-2. A breach of the objective goes to the daily digest (`sev2-daily-digest`). A fast burn under the package's page policy (burn rate 14.4 over 1 hour, confirmed for 5 minutes) pages as SEV-1 (`sev1-page`); a slow burn under the ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`).

## First 15 minutes

1. Find the route templates and the revision of the 5xx lines (`http-requests` by `route` and `status`). Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Compare the canary and the incumbent: `python scripts/slo_report.py LINES.jsonl --canary REV --incumbent REV`.

## Mitigate

- A new revision: roll the API back by revision name ([deployment.md](../deployment.md), Rollback).
- A dependency (database, provider): see `database-connectivity` and `gateway-stop`.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The burn rate falls below the ticket policy's 6 over 6 hours.

## Record

- The routes, the revision and the error budget spent.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
