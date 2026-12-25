# Runbook: secret-or-licensed-text-in-logs

Stop the line: licensed text or a secret in logs. Alert definition: `infra/monitoring/alerts/events.json` (`secret-or-licensed-text-in-logs`; infra/monitoring/stop-the-line.md; infra/cloudrun/observability.md, Phase 5 SLIs (a stop)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is. Even then it covers only a secret. A person must notice licensed text.

## Signal

- `gateway.stopped` with `reason` secret_in_logs: a secret reached a log record and the gateway stopped.
- Licensed text has no runtime event. Its source is the research-log scan step in CI (`scripts/scan_research_logs.py --repo --require-zero`) failing on main, or a declared incident.

## Severity

SEV-1. A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`): hold every release and promotion until it is cleared.

## First 15 minutes

1. Identify the log line or file. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`). The secret itself is not in the line, which shows one of these in its place: `[REDACTED]`; only a class, when the secret stood in the text of an exception or of another object (`<module.Class object>`), because that text is never written; or `[... withheld: ...]`, when it stood in a list or dict that the line leaves out. It shows nothing in its place when the logging call hands over a value that the message does not use, so read the call too. The gateway stops at its next call after the line, so look at the lines of the same instance from the stop back to the call before it.
2. Rotate any secret that reached a log at once (`infra/cloudrun/provider-key-rotation.md`).
3. For licensed text, find the commit or log that carries it; do not copy the text into any record.

## Mitigate

- Ask the Platform Owner to restrict or purge the affected log entries at the hosting layer (a cloud write, D-05).
- Fix the logging call (the field rule of `apps/api/tests/test_log_events.py`) or remove the text from the tree; roll a new revision ([deployment.md](../deployment.md)).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The scan passes on main with `--require-zero`.
- After the rotation, the old secret is refused; the gateway stop is cleared only after the fix serves.

## Record

- Name the field or file, never the secret or the text. Licensed text that left the private plane is a data exposure (plan 13.8 SEV-1).
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
