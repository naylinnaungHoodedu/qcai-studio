"""Check the private media bucket against PD-123's retention rule and its access policy, from owner exports (Phase 11
slice 11-D; design E14d, E14e; PD-116, PD-123; DI-165). It reads files only: no cloud call, and no write command in any
string (the cloud-write gate's fourth class, apps/api/tests/test_cloud_write_gate.py).

Run: python scripts/check_asset_store.py --listing FILE --iam-policy FILE --api-member MEMBER --staging-member MEMBER
         [--manifest PATH] [--previous-manifest PATH] [--withdrawals PATH] [--records DIR] [--project ID] [--region REGION]

Inputs, each an owner export or the operator's own value:
- --listing: the JSON of `gcloud storage ls --json gs://<bucket>/**`, or one gs:// URL per line (one bucket);
- --iam-policy: the JSON of `gcloud storage buckets get-iam-policy gs://<bucket> --format=json`;
- --api-member and --staging-member: the API's and the staging identity's members as the policy writes them (for example
  serviceAccount:<address>), given by the operator and never defaulted;
- the current manifest, an optional --previous-manifest and the withdrawals list, read with app.core.withdrawals. With
  --previous-manifest, the two releases are read from the deployment records (--records) as scripts/stage_assets.py
  reads them (release_manifests: the planner's one selection, in which a split, canary, record is never a release,
  DI-198), and each manifest must name its release's recorded corpus_version (SC-11D-29); otherwise the check is
  refused (exit 1). Both manifests are read through corpus governance before either is bound to a release (R79-01,
  SC-11D-32): the corpus_version compared is the one governance computed from the items, and a manifest that fails
  governance (a copy whose generated field its items no longer compute, after an approval edit) is refused by name
  (exit 2) before any line of the inventory is printed. The keep set holds governance's approved items.

It fails (exit 1) on:
- an object outside PD-123's keep set (approved by the current or the previous release's manifest, less the withdrawn;
  without --previous-manifest the keep set is the current release's only), or not named media/sha256/<64 hex>;
- a current approved object that is missing, and a withdrawn object that is present;
- a current manifest that approves a withdrawn item;
- a binding of allUsers or allAuthenticatedUsers;
- any role for the API member other than an object reader role (roles/storage.objectViewer, legacyObjectReader,
  legacyBucketReader);
- a write-capable role for any member but the staging member: every role outside those reader roles counts (objectAdmin,
  objectCreator, objectUser, admin, legacyBucketWriter, legacyBucketOwner, legacyObjectOwner, a project basic role or a
  custom role, and any role it does not know: fail closed). A bucket's default convenience bindings (legacyBucketOwner
  for projectEditor and projectOwner) therefore fail: write access is the staging identity's alone (E14d).

It prints counts, member kinds and predefined role names (roles/...) only, never a member address, a custom role's name
(which holds a project or an organisation id; such roles are counted) or the bucket's name (fence 4). A missing,
unreadable or malformed withdrawals file is refused as everywhere (PD-117). scripts/stage_assets.py prints the commands
that bring the bucket to this state.

Exit: 0 pass; 1 a finding; 2 usage or an unreadable input (a manifest that fails corpus governance among them).
"""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
import re
import sys

SCRIPTS_ROOT = Path(__file__).resolve().parent
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import stage_assets  # noqa: E402  (plan-only and process-free: the listing reader and the keep set)
from stage_assets import InputError, Refused  # noqa: E402

READER_ROLES = frozenset({"roles/storage.objectViewer", "roles/storage.legacyObjectReader", "roles/storage.legacyBucketReader"})
PUBLIC_MEMBERS = frozenset({"allUsers", "allAuthenticatedUsers"})
MEMBER = re.compile(r"(?:serviceAccount|user|group|domain|principal|principalSet):\S+")
PREDEFINED_ROLE = re.compile(r"roles/[A-Za-z0-9_.]+")  # printed by name; any other role (projects/<id>/roles/...) is counted


def read_policy(path: Path) -> list[tuple[str, str]]:
    """(role, member) for every member of every binding of an exported bucket IAM policy."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InputError(f"the IAM policy cannot be read ({type(error).__name__})") from error
    bindings = payload.get("bindings") if isinstance(payload, dict) else None
    if not isinstance(bindings, list):
        raise InputError('the IAM policy has no "bindings" list')
    pairs = []
    for binding in bindings:
        if not isinstance(binding, dict) or not isinstance(binding.get("role"), str) or not isinstance(binding.get("members"), list):
            raise InputError("an IAM binding is not a role with a list of members")
        for member in binding["members"]:
            if not isinstance(member, str):
                raise InputError("an IAM member is not a string")
            pairs.append((binding["role"], member))
    return pairs


def _kind(member: str) -> str:
    return member.split(":", 1)[0]


def _kinds(members) -> str:
    counts: dict[str, int] = {}
    for member in members:
        counts[_kind(member)] = counts.get(_kind(member), 0) + 1
    return ", ".join(f"{kind} {count}" for kind, count in sorted(counts.items())) or "none"


def policy_findings(pairs: list[tuple[str, str]], api_member: str, staging_member: str) -> tuple[list[str], list[str]]:
    """(findings, report lines) for the bucket's policy; members are reported by kind only."""
    findings = []
    public = [member for _, member in pairs if member in PUBLIC_MEMBERS]
    if public:
        findings.append(f"the policy grants {len(public)} binding(s) to allUsers or allAuthenticatedUsers")
    api_roles = sorted({role for role, member in pairs if member == api_member and role not in READER_ROLES})
    if api_roles:
        named = [role for role in api_roles if PREDEFINED_ROLE.fullmatch(role)]
        custom = [f"custom role(s): {len(api_roles) - len(named)}"] if len(named) < len(api_roles) else []
        findings.append(f"the API member holds {len(api_roles)} role(s) other than an object reader role: "
                        f"{', '.join([*named, *custom])}")
    writers = sorted({member for role, member in pairs
                      if role not in READER_ROLES and member not in (api_member, staging_member) and member not in PUBLIC_MEMBERS})
    if writers:
        findings.append(f"{len(writers)} member(s) other than the staging member hold a write-capable role (by kind: {_kinds(writers)})")
    members = {member for _, member in pairs}
    report = [f"policy: {len(pairs)} role grant(s) to {len(members)} member(s) (by kind: {_kinds(members)}); "
              f"API member bound: {'yes' if api_member in members else 'no'}; staging member bound: "
              f"{'yes' if staging_member in members else 'no'}"]
    return findings, report


def store_findings(names: set[str], manifest_path: Path, previous_path: Path | None, withdrawals: Path,
                   releases: tuple[Path, str, str] | None = None) -> tuple[list[str], list[str]]:
    """(findings, report lines) for the listed objects. `releases` is (records directory, project, region), read with a
    previous manifest only. Both manifests are read through corpus governance before either is bound to a release
    (stage_assets.bound_manifests; R79-01, SC-11D-32), after the withdrawal check, which reads any shape. Each manifest is
    read once (stage_assets.read_once, L79-8): the withdrawal finding, the withdrawn hashes and the governed reads all
    read its snapshot."""
    with contextlib.ExitStack() as snapshots:
        manifest_path = stage_assets.read_once(snapshots, manifest_path)  # L79-8: every later read is of the snapshot
        manifest = stage_assets.load_manifest(manifest_path)
        previous_path = stage_assets.read_once(snapshots, previous_path) if previous_path else None
        previous = stage_assets.load_manifest(previous_path) if previous_path else None
        entries = stage_assets.load_entries(withdrawals)
        findings = []
        listed = stage_assets.rollback_by_digest.withdrawn_approvals(manifest, entries)
        if listed:
            findings.append(f"the current manifest approves {len(listed)} withdrawn item(s)")
        current, governed_previous, release_lines = stage_assets.bound_manifests(manifest_path, previous_path, releases)
        withdrawn = stage_assets.withdrawn_hashes(entries, manifest, *([previous] if previous else []))
        keep = stage_assets.keep_set(current, governed_previous, withdrawn)
        misnamed = [name for name in names if not stage_assets.OBJECT_NAME.fullmatch(name)]
        hashes = {stage_assets.OBJECT_NAME.fullmatch(name)["sha256"] for name in names if name not in misnamed}
        expected = {item.sha256 for item in current.videos} - withdrawn
        if misnamed:
            findings.append(f"{len(misnamed)} object(s) not named media/sha256/<64 hex>")
        if hashes & withdrawn:
            findings.append(f"{len(hashes & withdrawn)} withdrawn object(s) present")
        if hashes - keep - withdrawn:
            findings.append(f"{len(hashes - keep - withdrawn)} object(s) outside the keep set (PD-123)")
        if expected - hashes:
            findings.append(f"{len(expected - hashes)} current approved object(s) missing")
        report = [f"objects: {len(names)} listed; keep set {len(keep)} (current {len(expected)}, previous release "
                  f"{'given' if previous else 'not given'}); withdrawn listed {len(entries)}", *release_lines]
        return findings, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--listing", type=Path, required=True, help="an owner export of the bucket's objects")
    parser.add_argument("--iam-policy", type=Path, required=True, help="an owner export of the bucket's IAM policy")
    parser.add_argument("--api-member", required=True, help="the API's member, as the policy writes it")
    parser.add_argument("--staging-member", required=True, help="the staging identity's member, as the policy writes it")
    parser.add_argument("--manifest", type=Path, default=stage_assets.DEFAULT_MANIFEST, help="the current corpus manifest")
    parser.add_argument("--previous-manifest", type=Path, help="the previous release's corpus manifest")
    parser.add_argument("--withdrawals", type=Path, default=stage_assets.withdrawals_path(), help="the withdrawals list")
    parser.add_argument("--records", type=Path, default=stage_assets.rollback_by_digest.DEFAULT_RECORDS,
                        help="the committed deployment records (read with --previous-manifest)")
    parser.add_argument("--project", default=stage_assets.rollback_by_digest.DEFAULT_PROJECT, help="the records' project")
    parser.add_argument("--region", default=stage_assets.rollback_by_digest.DEFAULT_REGION, help="the records' region")
    args = parser.parse_args(argv)
    try:
        for value in (args.api_member, args.staging_member):
            if not MEMBER.fullmatch(value):
                raise InputError("--api-member and --staging-member must be IAM members (kind:identifier)")
        if args.api_member == args.staging_member:
            raise InputError("the API member and the staging member must differ (the API reads, staging writes)")
        buckets, names = stage_assets.read_listing(args.listing)
        if len(buckets) > 1:
            raise InputError(f"the listing spans {len(buckets)} buckets; export one")
        pairs = read_policy(args.iam_policy)
        store, store_report = store_findings(names, args.manifest, args.previous_manifest, args.withdrawals,
                                             (args.records, args.project, args.region))
        policy, policy_report = policy_findings(pairs, args.api_member, args.staging_member)
    except InputError as error:
        print(f"check_asset_store: {error}", file=sys.stderr)
        return 2
    except Refused as refusal:
        print(f"check_asset_store: refused: {refusal}", file=sys.stderr)
        return 1
    print("Media bucket check (owner exports; no cloud call).")
    print("\n".join(store_report + policy_report))
    findings = store + policy
    if findings:
        print("\n".join(f"- {finding}" for finding in findings), file=sys.stderr)
        return 1
    print("media bucket matches PD-123 and its access policy")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
