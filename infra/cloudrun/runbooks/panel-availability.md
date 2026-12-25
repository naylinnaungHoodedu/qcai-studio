# Runbook: panel-availability

SLO panel availability (at least two families reachable). Alert definition: `infra/monitoring/alerts/slo.json` (`panel-availability`; package operations.slo panel-availability (PD-79)). Provisional until D-06 and D-18 (exit P). **No policy sends this alert:** `monitoring_config.py --plan` prints no policy for it, because the package fixes no share for this objective and a burn threshold needs one (D-06). Run the Signal check by hand.

## Signal

- The share of `tutor.v2.run` lines with `panel_reached` true whose `panel_mode` is REDUCED-1 or ZERO (fewer than two members reached; FULL and REDUCED-2 reach at least two). The objective is at least 2 families (PD-79); the package fixes no share for it, so its burn threshold waits for D-06.

## Severity

SEV-2 for a missed objective. **No alert exists for this row yet**, neither a page, a ticket nor a digest entry: the package fixes no share, so no burn threshold can be computed before D-06.

## First 15 minutes

1. Read `panel_mode` and `gateway-call-failures` by `kind`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- A provider outage: wait or disable that adapter by its documented switch (Phase 5 runbook in [deployment.md](../deployment.md)).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The share of FULL or REDUCED-2 panels recovers.

## Record

- The providers affected and the time degraded.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
