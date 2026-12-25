# Runbook: governance-override

Stop the line: corpus governance overridden. Alert definition: `infra/monitoring/alerts/events.json` (`governance-override`; infra/monitoring/stop-the-line.md; infra/cloudrun/observability.md, Phase 1 filters). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `startup` with `governance_enforced` false: an instance started with corpus governance off.
- The security event `config.override` with `details.corpus_governance_disabled`: an override of governance outside development.

## Severity

SEV-1. A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`): hold every release and promotion until it is cleared. Disabling governance is never a rollout workaround (`infra/cloudrun/FREEZE.md`, governance stays on).

## First 15 minutes

1. Confirm the revision and its environment from the line. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check `/ready` `governance_enforced` on every serving revision.

## Mitigate

- Roll traffic back to the last revision with governance on, by revision name: a digest brings no setting back ([deployment.md](../deployment.md), Rollback).
- Correct the environment setting (by name, never by value) and redeploy under the freeze procedure.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- Every serving revision reports `governance_enforced` true on `/ready` and on its `startup` line.
- No `config.override` line naming `corpus_governance_disabled` after the fix.

## Record

- Name the setting and revision; list the requests served while governance was off by route template and count only.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
