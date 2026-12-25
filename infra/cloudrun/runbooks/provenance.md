# Runbook: provenance

SLO provenance. Alert definition: `infra/monitoring/alerts/slo.json` (`provenance`; package operations.slo provenance (PD-80)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `tutor.ledger.append_failed` with `delivery` legacy: a delivered response has no ledger record (engineering gate 100%, rolling 7 days, PD-80; a plan L stop).

## Severity

SEV-1. Any miss is an incident: it pages (`sev1-page`).

## First 15 minutes

1. Read `stage` and `error` (class). Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check `database-connectivity`; run `python -m app.workers.response_ledger --coverage-since <time>`.

## Mitigate

- Fix the cause; the ledger coverage rules are in the Phase 3 runbook of [deployment.md](../deployment.md).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- No `append_failed` line for 7 days and `--coverage-since` reports no unrecorded turn.

## Record

- The attempts lost, by count.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
