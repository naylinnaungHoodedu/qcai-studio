# Runbook: review-loop-stop

A V3, ranking or EHMF stop, or a stop that cannot be read. Alert definition: `infra/monitoring/alerts/events.json` (`review-loop-stop`; infra/cloudrun/observability.md, Phase 6, Phase 7 and Phase 9 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `v3.stop` with `active` true, or `v3.stop_unread`: the V3 queue-age stop holds or cannot be read (tier 1 is withheld).
- `ranking.stop` or `ranking.stop_unread`: a replay mismatch stopped the ranking, or the stop cannot be read.
- `ehmf.stop` or `ehmf.stop_unread`: the EHMF stop asks for a revert, or cannot be read.

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`).

## First 15 minutes

1. Read the status: `python -m app.workers.v3_queue status`, `python -m app.workers.ranking status`, `python -m app.workers.ehmf status`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- V3: work the queue down; the stop clears by itself. Ranking: `replay --check`, then `clear-stop` with its cause. EHMF: reload the prior package. Each step is in the Phase 6, 7 and 9 runbooks of [deployment.md](../deployment.md).

## Verify

- The status line reports the stop clear.

## Record

- The stop, its reason and the time it held.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
