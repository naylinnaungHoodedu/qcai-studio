# Runbook: retention-job-failed

The retention job failed. Alert definition: `infra/monitoring/alerts/events.json` (`retention-job-failed`; infra/cloudrun/observability.md, Phase 1 filters). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is. Since 2026-12-01 a simpler alert, made by hand, is configured to e-mail the Platform Owner when an execution of the job fails. No delivery test is recorded, and it does not replace this definition.

## Signal

- The retention job (`job` retention) ends with `status` failed (`infra/cloudrun/retention-job.md`).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`): expired data is kept longer than the retention policy says.

## First 15 minutes

1. Read the job's traceback class and `duration_ms`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check the database is reachable (`database-connectivity`).

## Mitigate

- Fix the cause and run the job once by hand (`retention-job.md`); the deployment steps are in [deployment.md](../deployment.md).

## Verify

- The next run ends `status` ok with its `deleted` count.

## Record

- The run times and the counts only.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
