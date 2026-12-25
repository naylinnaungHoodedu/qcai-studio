# Runbook: panel-availability

SLO panel availability (at least two families reachable). Alert definition: `infra/monitoring/alerts/slo.json` (`panel-availability`; package operations.slo panel-availability (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The share of `tutor.v2.run` lines with `panel_reached` true whose `panel_mode` is REDUCED-1 or ZERO (fewer than two members reached; FULL and REDUCED-2 reach at least two). The objective is at least 2 families (PD-79); the package fixes no share for it, so its burn threshold waits for D-06.

## Severity

SEV-2. A breach of the objective goes to the daily digest (`sev2-daily-digest`). A fast burn under the package's page policy (burn rate 14.4 over 1 hour, confirmed for 5 minutes) pages as SEV-1 (`sev1-page`); a slow burn under the ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`).

## First 15 minutes

1. Read `panel_mode` and `gateway-call-failures` by `kind`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- A provider outage: wait or disable that adapter by its documented switch (Phase 5 runbook in [deployment.md](../deployment.md)).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The share of FULL or REDUCED-2 panels recovers.

## Record

- The providers affected and the time degraded.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
