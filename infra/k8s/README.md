# infra/k8s: quarantined manifests

These Kubernetes manifests are not a deploy path. Production is Cloud Run (`infra/cloudrun/deployment.md`): images are
built by Cloud Build from one commit and deployed by digest with `scripts/deploy_by_digest.py`.

The manifests here reference images by `:latest` and are never applied by any script or workflow in this repository.
`scripts/check_supply_chain_pins.py` (Phase 11 design E17a) excludes this directory from its `:latest` rule only while
this file says so; without it, every `:latest` image line here fails the check.
