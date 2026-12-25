# Runbook: verification-completion

SLO verification completion before delivery. Alert definition: `infra/monitoring/alerts/slo.json` (`verification-completion`; package operations.slo verification-completion (PD-80)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- A `tutor.v2.run` line with `passed_v1` true and `completed` false: a response that passed V1 was not fully verified by V2 before delivery (engineering gate 100%, rolling 7 days, PD-80; any miss is an incident).

## Severity

SEV-1. Any miss is an incident: it pages (`sev1-page`).

## First 15 minutes

1. Read `panel_mode`, `degraded_mode` and `calls` on the line. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check `gateway-stop` and `gateway-spend-cap`: a stopped or capped panel cannot complete.

## Mitigate

- Fix the panel's cause; if unverified content reached a learner, it is SEV-1 by plan 13.8; roll back ([deployment.md](../deployment.md), Phase 5 runbook).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- No miss for 7 days.

## Record

- The panel mode and the cause.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
