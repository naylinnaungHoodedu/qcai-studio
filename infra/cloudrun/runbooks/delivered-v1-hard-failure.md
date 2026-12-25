# Runbook: delivered-v1-hard-failure

Stop the line: a V1 hard failure delivered. Alert definition: `infra/monitoring/alerts/events.json` (`delivered-v1-hard-failure`; infra/monitoring/stop-the-line.md; infra/cloudrun/observability.md, Phase 4 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `tutor.v1.run` with `final` deliver and `hard_fail` true: a V1 run whose candidate hard-failed was delivered, which the V1 composition never allows.
- `tutor.v1.legacy_guard_withheld` with `check_id` V1.1 or V1.2: the legacy guard withheld a contained answer that failed V1 (an upstream defect; the learner got today's abstention). A `reason_code` that starts with `claude_` is a Claude answer that failed the check by its text, its citations or a cited source: compare the corpus and commit of the line's `versions` with the release, and look for a `claude_tutor.call` line shortly before it on the same revision (a clue only: the two share no id). A Claude answer withheld because its ledger record could not be prepared leaves no line of this kind, but `claude_tutor.failed` with the exception's class as `error`: `ClaudeRecordIncomplete` when the record would miss evidence, another class for any other fault. A Claude candidate without a validated outcome, or after the mode was switched off, is contained like any other answer and can leave this line without a `claude_` code.

## Severity

SEV-1. A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`): hold every release and promotion until it is cleared.

## First 15 minutes

1. Confirm the line: Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Note the revision and commit, the `mode`, `final_reason` and `outcomes` of the run, and the `surface` of a guard line.
3. If a hard-failed answer reached a learner (`final` deliver), treat it as unverified content delivered (plan 13.8 SEV-1).

## Mitigate

- Roll the API back to the previous revision by name ([deployment.md](../deployment.md), Rollback).
- If the line came from a configuration change, reload the previous package; never turn V1 off as a workaround (`V1_PIPELINE`, Phase 4 runbook).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- No new matching line for one hour on the serving revision.
- `/ready` reports the expected `v1` rules hash and package version.

## Record

- The run's enumerations only (check id, reason code, surface, revision, commit); never the question or the rendered text.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
