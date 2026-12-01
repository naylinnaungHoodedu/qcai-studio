# Runbook: gateway-stop

Model gateway stopped, unshared, unread or its stores unavailable. Alert definition: `infra/monitoring/alerts/events.json` (`gateway-stop`; infra/cloudrun/observability.md, Phase 5 and Phase 11 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `gateway.stopped` with `reason` budget_breach: a call reported a cost above its reservation, and the gateway stopped.
- `gateway.stop_unshared`, `gateway.stop_unread`, `gateway.budget_unavailable`, `gateway.rate_limit_unavailable` or `gateway.egress_refused`: the shared stop or a store could not be used, or egress was refused.
- The security event `gateway.stop_cleared`: an operator cleared a stored stop.

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`). The payload and secret stops are SEV-1 (`learner-state-in-evidential-prompt`, `secret-or-licensed-text-in-logs`).

## First 15 minutes

1. Read the stored stops: `python -m app.workers.gateway_stop`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. For a store fault, check `database-connectivity`.

## Mitigate

- Fix the cause, then clear the stop and roll a new revision (Phase 5 runbook in [deployment.md](../deployment.md)). A stopped instance stays stopped until it is replaced.

## Verify

- `/ready` `gateway.state` is open on the new revision; no new stop line.

## Record

- The reason, the registry and who cleared the stop (role only).
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
