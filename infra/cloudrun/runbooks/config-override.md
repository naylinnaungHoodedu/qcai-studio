# Runbook: config-override

A configuration override outside development. Alert definition: `infra/monitoring/alerts/events.json` (`config-override`; infra/cloudrun/observability.md, configuration overrides, including Phase 12 containment). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The security event `config.override` outside development, for any override but corpus governance (that one is `governance-override`). Its `details` name the override (observability.md lists the keys by phase).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`). Each change needs a recorded decision. The containment switch follows the incident procedure below.

## First 15 minutes

1. Read the `details` key and the revision. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Match it against an approved change record (`infra/cloudrun/FREEZE.md`).

## Mitigate

- For `retrieval_kill_switch_abstain_only`, the event confirms protective containment. Keep containment active. Record the revision and verify the expected abstentions. Remove the setting only on the recorded decision of the incident lead after the underlying condition is resolved.
- For other overrides without approval, remove the setting by name and redeploy ([deployment.md](../deployment.md)).
- For other approved overrides, record the end date and remove the setting when the record requires it.

## Verify

- During retrieval containment, verify the safe abstentions and keep the control active. After the approved return to service, confirm the containment event is absent on the replacement revision. For other removed overrides, confirm the corresponding key is absent.

## Record

- The key, the revision and the approval it rests on.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
