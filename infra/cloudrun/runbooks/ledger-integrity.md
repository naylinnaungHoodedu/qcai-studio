# Runbook: ledger-integrity

Response-ledger conflicts and non-public spans excluded. Alert definition: `infra/monitoring/alerts/events.json` (`ledger-integrity`; infra/cloudrun/observability.md, Phase 3 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `tutor.ledger.conflict`: a ledger append found a conflicting record.
- `tutor.evidence.non_public_excluded`: a span whose licence class is not public was left out of evidence (an upstream guard failed; the exclusion held).

## Severity

SEV-2, to the daily digest (`sev2-daily-digest`). If non-public text was delivered rather than excluded, it is a SEV-1 data exposure instead.

## First 15 minutes

1. Read the `delivery` and `surface`. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check the manifest's licence flags for the corpus version in force.

## Mitigate

- Fix the upstream guard or the manifest; redeploy ([deployment.md](../deployment.md), Phase 3 runbook).

## Verify

- No new line for 24 hours; the ledger job verifies ok.

## Record

- The surface and revision; never the span text.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
