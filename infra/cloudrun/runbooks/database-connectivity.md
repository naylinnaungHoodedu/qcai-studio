# Runbook: database-connectivity

Cloud SQL connect timeouts and keepalive gaps. Alert definition: `infra/monitoring/alerts/events.json` (`database-connectivity`; infra/cloudrun/observability.md, Phase 3 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `db.connect.timeout`: a new Cloud SQL connection outlived its 30 s bound.
- `db.connect.keepalive_unset`: a connection's socket refused a keepalive option, so a read on a dead peer is not bounded on it.

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`); a sustained outage is `service-outage` (SEV-1).

## First 15 minutes

1. Check the Cloud SQL instance state and the connector (read-only). Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Read `db-dead-connections` (DI-21) for dead pool connections, and search for `db.session.dead_connection`: sessions whose connection died while they were open.

## Mitigate

- Replace the instance's revision if connections stay stuck (Phase 3 runbook in [deployment.md](../deployment.md)).

## Verify

- No new line for one hour; the ledger coverage holds within its horizon.

## Record

- The times, the revision and the `option` or `slot_free` values.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
