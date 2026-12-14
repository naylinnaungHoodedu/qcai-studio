"""Plan the media bucket's cloud writes from a checked staging tree (Phase 11 slice 11-D; design E14, E14e; PD-116,
PD-117, PD-123; SC-11D-8). Plan only: it prints `gcloud storage` commands, each marked "# cloud write, D-05 approval",
and runs none.

Run: python scripts/stage_assets.py --bucket NAME --staging DIR [--listing FILE] [--previous-manifest PATH]
         [--records DIR] [--project ID] [--region REGION]
         checks DIR with stage_media.check first (every approved video of the current manifest by full sha256, and
         nothing else), then prints a `gcloud storage cp` for each approved object that is neither in the listing nor
         withdrawn. With a listing it prints a `gcloud storage rm` for each present withdrawn object, and with
         --previous-manifest an rm for each object outside PD-123's keep set: approved by the current or the previous
         release's manifest, less the withdrawn. The two releases are qcai-api's in the deployment records, chosen by
         rollback_by_digest.release_pair, the planner's one selection, in which a split (canary) record is never a
         release (DI-198); each manifest must name the corpus_version its release's /ready recorded, the current manifest
         the serving release's and the previous manifest the previous release's (SC-11D-29, release_manifests).
         Both manifests are read through corpus governance before either is bound to a release (bound_manifests; R79-01,
         SC-11D-32): the corpus_version compared is the one governance computed from the items, so a copy whose generated
         field its items no longer compute (an approval edit after the generator ran) is refused (exit 2), never matched
         by that field, and the keep set holds the approved items governance read, never a manifest's own fields.
         Retention removals therefore follow a recorded release and never reach the serving release's objects.
     python scripts/stage_assets.py --bucket NAME --withdraw ITEM_ID --basis REF [--on YYYY-MM-DD]
         prints the rm for that item's object and the PD-116 entry to append to corpus/public/withdrawals.json, built and
         checked with app.core.withdrawals; an item the manifest does not name is refused

The current manifest must approve no withdrawn item (refused, as scripts/rollback_by_digest.py refuses a target that
does). --bucket has no default: no bucket name is written in the repository. The listing is an owner export: the JSON
of `gcloud storage ls --json gs://<bucket>/**`, or one gs:// URL per line. scripts/stage_media.py stays the local stager
(SC-11D-8): this script reuses its approved set and its check, and adds only the printed cloud commands. It imports
stage_media, rollback_by_digest and the app package only, none of which imports a process module (the cloud-write gate,
apps/api/tests/test_cloud_write_gate.py, plan-only class). scripts/check_asset_store.py checks the bucket afterwards.

Exit: 0 a plan printed; 1 refused (a withdrawn item approved, a staging tree that fails its check, an unknown item, a
withdrawals file that is missing or not the PD-116 shape, releases that cannot be read or manifests that are not
theirs); 2 usage, an unreadable export or a manifest that fails corpus governance (named: the current or the previous).
"""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for path in (SCRIPTS_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import rollback_by_digest  # noqa: E402  (process-free: the rollback planner)
import stage_media  # noqa: E402  (process-free: the local stager)
from app.core.corpus_governance import CorpusGovernanceError  # noqa: E402
from app.core.withdrawals import (  # noqa: E402  (standard library only)
    SCHEMA_VERSION,
    WithdrawalsError,
    is_listed,
    load_withdrawals_file,
    parse_withdrawals,
    withdrawals_path,
)

DEFAULT_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
RELEASE_SERVICE = "qcai-api"  # PD-123: the releases are the API's, whose image serves the media
WRITE_MARK = rollback_by_digest.WRITE_MARK
OBJECT_NAME = re.compile(r"media/sha256/(?P<sha256>[0-9a-f]{64})")
SHA256 = re.compile(r"[0-9a-f]{64}")
BUCKET = re.compile(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]")
URL = re.compile(r"gs://(?P<bucket>[^/\s]+)/(?P<name>\S.*)")


class Refused(Exception):
    """The plan is refused (exit 1)."""


class InputError(Exception):
    """A usage error or an export that cannot be read (exit 2)."""


def read_listing(path: Path) -> tuple[set[str], set[str]]:
    """(buckets, object names) of an owner export: the JSON of a recursive `ls --json` (a list of objects, each with a
    "url"; prefixes are skipped), or one gs:// URL per line (a line ending in "/" is a prefix)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise InputError(f"the listing cannot be read ({type(error).__name__})") from error
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise InputError("the listing is not valid JSON") from error
        urls = []
        for entry in payload:
            if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
                raise InputError('each entry of a JSON listing must be an object with a "url"')
            if entry.get("type") != "prefix":
                urls.append(entry["url"])
    else:
        urls = [line.strip() for line in stripped.splitlines() if line.strip()]
    buckets, names = set(), set()
    for url in urls:
        if url.endswith("/"):
            continue
        match = URL.fullmatch(url)
        if match is None:
            raise InputError("a listing line is not a gs:// object URL")
        buckets.add(match["bucket"])
        names.add(match["name"])
    return buckets, names


def read_once(snapshots: contextlib.ExitStack, path: Path) -> Path:
    """L79-8 (SC-11D-32): the manifest at `path` read once, its bytes copied to a private snapshot of the same file name
    (rollback_by_digest.manifest_snapshot, the planner's own, R79-03) that lives until `snapshots` closes. The caller then
    reads only the snapshot, so the withdrawal check, the governed approvals and corpus_version, the withdrawn hashes and
    stage_media.check all see the same bytes, whatever happens to the path meanwhile. Raises InputError, naming the file
    name and the error's type only, when the path cannot be read (L79-9) or the snapshot cannot be created or written
    (R79-04: the OS text names the absolute temporary path, so it is never printed)."""
    try:
        source = path.read_bytes()
    except OSError as error:
        raise InputError(f"{path.name} cannot be read ({type(error).__name__})") from error
    try:
        return snapshots.enter_context(rollback_by_digest.manifest_snapshot(source, path.name))
    except rollback_by_digest.SnapshotUnavailable as error:
        raise InputError(f"{path.name} cannot be copied to a private snapshot ({error})") from None


def load_manifest(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InputError(f"{path.name} cannot be read ({type(error).__name__})") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise InputError(f"{path.name} is not a corpus manifest")
    return payload


@contextlib.contextmanager
def governed(manifest_path: Path, label: str | None = None):
    """stage_media and governed_manifest read the manifest through corpus governance (CorpusRegistry): a manifest that
    fails it is an unreadable input (exit 2), never a finding or a refusal of the plan; a label names which manifest."""
    name = manifest_path.name if label is None else f"the {label} manifest ({manifest_path.name})"
    try:
        yield
    except (CorpusGovernanceError, SystemExit) as error:
        raise InputError(f"{name} fails corpus governance: {error}") from error


@dataclass(frozen=True)
class GovernedManifest:
    """A manifest as corpus governance read it (R79-01, SC-11D-32): the corpus_version its items compute and the items
    it approves (CorpusRegistry.approved_items), never the manifest's own fields. release_manifests binds only these."""

    corpus_version: str
    approved: tuple

    @property
    def videos(self) -> list:
        """stage_media.approved_videos: the approved items of kind video that name a file."""
        return [item for item in self.approved if item.kind == "video" and item.asset_filenames]


def governed_manifest(path: Path, label: str) -> GovernedManifest:
    """The manifest at `path` read through corpus governance (rollback_by_digest.governed_registry, as a governed
    production start-up reads it), schema 2.0 only. A copy whose generated corpus_version its items no longer compute
    fails here, named by `label`, before release_manifests can match it to a release (R79-01). Raises InputError."""
    with governed(path, label):
        registry = rollback_by_digest.governed_registry(path)
        if registry.schema_version != "2.0":
            raise CorpusGovernanceError("PD-123 needs a schema 2.0 manifest")
    return GovernedManifest(registry.corpus_version, tuple(registry.approved_items))


def load_entries(path: Path) -> list[dict[str, str]]:
    try:
        return load_withdrawals_file(path)
    except WithdrawalsError as error:
        raise Refused(str(error)) from error


def withdrawn_hashes(entries: list[dict[str, str]], *manifests: dict) -> set[str]:
    """Every listed sha256, and the sha256 of every manifest item listed by its id (a re-ingest stays withdrawn)."""
    hashes = {entry["sha256"] for entry in entries}
    for manifest in manifests:
        hashes |= {item["sha256"] for item in manifest["items"] if isinstance(item, dict)
                   and isinstance(item.get("sha256"), str) and is_listed(item.get("id"), None, entries)}
    return hashes


def keep_set(current: GovernedManifest, previous: GovernedManifest | None, withdrawn: set[str]) -> set[str]:
    """PD-123: the objects approved by the current manifest (its approved videos) or by the previous release's (any kind),
    less the withdrawn. Both are corpus governance's approved items (R79-01, SC-11D-32): an item a manifest marks
    approved that governance does not build (a Q-10 unbound item) is outside the corpus_version that names the release,
    so the release never served it and it keeps nothing."""
    keep = {item.sha256 for item in current.videos}
    if previous is not None:
        keep |= {item.sha256 for item in previous.approved if SHA256.fullmatch(item.sha256)}
    return {sha for sha in keep if sha not in withdrawn}


def refuse_withdrawn_approvals(manifest: dict, entries: list[dict[str, str]]) -> None:
    listed = rollback_by_digest.withdrawn_approvals(manifest, entries)
    if listed:
        raise Refused(f"the current manifest approves {len(listed)} withdrawn item(s): {', '.join(listed)}")


def release_manifests(records_dir: Path, project: str, region: str, manifest: GovernedManifest,
                      previous: GovernedManifest) -> list[str]:
    """PD-123's two releases (DI-198, SC-11D-29): qcai-api's current and previous releases in project/region, chosen from
    the deployment records by rollback_by_digest.release_pair, the planner's one selection (a split, canary, record is
    never a release), and each manifest matched to its release by the corpus_version that release's /ready recorded. The
    current manifest must be the serving release's and the previous manifest the previous release's, so the keep set holds
    both and no removal reaches an object the serving release or its rollback target approves (after a rolled-back canary
    the candidate's manifest is not the serving one). Each manifest is a GovernedManifest, read through corpus governance
    first (bound_manifests), and its corpus_version is the one governance computed from its items (R79-01, SC-11D-32).
    Returns the report lines; raises Refused, or InputError when the records cannot be read."""
    try:
        history = rollback_by_digest.scoped_records(rollback_by_digest.load_records(records_dir), RELEASE_SERVICE, project, region)
        (current_name, current), (previous_name, previous_release) = rollback_by_digest.release_pair(history, RELEASE_SERVICE)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InputError(f"the deployment records cannot be read ({type(error).__name__})") from error
    except rollback_by_digest.RollbackRefused as refusal:
        raise Refused(f"PD-123 needs qcai-api's current and previous releases: {refusal}") from refusal
    lines = []
    for label, name, record, given in (("current", current_name, current, manifest),
                                       ("previous", previous_name, previous_release, previous)):
        if rollback_by_digest.serving_route(record, RELEASE_SERVICE) is None:
            raise Refused(f"{name}, the {label} release, has no single route serving 100% of {RELEASE_SERVICE} (DI-198)")
        recorded = rollback_by_digest.recorded_corpus_version(record, RELEASE_SERVICE)
        if recorded is None:
            raise Refused(f"{name}, the {label} release, names no corpus_version for {RELEASE_SERVICE} (a record before slice "
                          f"11-A), so the {label} manifest cannot be matched to it")
        if given.corpus_version != recorded:
            raise Refused(f"the {label} manifest's corpus_version {given.corpus_version!r} is not {recorded!r}, that "
                          f"of {name}, the {label} release (SC-11D-29)")
        lines.append(f"{label} release: {name} (corpus_version {recorded})")
    return lines


def bound_manifests(manifest_path: Path, previous_path: Path | None, releases: tuple[Path, str, str] | None
                    ) -> tuple[GovernedManifest, GovernedManifest | None, list[str]]:
    """R79-01 (SC-11D-32): the current and the previous manifest, each read through corpus governance (governed_manifest)
    before either is bound to a release; with a previous manifest, release_manifests then binds both to qcai-api's
    releases. Returns (current, previous or None, the report lines). Raises InputError or Refused."""
    current = governed_manifest(manifest_path, "current")
    previous = governed_manifest(previous_path, "previous") if previous_path is not None else None
    if previous is None:
        return current, None, []
    if releases is None:
        raise InputError("--previous-manifest needs the deployment records (--records)")
    return current, previous, release_manifests(*releases, current, previous)


def _object_url(bucket: str, sha256: str) -> str:
    return f"gs://{bucket}/media/sha256/{sha256}"


def stage_plan(bucket: str, staging: Path, manifest_path: Path, withdrawals: Path, listing: Path | None,
               previous: Path | None, releases: tuple[Path, str, str] | None = None) -> list[str]:
    """The plan's lines. `releases` is (records directory, project, region), read with --previous-manifest only. Each
    manifest is read once (read_once, L79-8): the withdrawal check, the governed reads and stage_media.check read its
    snapshot."""
    with contextlib.ExitStack() as snapshots:
        manifest_path = read_once(snapshots, manifest_path)  # L79-8: every later read is of the snapshot
        manifest = load_manifest(manifest_path)
        entries = load_entries(withdrawals)
        refuse_withdrawn_approvals(manifest, entries)
        previous = read_once(snapshots, previous) if previous else None
        previous_manifest = load_manifest(previous) if previous else None
        governed_current, governed_previous, release_lines = bound_manifests(manifest_path, previous, releases)
        present: set[str] | None = None
        if listing is not None:
            buckets, present = read_listing(listing)
            if buckets - {bucket}:
                raise InputError("the listing names another bucket than --bucket")
        with contextlib.redirect_stdout(sys.stderr), governed(manifest_path):  # check prints a line per object: stdout is the plan
            problems = stage_media.check(staging, manifest_path)
        if problems:
            raise Refused(f"the staging tree fails stage_media.check ({len(problems)} problem(s)): " + "; ".join(problems))
        current = governed_current.videos
        withdrawn = withdrawn_hashes(entries, manifest, *([previous_manifest] if previous_manifest else []))
        lines = [f"Media bucket plan (plan only; nothing was run): {len(current)} approved video(s), {len(entries)} withdrawn listed.",
                 *release_lines]
        uploads = [item for item in current if not is_listed(item.item_id, item.sha256, entries)
                   and (present is None or f"media/sha256/{item.sha256}" not in present)]
        for item in uploads:
            source = shlex.quote(str(stage_media.object_path(staging.resolve(), item.sha256)))
            lines.append(f"gcloud storage cp {source} {_object_url(bucket, item.sha256)}  {WRITE_MARK}")
        if not uploads:
            lines.append("No upload: every approved object is already in the listing.")
        if present is not None:
            misnamed = sorted(name for name in present if not OBJECT_NAME.fullmatch(name))
            if misnamed:
                raise Refused(f"the listing holds {len(misnamed)} object(s) not named media/sha256/<64 hex>; "
                              "check_asset_store.py fails them: review them by hand")
            hashes = {OBJECT_NAME.fullmatch(name)["sha256"] for name in present}
            keep = keep_set(governed_current, governed_previous, withdrawn)
            removals = sorted(hashes & withdrawn)
            if previous_manifest is not None:
                removals = sorted((hashes - keep) | set(removals))
            else:
                lines.append("No retention removal: --previous-manifest not given (PD-123 keeps the previous release's objects).")
            lines += [f"gcloud storage rm {_object_url(bucket, sha)}  {WRITE_MARK}" for sha in removals]
        lines.append("Run each marked line by hand after its D-05 approval, then check the bucket with scripts/check_asset_store.py.")
        return lines


def withdraw_plan(bucket: str, manifest_path: Path, withdrawals: Path, item_id: str, basis: str, on: str) -> list[str]:
    manifest = load_manifest(manifest_path)
    entries = load_entries(withdrawals)
    item = next((item for item in manifest["items"] if isinstance(item, dict) and item.get("id") == item_id), None)
    if item is None:
        raise Refused(f"the manifest names no item {item_id!r}")
    entry = {"item_id": item_id, "sha256": item.get("sha256"), "basis": basis, "withdrawn_on": on}
    try:
        parse_withdrawals({"schema_version": SCHEMA_VERSION, "withdrawals": [*entries, entry]})
    except WithdrawalsError as error:
        raise Refused(f"the new entry is refused: {error}") from error
    lines = [f"Withdrawal plan for {item_id} (plan only; nothing was run).",
             f"gcloud storage rm {_object_url(bucket, entry['sha256'])}  {WRITE_MARK}",
             'Append this entry to the "withdrawals" list of corpus/public/withdrawals.json:',
             json.dumps(entry)]
    if rollback_by_digest.withdrawn_approvals(manifest, [entry]):
        lines.append("The current manifest approves this item: unapprove it in the same change (a manifest that approves "
                     "a withdrawn item is refused).")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bucket", required=True, help="the private media bucket's name (no default)")
    parser.add_argument("--staging", type=Path, help="a stage_media.py --out tree")
    parser.add_argument("--listing", type=Path, help="an owner export of the bucket's objects")
    parser.add_argument("--previous-manifest", type=Path, help="the previous release's corpus manifest")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="the current corpus manifest")
    parser.add_argument("--records", type=Path, default=rollback_by_digest.DEFAULT_RECORDS,
                        help="the committed deployment records (read with --previous-manifest)")
    parser.add_argument("--project", default=rollback_by_digest.DEFAULT_PROJECT, help="the records' project (the planner's default)")
    parser.add_argument("--region", default=rollback_by_digest.DEFAULT_REGION, help="the records' region (the planner's default)")
    parser.add_argument("--withdrawals", type=Path, default=withdrawals_path(), help="the withdrawals list")
    parser.add_argument("--withdraw", metavar="ITEM_ID", help="plan the withdrawal of one manifest item")
    parser.add_argument("--basis", help="the decision id or license-register:<item id> for --withdraw")
    parser.add_argument("--on", default=datetime.now(timezone.utc).date().isoformat(), help="the withdrawal date")
    args = parser.parse_args(argv)
    try:
        if not BUCKET.fullmatch(args.bucket):
            raise InputError("--bucket must be a bucket name (no gs:// and no path)")
        if args.withdraw is not None:
            if args.basis is None or args.staging or args.listing or args.previous_manifest:
                raise InputError("--withdraw needs --basis and takes no --staging, --listing or --previous-manifest")
            lines = withdraw_plan(args.bucket, args.manifest, args.withdrawals, args.withdraw, args.basis, args.on)
        else:
            if args.staging is None:
                raise InputError("give --staging DIR (or --withdraw ITEM_ID --basis REF)")
            if args.previous_manifest is not None and args.listing is None:
                raise InputError("--previous-manifest needs --listing (the removals are of listed objects)")
            lines = stage_plan(args.bucket, args.staging, args.manifest, args.withdrawals, args.listing, args.previous_manifest,
                               (args.records, args.project, args.region))
    except InputError as error:
        print(f"stage_assets: {error}", file=sys.stderr)
        return 2
    except Refused as refusal:
        print(f"Staging refused: {refusal}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
