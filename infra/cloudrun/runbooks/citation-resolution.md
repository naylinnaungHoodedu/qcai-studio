# Runbook: citation-resolution

SLO citation resolution. Alert definition: `infra/monitoring/alerts/slo.json` (`citation-resolution`; package operations.slo citation-resolution (PD-80)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `citations.unresolved_on_read`: a stored citation no longer resolves (engineering gate 100%, rolling 7 days, PD-80). An unresolvable citation is a stop-the-line trigger (plan L2380).

## Severity

SEV-1. Any miss is an incident: it pages (`sev1-page`).

## First 15 minutes

1. Read the surface and the revision. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Compare the corpus version in force with the version the citation was made under.

## Mitigate

- Run the citation migration (Phase 2 runbook in [deployment.md](../deployment.md)) or roll back to the corpus version that resolves.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- No miss for 7 days.

## Record

- The corpus versions and the count.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
