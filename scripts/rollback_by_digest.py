"""Plan a rollback by image digest (plan G L1772 "rollback by digest"; 13.6 "Rollback by image digest and manifest hash";
Phase 11 design E2, E14e, E20).

Plan only: it reads committed deployment records, a manifest and the withdrawals list, prints the rollback commands and
runs nothing. It imports no process API (the plan-only class of apps/api/tests/test_cloud_write_gate.py), and every
printed command that changes Cloud Run is marked "cloud write, D-05 approval": it needs the Platform Owner and a D-05
release approval, and an operator runs it (infra/cloudrun/deployment.md "Rollback").

The target is, for --service, the previous release in deploy/records/: the newest record before the latest one whose
serving image digest for that service differs from the latest's. The plan names the target's digest, revision, commit,
corpus_version and configuration package sha256 (from its /ready versions; a record before slice 11-A has none, and the
plan says "not recorded").

It refuses (exit 1, nothing printed as a plan) when:
  - the target record has no serving image digest for the service (a digest is the only thing a rollback deploys);
  - for qcai-api, the --manifest given (the target commit's corpus/public/manifest.json, for example from
    `git show <commit>:corpus/public/manifest.json`) has a corpus_version other than the one the target record names;
  - for qcai-api, that manifest approves (public_service on a public-plane item not marked unbound) an item listed in
    corpus/public/withdrawals.json (design E14e: a withdrawn item is never served again, whatever a manifest names). The
    list arrives with slice 11-D; until then a missing file is an empty list. A file that cannot be read as a list of
    withdrawals is refused, never treated as empty.
Rollback order: the API first, then the frontend (deployment.md, Phase 4).
For qcai-api, a target whose record names no asset_source (every record before V-1, and a V-1 image always reports it)
is a pre-V-1 image, which refuses ASSET_SOURCE=mount at start-up in every environment. Step 1 (`gcloud run deploy --image`)
keeps the service's environment, so the plan puts a step 0 first: set ASSET_SOURCE=checkout on the service and confirm
/ready, before the digest deploy (V1-R3-01). A revision-name rollback to a pre-V-1 revision keeps that revision's own
environment and needs no step 0.

Run: python scripts/rollback_by_digest.py --service qcai-api --manifest <target manifest.json> [--records deploy/records]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RECORDS = REPO_ROOT / "deploy" / "records"
DEFAULT_WITHDRAWALS = REPO_ROOT / "corpus" / "public" / "withdrawals.json"
DEFAULT_PROJECT = "naylinnaung"
DEFAULT_REGION = "us-central1"
SERVICES = ("qcai-api", "qcai-frontend")
WRITE_MARK = "# cloud write, D-05 approval"
SERVING_DIGEST = re.compile(r"(?P<image>[a-z0-9.-]+(?:/[a-z0-9._-]+)+)@(?P<digest>sha256:[0-9a-f]{64})")
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")


class RollbackRefused(Exception):
    """The target cannot be rolled back to; the message says why."""


def load_records(directory: Path) -> list[tuple[str, dict]]:
    """The committed deployment records, oldest first (file names are the recorded UTC time)."""
    records = [(path.name, json.loads(path.read_text(encoding="utf-8"))) for path in sorted(directory.glob("*.json"))]
    if not records:
        raise RollbackRefused(f"no deployment record in {directory}")
    return records


def _entry(record: dict, service: str) -> dict | None:
    return next((entry for entry in record.get("services", []) if entry.get("service") == service), None)


def serving_route(record: dict, service: str) -> dict | None:
    """The one route serving 100% of the service's traffic, if the record has exactly that."""
    entry = _entry(record, service) or {}
    serving = [route for route in entry.get("traffic", []) if int(route.get("percent") or 0) > 0]
    return serving[0] if len(serving) == 1 and int(serving[0].get("percent") or 0) == 100 else None


def serving_digest(record: dict, service: str) -> str | None:
    route = serving_route(record, service)
    digest = (route or {}).get("image_digest")
    return digest if isinstance(digest, str) and SERVING_DIGEST.fullmatch(digest) else None


def previous_record(records: list[tuple[str, dict]], service: str) -> tuple[str, dict]:
    """The newest record before the latest whose serving digest for `service` differs from the latest's."""
    latest_digest = serving_digest(records[-1][1], service)
    for name, record in reversed(records[:-1]):
        if serving_digest(record, service) != latest_digest or serving_digest(record, service) is None:
            return name, record
    raise RollbackRefused(f"no record before {records[-1][0]} serves another digest of {service}")


def load_withdrawals(path: Path) -> list[dict]:
    """corpus/public/withdrawals.json: a list of {"item_id": ..., "sha256": ...} entries (at least one of the two), or an
    object holding that list under "withdrawals". Missing: an empty list until slice 11-D adds the file."""
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RollbackRefused(f"{path.name} cannot be read ({type(error).__name__}); a rollback needs the withdrawals list") from error
    entries = payload.get("withdrawals") if isinstance(payload, dict) else payload
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and any(isinstance(entry.get(key), str) and entry[key] for key in ("item_id", "sha256")) for entry in entries
    ):
        raise RollbackRefused(f"{path.name} is not a list of withdrawals (each with an item_id or a sha256)")
    return entries


def approved_items(manifest: dict) -> list[dict]:
    """The items a manifest approves for public service. Wider than the application's rule, which also applies the
    package's Q-10 unbound lists: a wider set can only refuse more."""
    return [
        item for item in manifest.get("items", [])
        if isinstance(item, dict) and item.get("public_service") is True and item.get("plane") == "public" and item.get("bound") is not False
    ]


def withdrawn_approvals(manifest: dict, withdrawals: list[dict]) -> list[str]:
    ids = {entry["item_id"] for entry in withdrawals if entry.get("item_id")}
    hashes = {entry["sha256"] for entry in withdrawals if entry.get("sha256")}
    return sorted(item.get("id", "?") for item in approved_items(manifest) if item.get("id") in ids or item.get("sha256") in hashes)


def plan(
    records: list[tuple[str, dict]], service: str, manifest: dict | None, withdrawals: list[dict], project: str, region: str
) -> list[str]:
    """The rollback plan's lines. Raises RollbackRefused."""
    target_name, target = previous_record(records, service)
    digest_ref = serving_digest(target, service)
    if digest_ref is None:
        raise RollbackRefused(f"{target_name} records no serving image digest for {service}; a rollback deploys a digest only")
    commit = target.get("commit")
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
        raise RollbackRefused(f"{target_name} names no full commit")
    image, digest = SERVING_DIGEST.fullmatch(digest_ref).group("image", "digest")
    revision = serving_route(target, service).get("revision")
    ready = (_entry(target, service) or {}).get("ready") or {}
    corpus_version = ready.get("corpus_version")
    config_sha = ready.get("config_package_sha256")

    lines = [
        f"Rollback plan for {service}: target {target_name} (the latest is {records[-1][0]}).",
        f"  image digest: {image}@{digest}",
        f"  revision: {revision or 'not recorded'}",
        f"  commit: {commit}",
        f"  the target record's own checks: {'passed' if target.get('ok') is True else 'FAILED (read its problems first)'}",
        f"  corpus_version: {corpus_version or 'not recorded (a record before slice 11-A)'}",
        f"  config package sha256: {config_sha or 'not recorded (a record before slice 11-A)'}",
    ]
    if service == "qcai-api":
        if manifest is None:
            raise RollbackRefused("qcai-api needs --manifest: the target commit's corpus/public/manifest.json")
        if corpus_version and manifest.get("corpus_version") != corpus_version:
            raise RollbackRefused(
                f"the manifest's corpus_version {manifest.get('corpus_version')!r} is not the target's {corpus_version!r}"
            )
        withdrawn = withdrawn_approvals(manifest, withdrawals)
        if withdrawn:
            raise RollbackRefused(f"the target's manifest approves withdrawn item(s): {', '.join(withdrawn)}")
        lines.append(
            f"  withdrawals: none of the {len(withdrawals)} listed is approved by the target manifest"
            + ("" if corpus_version else " (the record names no corpus_version: confirm the manifest is the target commit's)")
        )
    pre_v1_api = service == "qcai-api" and not ready.get("asset_source")
    if service == "qcai-api":
        lines.append(
            f"  asset_source: {ready['asset_source']}" if ready.get("asset_source")
            else "  asset_source: not recorded (a pre-V-1 image: it refuses ASSET_SOURCE=mount, so step 0 comes first)"
        )
    lines.append("Steps (an operator runs each, after the approvals):")
    if pre_v1_api:
        lines += [
            f"0. gcloud run services update {service} --update-env-vars ASSET_SOURCE=checkout --project {project} --region {region} "
            f"--quiet  {WRITE_MARK}",
            "   then confirm /ready shows asset_source checkout and source_assets 0 against source_assets_approved, before step 1."
            " A pre-V-1 image refuses ASSET_SOURCE=mount at start-up and step 1 keeps the service's environment, so without"
            " step 0 the rollback revision never starts (V1-R3-01). Routing traffic to the target revision by name (step 2's"
            " second form) keeps that revision's own environment and needs no step 0.",
        ]
    lines += [
        f"1. python scripts/deploy_by_digest.py --service {service} --commit {commit} --digest {digest} --execute --no-pin  {WRITE_MARK}",
        f"   which runs: gcloud run deploy {service} --image {image}@{digest} --project {project} --region {region} --no-traffic "
        f"--tag c-{commit[:12]} --quiet  {WRITE_MARK}",
        f"2. gcloud run services update-traffic {service} --to-revisions <the revision step 1 printed>=100 --project {project} "
        f"--region {region} --quiet  {WRITE_MARK}",
        f"   or, while the target revision still exists: gcloud run services update-traffic {service} --to-revisions "
        f"{revision or '<target revision>'}=100 --project {project} --region {region} --quiet  {WRITE_MARK}",
        f"3. python scripts/deployment_record.py --commit {commit} --backup-id <backup id> --write deploy/records, then commit the record by PR",
        "Plan only. Nothing was run.",
    ]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--service", required=True, choices=SERVICES)
    parser.add_argument("--records", type=Path, default=DEFAULT_RECORDS)
    parser.add_argument("--manifest", type=Path, help="the target commit's corpus/public/manifest.json (required for qcai-api)")
    parser.add_argument("--withdrawals", type=Path, default=DEFAULT_WITHDRAWALS)
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--region", default=DEFAULT_REGION)
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8")) if args.manifest else None
        lines = plan(load_records(args.records), args.service, manifest, load_withdrawals(args.withdrawals), args.project, args.region)
    except RollbackRefused as refusal:
        print(f"Rollback refused: {refusal}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
