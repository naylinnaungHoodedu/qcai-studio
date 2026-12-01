# Runbook: config-override

A configuration override outside development. Alert definition: `infra/monitoring/alerts/events.json` (`config-override`; infra/cloudrun/observability.md, Phase 1 to Phase 11 overrides). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The security event `config.override` outside development, for any override but corpus governance (that one is `governance-override`). Its `details` name the override (observability.md lists every key, Phase 1 to Phase 11).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`): an override is allowed only as a recorded, temporary decision.

## First 15 minutes

1. Read the `details` key and the revision. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Match it against an approved change record (`infra/cloudrun/FREEZE.md`).

## Mitigate

- No approval: remove the setting (by name) and redeploy ([deployment.md](../deployment.md)).
- Approved: record its end date; the override is removed when the record says.

## Verify

- No `config.override` line for that key on the next revision.

## Record

- The key, the revision and the approval it rests on.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
