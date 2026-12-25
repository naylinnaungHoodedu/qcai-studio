# Runbook: sustained-cusum-alarm

Stop the line (plan recommendation): a sustained CUSUM alarm. Alert definition: `infra/monitoring/alerts/events.json` (`sustained-cusum-alarm`; infra/monitoring/stop-the-line.md; infra/cloudrun/observability.md, Phase 9 SLIs (drift)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `ranking.sustained_alarm`: a CUSUM drift alarm (X5) that stays raised. The plan recommends that it also stops the line (L2381-2383, stricter than the paper).

## Severity

SEV-1. A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`): hold every release and promotion until it is cleared. Promotions are held while it is raised; the audit rate is 1/5 inside the X5 window.

## First 15 minutes

1. Read `python -m app.workers.ranking status` (`cusum`, `holds_open`) and the `ranking.alarm` lines before it. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Confirm that the ranking holds its promotions and that the X5 window was raised (`v3.x5_event`).

## Mitigate

- Investigate the stream that drifted (a provider or model change, `ranking.model_change`); keep the incumbents; never demote by hand.
- Follow the Phase 9 runbook in [deployment.md](../deployment.md) for the stop and `clear-stop`.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The alarm clears and every X5 window raised under the hold closes (Phase 9 SLIs, drift).

## Record

- The stream, the model keys and versions, and the window; never a learner or response id.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
