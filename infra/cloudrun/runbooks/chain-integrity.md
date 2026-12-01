# Runbook: chain-integrity

Audit-chain integrity: the security log, the response ledger and the gold chain. Alert definition: `infra/monitoring/alerts/events.json` (`chain-integrity`; infra/cloudrun/observability.md, Phase 1, Phase 3 and Phase 6 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The security-log verify job (`job` security_log) or the response-ledger job (`job` response_ledger) ends with a `status` other than ok.
- `v3.gold_verified` with `problem_count` above 0 (the gold chain).
- A security event that could not be recorded (`recorded` false).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`): an audit chain is broken or an audit record is missing.

## First 15 minutes

1. Read the job's `problems`, `first_seq`, `last_seq` and `head_hash`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Do not repair a chain in place; keep the database as it is for the investigation.

## Mitigate

- Run the verifier again read-only (`python -m app.workers.security_log`, `python -m app.workers.response_ledger`, `python -m app.workers.v3_queue verify-gold`).
- A restore is decided only under the disaster-recovery runbook; deployment steps are in [deployment.md](../deployment.md) (Phase 3 and Phase 6 runbooks).

## Verify

- The next verify run reports ok and an unchanged head.

## Record

- The sequence range and hashes; never a subject or response id.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
