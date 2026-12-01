# Runbook: x5-event

An X5 event: a model change or a CUSUM alarm raises the audit rate. Alert definition: `infra/monitoring/alerts/events.json` (`x5-event`; infra/cloudrun/observability.md, Phase 6 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `v3.x5_event` (`kind` model_change or cusum_alarm): the audit rate rises to 1/5 for the next 1500 deliveries.

## Severity

SEV-3, a ticket (`sev3-ticket`); a sustained alarm is `sustained-cusum-alarm` (SEV-1).

## First 15 minutes

1. Read `kind`, `model_key` and the versions. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- Confirm the model change was intended; keep the audit rate; nothing to roll back unless the change was not intended ([deployment.md](../deployment.md), Phase 6 runbook).

## Verify

- The X5 window closes after its deliveries.

## Record

- The model key and versions.
- A SEV-3 is a ticket; it needs no post-mortem. Open an incident row only if it turns out to be SEV-1 or SEV-2.
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
