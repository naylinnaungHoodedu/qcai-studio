# Runbook: gateway-spend-cap

Spend at cap (AC-11-8) and the 80% budget event. Alert definition: `infra/monitoring/alerts/events.json` (`gateway-spend-cap`; infra/cloudrun/observability.md, Phase 5 and Phase 11 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `gateway.budget_exhausted`: a budget window (the registry day, a provider day or the registry month) is spent; it is logged once per registry and window across all instances, and calls past it are refused (AC-11-8).
- `gateway.budget_alert`: 80% of the daily budget is spent (Phase 5).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`). Refusal is the designed behaviour at the cap; the alert makes it visible.

## First 15 minutes

1. Read `registry`, `window`, `provider`, `units` and `spent`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check whether the spend is expected traffic or a loop (the `gateway.call` counts by `adapter_id`).

## Mitigate

- Expected: leave the cap; a higher cap is a package change approved under A-15 and Q-20, never an environment override.
- A loop or abuse: roll back the revision that causes it ([deployment.md](../deployment.md), Phase 5 runbook).

## Verify

- At the next UTC day or month the window's rows start unflagged and calls are served again.

## Record

- The window, the units and the cause.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
