# Runbook: asset-store-withdrawn-approved

A withdrawn item is still approved by the deployed manifest. Alert definition: `infra/monitoring/alerts/events.json` (`asset-store-withdrawn-approved`; infra/cloudrun/observability.md, Phase 11 media (slice 11-D)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `asset_store.withdrawn_approved` with an `item_id`: a governed start-up found an approved manifest item that `corpus/public/withdrawals.json` lists by its id or its sha256 (PD-117). One line per item per instance start.
- The item is not served: the asset routes give the "not approved" 404 for it by name and by id, the catalogue does not list it and the media store gives it the state `withdrawn`. `/ready` shows `source_assets` below `source_assets_approved`.

## Severity

SEV-1, paged (`sev1-page`). Nothing withdrawn reaches a learner, but the deployed manifest and the licence register still approve an item that was withdrawn, and start-up continues (SC-11D-9): the approval must go in the next release.

## First 15 minutes

1. Read the `item_id` and the revision from the line. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `corpus_version`).
2. Confirm the item is not served: `/ready` shows `source_assets` below `source_assets_approved`, and a request for the item by id is the "not approved" 404.
3. Find the withdrawals entry for the item in `corpus/public/withdrawals.json` at the deployed commit, and its `basis`.

## Mitigate

- Withdraw the approval in the manifest and its row in `corpus/license-register.csv` in one pull request, and release it ([deployment.md](../deployment.md)). `python scripts/validate_corpus.py --check-public-assets` fails until both are withdrawn.
- Never remove the withdrawals entry to make the alert stop, and never roll back to a release whose manifest approves the item: `scripts/rollback_by_digest.py` refuses that target.

## Verify

- The next start-up has no `asset_store.withdrawn_approved` line, and `/ready` shows `source_assets` equal to `source_assets_approved` when every other approved object is present.

## Record

- The item id, the withdrawals entry's `basis`, the revision and the commit of the release that withdrew the approval.
- A SEV-1 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
