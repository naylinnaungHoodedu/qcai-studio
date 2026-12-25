# Runbook: answer-rate

SLO answer rate. Alert definition: `infra/monitoring/alerts/slo.json` (`answer-rate`; package operations.slo answer-rate (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The share of `tutor.ledger.attempted` lines whose `decision` is answer falls below 1/2 (rolling 28 days, PD-79). The alert reads a shorter window: more than 1/2 of the lines over 6 hours are not answers, confirmed for 30 minutes. The row is reported for its first 28 days, and `--plan` prints its policy disabled. It stays disabled for the reporting period and the open D-06 decisions (Severity, below). A gap in the approvals (D-31, `no_approved_span`) is one possible cause of a low share. Others are the retrieval gate's own reasons: `no_query_terms`, `no_match`, `insufficient_coverage` and `below_floor`.

## Severity

SEV-2. A breach goes to the daily digest (`sev2-daily-digest`). The alert's rule (burn rate 1 over 6 hours) is a proposed deviation from PD-79 and waits for D-06. Enable the policy only after that decision, a minimum number of attempts under D-06, and the 28 days of reporting: without a minimum, one attempt that is not an answer can meet the threshold when it is the only one in 6 hours. No alert reads the full 28 days. This row has no page and no ticket: with an error budget of 1/2 the greatest possible burn rate is 2, below the package's page (14.4) and ticket (6) policies (`docs/operations/slo.md`, Alert thresholds).

## First 15 minutes

1. Read `delivered-abstention` by `abstention_reason`, and take the cause from the reasons that you find. `no_approved_span` also covers a contained answer that the legacy guard withheld; its `tutor.v1.legacy_guard_withheld` line names the check. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- An approval gap is the Content Owner's (D-31); a gate regression is rolled back ([deployment.md](../deployment.md), Rollback).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The share recovers to the objective or above it.

## Record

- The reasons and their counts.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
