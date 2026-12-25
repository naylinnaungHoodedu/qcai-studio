# Runbook: answer-rate

SLO answer rate. Alert definition: `infra/monitoring/alerts/slo.json` (`answer-rate`; package operations.slo answer-rate (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The share of `tutor.ledger.attempted` lines whose `decision` is answer falls below 1/2 (rolling 28 days; report first for 28 days, then burn rate; PD-79). Under D-31 every delivery abstains with `no_approved_span` until an asset is approved, so this row reports and does not alert yet.

## Severity

SEV-2. A breach of the objective goes to the daily digest (`sev2-daily-digest`). A fast burn under the package's page policy (burn rate 14.4 over 1 hour, confirmed for 5 minutes) pages as SEV-1 (`sev1-page`); a slow burn under the ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`).

## First 15 minutes

1. Read `delivered-abstention` by `abstention_reason`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- An approval gap is the Content Owner's (D-31); a gate regression is rolled back ([deployment.md](../deployment.md), Rollback).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The share recovers above the objective.

## Record

- The reasons and their counts.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
