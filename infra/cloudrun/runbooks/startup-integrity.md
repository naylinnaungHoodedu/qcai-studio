# Runbook: startup-integrity

Start-up integrity: span ids, manifest drift and unavailable components. Alert definition: `infra/monitoring/alerts/events.json` (`startup-integrity`; infra/cloudrun/observability.md, Phase 2 to Phase 9 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `startup` with `duplicate_span_ids` or `manifest_drift` above 0.
- A component reports itself unavailable at start-up: `tutor.v1.unavailable`, `tutor.v2.unavailable`, `v3.unavailable`, `ehmf.unavailable` or `ranking.unavailable` (their `reason`).
- `tutor.v2.on_downgraded` or `gateway.retired_setting` (a setting that is refused or retired).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`). A governed build that drifts does not start at all, so a line here comes from a build that should be checked.

## First 15 minutes

1. Read the line's `reason` and the revision. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Compare `/ready` with the expected package version and sha256 and the corpus version.

## Mitigate

- Package or manifest mismatch: redeploy the commit whose package and manifest agree ([deployment.md](../deployment.md), Phase 2 runbook).
- A retired or refused setting: remove it from the environment (by name).

## Verify

- The next `startup` line has no drift, no duplicate span ids and no unavailable component.

## Record

- The reason, the revision and the package and corpus versions.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
