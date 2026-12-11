# Runbook: asset-store-hash-mismatch

A mounted media object's sha256 differs from the manifest. Alert definition: `infra/monitoring/alerts/events.json` (`asset-store-hash-mismatch`; infra/cloudrun/observability.md, Phase 11 media (slice 11-D)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `asset_store.hash_mismatch` with an `item_id`, from a revision running with `ASSET_SOURCE=mount` and `MEDIA_VERIFY=sha256` (PD-114): the background verification read the object at `media/sha256/<sha256>` and its hash or size differs from the manifest's, or the object could not be read. One line per object per instance start.
- That instance never serves the object again: its requests are 404 "Source asset not found." (SC-11D-11). The catalogue built at start-up still lists it, so `/ready` `source_assets` does not change.
- `asset_store.verification_done` on the same instance gives the `verified` and `mismatched` counts and the `seconds` the check took.

## Severity

SEV-1, paged (`sev1-page`). The bucket holds bytes that are not the approved bytes under an approved object's name, or an object the mount cannot read: either the bucket was written by something other than the staging plan or the mount is failing.

## First 15 minutes

1. Read the `item_id` and the revision from the line. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `corpus_version`).
2. Count the instances that logged it: every instance that started since the object changed logs it once.
3. Compare the object's listing (size and update time) with `scripts/check_asset_store.py`'s expected set, from an owner export; never download the object to a workstation.

## Mitigate

- A substituted object: restage the approved bytes from the staging tree with the plan `scripts/stage_assets.py` prints (a cloud write under D-05), then start new instances, which hash the object again. Until then the object stays out of service on every instance that found the mismatch.
- A mount that cannot read the object: check the mount as the section "Video serving (V-1): the media mount" of [deployment.md](../deployment.md) describes; a new instance hashes it again.
- If the item must not be served at all, withdraw it (`scripts/stage_assets.py --withdraw`) instead.

## Verify

- New instances log `asset_store.verification_done` with `mismatched` 0 and no `asset_store.hash_mismatch` line, and the item's range request is 206.

## Record

- The item id, the revision, the instance count and what changed the object (from the bucket's audit log).
- A SEV-1 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
