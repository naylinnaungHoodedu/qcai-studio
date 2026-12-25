# Runbook: correct-abstention

SLO correct abstention (CA). Alert definition: `infra/monitoring/alerts/slo.json` (`correct-abstention`; package operations.slo correct-abstention (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- Correct abstention among labelled traffic falls below 9/10 (report first, then burn rate; PD-79). There is no input until labelled in-domain traffic exists, so no platform condition is created yet.

## Severity

SEV-2. A breach of the objective goes to the daily digest (`sev2-daily-digest`). A fast burn under the package's page policy (burn rate 14.4 over 1 hour, confirmed for 5 minutes) pages as SEV-1 (`sev1-page`); a slow burn under the ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`).

## First 15 minutes

1. Read the labelled sample once it exists; until then nothing fires.

## Mitigate

- A gate change that lowers it is rolled back ([deployment.md](../deployment.md), Rollback).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The share on the labelled sample meets the objective.

## Record

- The sample and the share.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
