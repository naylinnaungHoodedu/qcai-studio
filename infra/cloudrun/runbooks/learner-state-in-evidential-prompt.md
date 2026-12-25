# Runbook: learner-state-in-evidential-prompt

Stop the line: learner state in an evidential prompt. Alert definition: `infra/monitoring/alerts/events.json` (`learner-state-in-evidential-prompt`; infra/monitoring/stop-the-line.md; infra/cloudrun/observability.md, Phase 5 SLIs (a stop)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `gateway.stopped` with `reason` payload_violation: the payload policy refused a model request carrying learner text or an identifier (`identifier_in_payload`, `learner_text`) or a request outside the locked claim set, and the gateway stopped.

## Severity

SEV-1. A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`): hold every release and promotion until it is cleared.

## First 15 minutes

1. Confirm the line and its `origin` (`instance` for the stopping instance, `shared` for one that adopted the stop). Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. The stop holds: every instance's V2 mode stays off. Do not clear it yet.
3. Read the stored stops with `python -m app.workers.gateway_stop` (Phase 5 runbook in [deployment.md](../deployment.md)).

## Mitigate

- Find the code path that built the payload from the revision's commit; fix it on a branch with a test that reproduces the refused payload.
- Release the fix under the freeze procedure; only then clear the stop (`python -m app.workers.gateway_stop --clear <registry>`) and roll a new revision.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- No `gateway.stopped` line with payload_violation for 24 hours after the new revision serves.
- `/ready` `gateway.state` is `open` on the new revision.

## Record

- Decide with the Security Lead whether learner data left the platform; if it did, also declare a privacy incident (`privacy-incidents`).
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
