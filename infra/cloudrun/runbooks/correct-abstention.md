# Runbook: correct-abstention

SLO correct abstention (CA). Alert definition: `infra/monitoring/alerts/slo.json` (`correct-abstention`; package operations.slo correct-abstention (PD-79)). Provisional until D-06 and D-18 (exit P). **No policy sends this alert:** `monitoring_config.py --plan` prints no policy for it, because the row has no input until labelled in-domain traffic exists. Until then the Signal check has no input either.

## Signal

- Correct abstention among labelled traffic falls below 9/10 (report first, then burn rate; PD-79). There is no input until labelled in-domain traffic exists, so no platform condition is created yet.

## Severity

SEV-2. A breach goes to the daily digest (`sev2-daily-digest`): more than 1/10 wrong over 6 hours, confirmed for 30 minutes. This breach policy is a proposed deviation from PD-79 and waits for D-06. A slow burn under the package's ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`). This row has no page: with an error budget of 1/10 the greatest possible burn rate is 10, below the page policy's 14.4 (`docs/operations/slo.md`, Alert thresholds). None of these policies can be created before the row has an input.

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
