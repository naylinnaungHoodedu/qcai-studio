"""Plan a rollback by image digest (plan G L1772 "rollback by digest"; 13.6 "Rollback by image digest and manifest hash";
Phase 11 design E2, E14e, E20).

Plan only: it reads committed deployment records, a manifest and the withdrawals list, prints the rollback commands and
runs nothing. It imports no process API (the plan-only class of apps/api/tests/test_cloud_write_gate.py), and every
printed command that changes Cloud Run is marked "cloud write, D-05 approval": it needs the Platform Owner and a D-05
release approval, and an operator runs it (infra/cloudrun/deployment.md "Rollback").

History is scoped to --project, --region and --service. A snapshot omitting the selected service supplies no history for
it. The current release is the newest matching record of kind "deployment", which must have a known serving digest. The
target is the previous release: the newest deployment record before it whose serving image digest for that service differs.
A release shows one route serving 100% of the service (full_route), so a split (canary) record is never one (DI-198): as
the newest deployment record it leaves the current release ambiguous (refused), and before it it is skipped and named, so
after a completed or rolled-back canary the target is the newest single-100% release with another digest. Only a true
split is skipped (is_split: some route serving and none at 100%); an entry whose traffic was not read, or with nothing
serving, is no canary: it stays a candidate target and is refused for its missing digest. A refused attempt whose
snapshot shows exactly the digests of a skipped split is explained by that split. release_pair is this one selection;
PD-123's retention reads it too (scripts/stage_assets.py, scripts/check_asset_store.py).
A record of kind "refused_attempt" (slice 11-E: it records a refused deploy, written with the commit the services were
serving) is never the current release nor a target, whatever its traffic snapshot holds, and the plan names each one it
skipped; a record without kind is a deployment. The plan names the target's digest, revision, commit, corpus_version and configuration package sha256
(from its /ready versions; a record before slice 11-A has none, and the plan says "not recorded") and its provenance
verification and binding (a record before slice 11-E has none: "not recorded"). The commit is the service's own, from its
entry's /health, /ready and provenance (service_commit), never the record's release commit alone: a release of one
service records the other service at its earlier commit. Every printed command uses it. Every record version from 1 (no
record_version) on is read, and a later version as version 3 (it keeps version 3's fields); a record_version that is not
a whole number from 1 up is refused (record_version), and so is a kind not in RECORD_KINDS (record_kind).
The redeploy step carries `--allow-unbound-provenance --owner-exception <owner approval reference>` unless the target
record states that the digest passed the provenance gate as bound (version 3 or later: fields_verified, binding bound, no
owner exception), as an image from the repository-connected triggers does (P2-12-D-37); that target needs no exception.

It refuses (exit 1, nothing printed as a plan) when:
  - the current release is ambiguous: no deployment record, the newest one without a single serving digest for the
    service, or a refused_attempt record whose traffic snapshot shows a digest that no deployment record explains;
  - the target record has no serving image digest for the service (a digest is the only thing a rollback deploys);
  - the target's image is not in --project's registry (every printed command uses --project and --region);
  - the target's entry for the service names no one full commit (service_commit);
  - for qcai-api, after any record of the selected history shows paid-request protection (/health tutor_submission_keys,
    Slice A, D-30): when the records from the target on (deployment records, and refused attempts that read the traffic)
    do not all show one verified mode, a refused attempt's snapshot is not one revision serving 100%, or one image is
    seen under two revisions in those records (paid_dispatch_problems). A digest
    identifies an image, not its settings: TUTOR_PROVIDER_ATTEMPTS_ENABLED, TUTOR_PROVIDER_ATTEMPTS_CUTOVER and
    TUTOR_PROVIDER_ANALYTICS_KEY_ID live on the revision, and no record holds them. A digest redeploy keeps the service's
    current settings and a revision-name rollback restores the target revision's own, so a plan across such a change could
    route traffic to a revision without the paid-dispatch interlock (a stock revision from before Slice A). That rollback
    is made by a revision name whose /health is checked live, with the stored cutover marker kept (deployment.md);
  - for qcai-api, the --manifest given (the target commit's corpus/public/manifest.json, for example from
    `git show <commit>:corpus/public/manifest.json`) fails corpus governance, read before it is matched to the target
    (read_target_manifest; R79-01, SC-11D-32; the file is read once, R79-03): a copy whose items no longer compute its corpus_version, as after an
    approval edit that left the generated field, is refused, never matched to a release by that field;
  - for qcai-api, that manifest's corpus_version, as corpus governance computes it from its items, is not the one the
    target record names;
  - for qcai-api, that manifest approves (as corpus governance reads it, CorpusRegistry.approved_items: a schema 1.0
    item, which names no plane or binding, is on the public plane and bound; R79-02) an item listed in
    corpus/public/withdrawals.json by its id or its sha256 (design E14e: a withdrawn item is never served again,
    whatever a manifest names). The list is read with app.core.withdrawals, the one parser every reader uses (slice
    11-D, PD-116): a missing, unreadable or malformed file refuses a qcai-api plan, never reads as empty, and the older
    bare-list and one-key forms are refused. A qcai-frontend plan never reads the list (its plan needs no manifest).
Rollback order: the API first, then the frontend (deployment.md, Phase 4).
For qcai-api, a target whose record names no asset_source (every record before V-1, and a V-1 image always reports it)
is a pre-V-1 image, which refuses ASSET_SOURCE=mount at start-up in every environment. Step 1 (`gcloud run deploy --image`)
keeps the service's environment, so the plan puts a step 0 first: set ASSET_SOURCE=checkout on the service and confirm
/ready, before the digest deploy (V1-R3-01). A revision-name rollback to a pre-V-1 revision keeps that revision's own
environment and needs no step 0.
Every qcai-api plan also has a step before step 1 for the startup probe (LIVE-02). A digest deploy keeps the service's
probe, no record holds it, and an image from before GET /startup never starts under a probe of that route. So the plan
says to read the probe and, only when it is GET /startup, to set the TCP probe again. A revision-name rollback keeps the
target revision's own probe and needs none.
At load it imports the standard library and app.core.withdrawals only; a qcai-api plan also imports corpus governance (the
app package) when it reads --manifest (governed_registry), so that plan runs where the API's packages are installed.

Run: python scripts/rollback_by_digest.py --service qcai-api --manifest <target manifest.json> [--records deploy/records]
"""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
import re
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.withdrawals import WithdrawalsError, load_withdrawals_file  # noqa: E402  (standard library only)

DEFAULT_RECORDS = REPO_ROOT / "deploy" / "records"
DEFAULT_WITHDRAWALS = REPO_ROOT / "corpus" / "public" / "withdrawals.json"
DEFAULT_PROJECT = "naylinnaung"
DEFAULT_REGION = "us-central1"
SERVICES = ("qcai-api", "qcai-frontend")
WRITE_MARK = "# cloud write, D-05 approval"
# Cloud Run's default startup probe of the API, written out (deployment.md, "The startup probe (LIVE-02)").
TCP_PROBE = "tcpSocket.port=8000,initialDelaySeconds=0,periodSeconds=240,timeoutSeconds=240,failureThreshold=1"
SERVING_DIGEST = re.compile(r"(?P<image>[a-z0-9.-]+(?:/[a-z0-9._-]+)+)@(?P<digest>sha256:[0-9a-f]{64})")
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
# Record versions (scripts/deployment_record.py RECORD_VERSION): 1 has no record_version key, 2 adds slice 11-A's /ready
# versions and backup id, 3 adds slice 11-E's provenance, binding, SBOM digest, kind and attempts. A later version keeps
# these fields, so it reads without an edit here.
PROVENANCE_RECORD_VERSION = 3
RECORD_KINDS = ("deployment", "refused_attempt")
# The paid-request protection modes the API's /health names in tutor_submission_keys (apps/api/app/main.py healthcheck):
# "uuidv7" while TUTOR_PROVIDER_ATTEMPTS_ENABLED is on, "replay-only" while it is off with a cutover set or observed. A
# stock revision from before Slice A, and an attempt-aware one before any cutover, name none.
SUBMISSION_MODES = ("uuidv7", "replay-only")
PAID_DISPATCH_RUNBOOK = 'infra/cloudrun/deployment.md, "Paid tutor submissions at package v11 (D-30)"'


class RollbackRefused(Exception):
    """The target cannot be rolled back to; the message says why."""


class SnapshotUnavailable(Exception):
    """manifest_snapshot could not create or write its private copy (R79-04). The message is the error's type only: the
    OS text names the absolute temporary path, so each caller words its own refusal from the input's file name and this
    type, and the OS error is not chained."""


def load_records(directory: Path) -> list[tuple[str, dict]]:
    """The committed deployment records, oldest first: file names are the recorded UTC time, `<second>Z.json` or, since
    SC-11E-53, `<second>Z_<microseconds>_<sequence>.json`, and sort in recorded order."""
    records = [(path.name, json.loads(path.read_text(encoding="utf-8")))
               for path in sorted(directory.glob("*.json"), key=lambda path: path.name)]
    if not records:
        raise RollbackRefused(f"no deployment record in {directory}")
    return records


def _entry(record: dict, service: str) -> dict | None:
    matches = [entry for entry in record.get("services", []) if entry.get("service") == service]
    if len(matches) > 1:
        raise RollbackRefused(f"ambiguous snapshot: multiple entries for {service}")
    return matches[0] if matches else None


def full_route(entry: dict) -> dict | None:
    """The one route serving 100% of a service entry's traffic, or None: a split (canary) snapshot, a snapshot with no
    route serving, or traffic that was not read. Only a record with this route for a service is a release of it (DI-198)."""
    serving = [route for route in entry.get("traffic", []) if int(route.get("percent") or 0) > 0]
    return serving[0] if len(serving) == 1 and int(serving[0].get("percent") or 0) == 100 else None


def serving_route(record: dict, service: str) -> dict | None:
    """The one route serving 100% of the service's traffic, if the record has exactly that (full_route)."""
    return full_route(_entry(record, service) or {})


def every_service_released(record: dict) -> bool:
    """True when the record lists a service and every service it lists has one route serving 100% (full_route):
    scripts/synthetic_probe.py's latest_record without a service (DI-198). A split (canary) record's top-level commit is
    the incumbent's while the candidate also serves, so it never names what every host serves."""
    entries = record.get("services")
    return (isinstance(entries, list) and bool(entries)
            and all(isinstance(entry, dict) and full_route(entry) is not None for entry in entries))


def is_split(record: dict, service: str) -> bool:
    """A true split (canary) snapshot of the service: some route serving above 0% and no single route serving 100%
    (DI-198). Traffic that was not read, or a snapshot with nothing serving, is no split."""
    entry = _entry(record, service) or {}
    return full_route(entry) is None and any(int(route.get("percent") or 0) > 0 for route in entry.get("traffic", []))


def serving_digest(record: dict, service: str) -> str | None:
    route = serving_route(record, service)
    digest = (route or {}).get("image_digest")
    return digest if isinstance(digest, str) and SERVING_DIGEST.fullmatch(digest) else None


def record_version(name: str, record: dict) -> int:
    """The record's version: 1 when it has no record_version (every record before slice 11-A)."""
    version = record.get("record_version", 1)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RollbackRefused(f"{name} has record_version {version!r}, not a version number")
    return version


def record_kind(name: str, record: dict) -> str:
    """"deployment" or "refused_attempt"; a record without kind (before slice 11-E) is a deployment."""
    kind = record.get("kind", "deployment")
    if kind not in RECORD_KINDS:
        raise RollbackRefused(f"{name} has kind {kind!r}, not one of {', '.join(RECORD_KINDS)}")
    return kind


def provenance_state(name: str, record: dict, service: str) -> str:
    """The service's recorded provenance verification and binding, or why there is none."""
    if record_version(name, record) < PROVENANCE_RECORD_VERSION:
        return "not recorded (a record before slice 11-E)"
    entry = _entry(record, service) or {}
    if not entry.get("verification"):
        return "not recorded (the record names no provenance result for the serving digest)"
    state = f"{entry['verification']}, binding {entry.get('binding') or 'none'}"
    if entry.get("binding") == "unbound_owner_exception":
        state += f" (commit binding unverified; owner exception {entry.get('owner_exception')})"
    return state


def recorded_bound(name: str, record: dict, service: str) -> bool:
    """True only when the record (version 3 or later) states that this service's serving digest passed the provenance gate
    as bound: fields_verified, binding bound, no owner exception. A redeploy of that digest needs no owner exception (the
    gate still runs and refuses anything else); every other target keeps the owner-exception flags."""
    if record_version(name, record) < PROVENANCE_RECORD_VERSION:
        return False
    entry = _entry(record, service) or {}
    return (entry.get("verification") == "fields_verified" and entry.get("binding") == "bound"
            and entry.get("owner_exception") is None)


def snapshot_digests(record: dict, service: str) -> set[str]:
    """Every digest a record's traffic snapshot shows serving the service, a split included; empty when it shows none."""
    routes = (_entry(record, service) or {}).get("traffic", [])
    return {route["image_digest"] for route in routes
            if int(route.get("percent") or 0) > 0 and isinstance(route.get("image_digest"), str)}


def current_record(records: list[tuple[str, dict]], service: str) -> tuple[int, str]:
    """(index, serving digest) of the current release: the newest deployment record. A refused_attempt record after it moved
    nothing, so it is passed over; one whose traffic snapshot shows another digest means a release has no record of its own.
    Raises RollbackRefused when the current release is ambiguous."""
    for index in range(len(records) - 1, -1, -1):
        name, record = records[index]
        record_version(name, record)
        if record_kind(name, record) == "refused_attempt":
            continue
        digest = serving_digest(record, service)
        if digest is None:
            raise RollbackRefused(f"the current release is ambiguous: {name}, the newest deployment record, has no single serving digest for {service}")
        for later, attempt in records[index + 1:]:
            if snapshot_digests(attempt, service) - {digest}:
                raise RollbackRefused(f"the current release is ambiguous: {later} (a refused attempt) shows another digest of {service} serving than {name}")
        return index, digest
    raise RollbackRefused(f"the current release is ambiguous: no deployment record of {service}")


def _stage_pair(record: dict, service: str) -> frozenset[str]:
    """Only a verified version-4 stage can explain both digests when a side has returned to zero."""
    if record.get("record_version") != 4 or record.get("kind") != "deployment" or record.get("ok") is not True:
        return frozenset()
    entry = _entry(record, service) or {}
    stage = entry.get("stage")
    if not isinstance(stage, dict) or stage.get("service") != service:
        return frozenset()
    digests = set()
    for key in ("candidate", "incumbent"):
        side = stage.get(key)
        if not isinstance(side, dict) or not isinstance(side.get("revision"), str):
            return frozenset()
        found = {row["image_digest"] for row in entry.get("traffic", [])
                 if row.get("revision") == side["revision"] and isinstance(row.get("image_digest"), str)}
        if len(found) != 1 or next(iter(found)).rpartition("@")[2] != side.get("digest"):
            return frozenset()
        digests.update(found)
    return frozenset(digests) if len(digests) == 2 else frozenset()


def previous_record(records: list[tuple[str, dict]], service: str) -> tuple[str, dict]:
    """The newest deployment record before the current release (current_record) whose serving digest for `service` differs
    from it, skipping each refused_attempt record (it records a refusal, not a release) and each deployment record that is
    a true split of the service (is_split: a canary is not a release, DI-198). A skipped split's candidate served beside
    the incumbent and was never released, so a refused attempt whose snapshot shows exactly a skipped split's digests is
    explained by that split. A stage also establishes both images after one returned to zero traffic. Any other digest
    an attempt shows besides the current and the target needs a record of its
    own. A record whose traffic was not read, or with nothing serving, is no split: it stays a candidate target."""
    current, current_digest = current_record(records, service)
    attempts: list[tuple[str, frozenset[str]]] = []
    splits = {_stage_pair(records[current][1], service)}
    for name, record in reversed(records[:current]):
        record_version(name, record)
        if record_kind(name, record) == "refused_attempt":
            attempts.append((name, frozenset(snapshot_digests(record, service))))
            continue
        splits.add(_stage_pair(record, service))
        if is_split(record, service):
            splits.add(frozenset(snapshot_digests(record, service)))
            continue
        digest = serving_digest(record, service)
        if digest != current_digest:
            unexplained = [attempt for attempt, seen in attempts if seen - {current_digest, digest} and seen not in splits]
            if unexplained:
                raise RollbackRefused(f"the previous release is ambiguous: {unexplained[0]} (a refused attempt) shows a digest of "
                                      f"{service} serving that no deployment record after {name} records")
            return name, record
    raise RollbackRefused(f"no record before {records[current][0]} serves another digest of {service}")


def skipped_attempts(records: list[tuple[str, dict]], target_name: str) -> list[str]:
    """The refused_attempt records after the target, which previous_record skipped: the plan names them."""
    names = [name for name, _record in records]
    return [name for name, record in records[names.index(target_name) + 1:] if record_kind(name, record) == "refused_attempt"]


def skipped_splits(records: list[tuple[str, dict]], target_name: str, service: str) -> list[str]:
    """The deployment records after the target that are true splits of `service` (is_split), which previous_record skipped
    (DI-198): the plan names them."""
    names = [name for name, _record in records]
    return [name for name, record in records[names.index(target_name) + 1:]
            if record_kind(name, record) == "deployment" and is_split(record, service)]


def scoped_records(records: list[tuple[str, dict]], service: str, project: str, region: str) -> list[tuple[str, dict]]:
    """The history of `service` in project/region: a snapshot omitting the service supplies none."""
    return [(name, record) for name, record in records
            if record.get("project") == project and record.get("region") == region and _entry(record, service) is not None]


def release_pair(records: list[tuple[str, dict]], service: str) -> tuple[tuple[str, dict], tuple[str, dict]]:
    """((name, record) of the current release, (name, record) of the previous release) of `service` over scoped records:
    current_record and previous_record, so a split (canary) record is never either (DI-198). The one selection that the
    plan and PD-123's retention (scripts/stage_assets.py, scripts/check_asset_store.py) read. Raises RollbackRefused."""
    previous = previous_record(records, service)
    return records[current_record(records, service)[0]], previous


def recorded_corpus_version(record: dict, service: str) -> str | None:
    """The corpus_version the service's /ready named when the record was taken, or None (a record before slice 11-A)."""
    ready = (_entry(record, service) or {}).get("ready")
    version = ready.get("corpus_version") if isinstance(ready, dict) else None
    return version if isinstance(version, str) and version else None


def service_commit(name: str, record: dict, service: str) -> str:
    """The commit `service` ran when the record was taken, from its own entry: the /health commit, the /ready commit and the
    provenance result's commit, each where the entry records one, must all name one full commit. The record's top-level
    commit is the release's, and deployment_record.py checks every service against it, so a release of the frontend alone
    names the frontend's commit there while the API still serves its own (Codex's recheck of PR #71): it stands in only
    for a passing record whose entry names no commit. Raises RollbackRefused when the entry cannot establish one commit."""
    entry = _entry(record, service) or {}
    named = [part["commit"] for part in (entry.get("health"), entry.get("ready"), entry.get("provenance"))
             if isinstance(part, dict) and "commit" in part]
    if not named:
        if record.get("ok") is not True:
            raise RollbackRefused(f"{name} names no commit for {service}, and its checks failed, so its top-level commit is not "
                                  f"shown to be the one {service} served")
        named = [record.get("commit")]
    commit = named[0]
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit) or any(other != commit for other in named):
        raise RollbackRefused(f"{name} names no full commit for {service} that its /health, /ready and provenance agree on "
                              f"({', '.join(repr(other) for other in named)})")
    return commit


def _api_health(record: dict) -> dict:
    health = (_entry(record, "qcai-api") or {}).get("health")
    return health if isinstance(health, dict) else {}


def _identity(value) -> str | None:
    """A revision name that can identify a revision: a nonblank string with no surrounding whitespace, else None."""
    return value if isinstance(value, str) and value and value == value.strip() else None


def submission_mode(record: dict) -> tuple[str | None, str]:
    """(mode, what the record shows) for qcai-api. The mode is "uuidv7" or "replay-only" only when the API entry's own
    responses agree: /health has status ok and names that mode, /ready is ready and reports the same full commit, and
    /ready names the revision serving 100% (a nonblank name, _identity). The record's top-level commit and checks are not
    read: they cover every service, so a release of the frontend alone fails them while the API's own evidence stands.
    Otherwise the mode is None, and the second value says what the record shows instead."""
    health = _api_health(record)
    if "tutor_submission_keys" not in health:
        return None, "no mode"
    shown = health["tutor_submission_keys"]
    if shown not in SUBMISSION_MODES:
        return None, f"unknown mode {shown!r}"
    ready = (_entry(record, "qcai-api") or {}).get("ready")
    ready = ready if isinstance(ready, dict) else {}
    commit, revision = health.get("commit"), _identity(ready.get("revision"))
    if not (health.get("status") == "ok" and ready.get("status") == "ready" and isinstance(commit, str)
            and COMMIT_PATTERN.fullmatch(commit) and ready.get("commit") == commit and revision is not None
            and revision == (serving_route(record, "qcai-api") or {}).get("revision")):
        return None, f"{shown}, not verified (its /health, /ready and serving revision do not agree)"
    return shown, shown


def paid_dispatch_problems(records: list[tuple[str, dict]], target_name: str) -> list[str]:
    """Why a qcai-api digest plan to `target_name` is not shown to keep paid dispatch protected; empty when it is.

    `records` are plan()'s scoped records. Nothing is checked until some record names a tutor_submission_keys mode (a
    refused attempt's too: its /health shows what served), so a history from before Slice A plans as before. From then on
    the evidence is every record from the target on: each deployment record, and each refused attempt whose snapshot read
    the API's traffic (Codex's recheck of PR #71, major 2). A refused attempt is never a target, but it observed what served
    when it was recorded; one whose traffic was not read observed nothing and is passed over. Then:
      - a refused attempt's snapshot shows one revision serving 100%, as a release's does (a split cannot confirm a mode);
      - every record of the evidence shows the same verified mode (submission_mode), so a target that names none (a stock
        revision, or one recorded before the cutover) is refused, however its evidence is verified;
      - no image of the evidence is seen under two revisions: a new revision of one image is a settings change that no
        record holds, as Slice A's step 2 turned paid dispatch on, on step 1's image. Each image is held to the first
        revision the evidence shows it under, not only to the record before it, so an observation of another image in
        between cannot hide the change (Codex's recheck of PR #71 at e6d20a42). A verified mode names its revision
        (_identity), so two records that name none never pass as one revision."""
    if not any("tutor_submission_keys" in _api_health(record) for _name, record in records):
        return []
    names = [name for name, _record in records]
    problems, evidence = [], []
    for name, record in records[names.index(target_name):]:
        if record_kind(name, record) == "refused_attempt":
            if not any(int(route.get("percent") or 0) > 0 for route in (_entry(record, "qcai-api") or {}).get("traffic", [])):
                continue
            if serving_digest(record, "qcai-api") is None:
                problems.append(f"{name} (a refused attempt) shows qcai-api traffic that is not one revision serving 100%, so it "
                                "cannot confirm the mode that served")
        evidence.append((name, record))
    shown = [(name, *submission_mode(record)) for name, record in evidence]
    modes = {mode for _name, mode, _what in shown}
    if None in modes or len(modes) > 1:
        problems.append("the records from the target on do not show one verified paid-request protection mode ("
                        + "; ".join(f"{name}: {what}" for name, _mode, what in shown) + ")")
    revisions_by_digest: dict[str, tuple[str, str]] = {}
    for name, record in evidence:
        digest = serving_digest(record, "qcai-api")
        revision = _identity((serving_route(record, "qcai-api") or {}).get("revision"))
        if digest is None or revision is None:
            continue
        first_name, first_revision = revisions_by_digest.setdefault(digest, (name, revision))
        if revision != first_revision:
            problems.append(f"{name} serves the image of {first_name} under a new revision ({first_revision} to {revision}), "
                            "a settings change that no record holds")
    return problems


def load_withdrawals(path: Path) -> list[dict]:
    """The entries of corpus/public/withdrawals.json, read with app.core.withdrawals (PD-116: {"schema_version": "1.x",
    "withdrawals": [...]}, each entry exactly item_id, sha256, basis and withdrawn_on). A missing, unreadable or
    malformed file is refused: a qcai-api rollback needs the withdrawals list (slice 11-D; never an empty list)."""
    try:
        return load_withdrawals_file(path)
    except WithdrawalsError as error:
        raise RollbackRefused(f"{error}; a qcai-api rollback needs the withdrawals list") from error


def governed_registry(path: Path):
    """Corpus governance's reading of the manifest at `path`: CorpusRegistry as a governed production start-up builds it
    (R79-01, SC-11D-32). Its corpus_version is the one its items compute, so a copy whose generated corpus_version its
    items no longer compute (an approval edit after the generator ran) raises CorpusGovernanceError; its approved_items
    are the items that build serves. The one governed reader of the planner and of PD-123's tools (scripts/stage_assets.py,
    scripts/check_asset_store.py). The app package is imported here, at the call, not at load: scripts/synthetic_probe.py
    imports this module, and the module stays standard library only at load."""
    from app.core.config import Settings
    from app.core.corpus_governance import CorpusRegistry

    return CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True, config_package_path=None,
                                   corpus_manifest_path=str(path)))


SNAPSHOT_PREFIX = "qcai-rollback-manifest-"


@contextlib.contextmanager
def manifest_snapshot(source: bytes, name: str):
    """A private copy of a manifest's bytes, read once by the caller (R79-03, L79-8; SC-11D-32): yields the path of that
    copy, named `name` (the source's file name, so every message names the file the operator gave), in a fresh
    tempfile.TemporaryDirectory (prefix SNAPSHOT_PREFIX) that is removed when the block ends, whatever it raises. Every
    later read (corpus governance, a raw read, stage_media.check) reads the copy, never the source path again, so they
    all see the same bytes whatever happens to that path meanwhile. The one snapshot of the planner (read_target_manifest)
    and of PD-123's tools (stage_assets.read_once).

    A failure to create the folder or to write the copy (an unwritable or full temporary folder) raises
    SnapshotUnavailable, naming the error's type only, never the OS text with the temporary path (R79-04); the folder,
    once created, is still removed. Only the setup is guarded: an OSError raised by the caller's block passes unchanged."""
    try:
        folder = tempfile.TemporaryDirectory(prefix=SNAPSHOT_PREFIX)
    except OSError as error:
        raise SnapshotUnavailable(type(error).__name__) from None
    with folder as directory:
        snapshot = Path(directory) / (name or "manifest.json")
        try:
            snapshot.write_bytes(source)
        except OSError as error:
            raise SnapshotUnavailable(type(error).__name__) from None
        yield snapshot


def read_target_manifest(path: Path) -> dict:
    """The target's manifest of a qcai-api plan, read through corpus governance (governed_registry) before plan matches it
    to the target record (R79-01, SC-11D-32): a manifest that fails governance is refused, so a copy whose generated
    corpus_version its items no longer compute is never matched by that field. Raises RollbackRefused.

    The file is read once (R79-03): its bytes are copied to a private snapshot, and governance reads only that copy, so
    the validation, the corpus_version (for schema 1.0, the hash of those bytes) and the approvals all come from the same
    bytes, whatever happens to the path meanwhile (manifest_snapshot). A path that cannot be read is refused, naming its
    file name and the error's type only. Returns the corpus_version governance computed, which plan compares
    with the record's, and as "items" governance's approved_items (CorpusRegistry.approved_items, the application's own
    rule, schema 1.0 defaults included: a 1.0 item is on the public plane and bound), each with its plane, binding and
    public_service stated, which plan checks against the withdrawals list (R79-02). The raw items are never returned:
    a 1.0 item names no plane, and the raw filter would not see it approved."""
    from app.core.corpus_governance import CorpusGovernanceError

    try:
        source = path.read_bytes()
    except OSError as error:  # the type only: the OS text names the absolute local path (L79-9)
        raise RollbackRefused(f"the target manifest ({path.name}) cannot be read ({type(error).__name__})") from error
    with contextlib.ExitStack() as snapshots:
        try:
            snapshot = snapshots.enter_context(manifest_snapshot(source, "manifest.json"))
        except SnapshotUnavailable as error:  # R79-04: the file name and the error's type only, never the temporary path
            raise RollbackRefused(f"the target manifest ({path.name}) cannot be copied to a private snapshot ({error})") from None
        try:
            registry = governed_registry(snapshot)
            corpus_version, approved = registry.corpus_version, registry.approved_items
        except CorpusGovernanceError as error:
            raise RollbackRefused(f"the target manifest ({path.name}) fails corpus governance: {error}") from error
    return {
        "schema_version": registry.schema_version,
        "corpus_version": corpus_version,
        "items": [{"id": item.item_id, "sha256": item.sha256 or None, "plane": item.plane, "bound": True,
                   "public_service": True} for item in approved],
    }


def approved_items(manifest: dict) -> list[dict]:
    """The items a manifest approves for public service. Wider than the application's rule, which also applies the
    package's Q-10 unbound lists: a wider set can only refuse more."""
    return [
        item for item in manifest.get("items", [])
        if isinstance(item, dict) and item.get("public_service") is True and item.get("plane") == "public" and item.get("bound") is not False
    ]


def withdrawn_approvals(manifest: dict, withdrawals: list[dict]) -> list[str]:
    """The ids of the approved items (approved_items) that a withdrawal names by item_id or by sha256 ("?" for an item whose
    id is no string), sorted (PD-123). Only string ids and hashes are compared: one that is a list or a dict matches
    nothing and never raises, so stage_assets and check_asset_store, which call this first, still reach corpus governance
    and refuse that manifest as an unreadable input (exit 2)."""
    ids = {entry["item_id"] for entry in withdrawals if isinstance(entry.get("item_id"), str) and entry["item_id"]}
    hashes = {entry["sha256"] for entry in withdrawals if isinstance(entry.get("sha256"), str) and entry["sha256"]}
    listed = []
    for item in approved_items(manifest):
        item_id, digest = item.get("id"), item.get("sha256")
        if (isinstance(item_id, str) and item_id in ids) or (isinstance(digest, str) and digest in hashes):
            listed.append(item_id if isinstance(item_id, str) else "?")
    return sorted(listed)


def plan(
    records: list[tuple[str, dict]], service: str, manifest: dict | None, withdrawals: list[dict], project: str, region: str
) -> list[str]:
    """The rollback plan's lines. A qcai-api manifest is read_target_manifest's: its corpus_version is the one corpus
    governance computed from its items (R79-01), and its items are governance's approved items (R79-02). Raises
    RollbackRefused."""
    records = scoped_records(records, service, project, region)
    if not records:
        raise RollbackRefused(f"no deployment records for {service} in {project}/{region}")
    (current_name, _current), (target_name, target) = release_pair(records, service)
    problems = paid_dispatch_problems(records, target_name) if service == "qcai-api" else []
    if problems:
        raise RollbackRefused(
            "paid-request protection: " + "; ".join(problems) + ". A digest redeploy keeps the service's current settings and "
            "a revision-name rollback restores the target revision's own, so neither is shown to keep paid dispatch "
            "protected. Roll back by a revision name whose /health is checked live, keeping the stored cutover marker "
            f"({PAID_DISPATCH_RUNBOOK})"
        )
    digest_ref = serving_digest(target, service)
    if digest_ref is None:
        raise RollbackRefused(f"{target_name} records no serving image digest for {service}; a rollback deploys a digest only")
    if digest_ref.split("/")[1] != project:
        raise RollbackRefused(f"{target_name}'s image of {service} is not in --project {project}'s registry")
    # The service's own commit, never the record's release commit (service_commit): every line below that names a commit,
    # the manifest, the redeploy, the tag and the new record, names this one.
    commit = service_commit(target_name, target, service)
    image, digest = SERVING_DIGEST.fullmatch(digest_ref).group("image", "digest")
    revision = serving_route(target, service).get("revision")
    ready = (_entry(target, service) or {}).get("ready") or {}
    def shown(key):
        value = ready.get(key)
        if value == {"not_measured": "not_reported_by_service"}:
            return "not_reported_by_service"
        return value

    corpus_version = shown("corpus_version")
    config_sha = shown("config_package_sha256")

    lines = [
        f"Rollback plan for {service}: target {target_name} (the latest is {current_name}).",
        f"  image digest: {image}@{digest}",
        f"  revision: {revision or 'not recorded'}",
        f"  commit: {commit}",
        *([] if target.get("commit") == commit else
          [f"  the record's release commit: {target.get('commit')} (not what {service} served; the commit above is {service}'s own)"]),
        f"  the target record's own checks: {'passed' if target.get('ok') is True else 'FAILED (read its problems first)'}",
        f"  corpus_version: {corpus_version or 'not recorded (a record before slice 11-A)'}",
        f"  config package sha256: {config_sha or 'not recorded (a record before slice 11-A)'}",
        f"  provenance: {provenance_state(target_name, target, service)}",
    ]
    skipped = skipped_attempts(records, target_name)
    if skipped:
        lines.append(f"  skipped refused_attempt record(s): {', '.join(skipped)} (each records a refusal, not a release)")
    splits = skipped_splits(records, target_name, service)
    if splits:
        lines.append(f"  skipped split record(s): {', '.join(splits)} (no single route serving 100% of {service}: a canary, "
                     "never a release; DI-198)")
    if service == "qcai-api":
        if manifest is None:
            raise RollbackRefused(f"qcai-api needs --manifest: the target commit's corpus/public/manifest.json "
                                  f"(git show {commit}:corpus/public/manifest.json)")
        if corpus_version and manifest.get("corpus_version") != corpus_version:
            raise RollbackRefused(
                f"the manifest's corpus_version {manifest.get('corpus_version')!r} is not the target's {corpus_version!r}"
            )
        withdrawn = withdrawn_approvals(manifest, withdrawals)
        if withdrawn:
            raise RollbackRefused(f"the target's manifest approves withdrawn item(s): {', '.join(withdrawn)}")
        lines.append(f"  manifest: the target commit's corpus/public/manifest.json (git show {commit}:corpus/public/manifest.json)")
        lines.append(
            f"  withdrawals: none of the {len(withdrawals)} listed is approved by the target manifest"
            + ("" if corpus_version else f" (the record names no corpus_version: confirm the manifest is the target commit's, {commit})")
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
    if service == "qcai-api":
        lines += [
            f"Before step 1, read the startup probe: gcloud run services describe {service} --project {project} --region {region} "
            '--format="yaml(spec.template.spec.containers[0].startupProbe)"',
            "   Only when it shows httpGet with path /startup, set the TCP probe again: "
            f"gcloud run services update {service} --no-traffic --startup-probe={TCP_PROBE} --project {project} --region {region} "
            f"--quiet  {WRITE_MARK}",
            "   An image from before that route never starts under that probe, step 1 keeps the service's probe, and no record "
            "holds it (LIVE-02). Step 2's second form keeps the target revision's own probe and needs none of this.",
        ]
    redeploy = (f"1. python scripts/deploy_by_digest.py --service {service} --commit {commit} --digest {digest} --execute --no-pin "
                f"--project {project} --region {region}")
    if recorded_bound(target_name, target, service):
        lines += [
            f"{redeploy}  {WRITE_MARK}",
            "   (the target record states this digest passed the provenance gate as bound, so no owner exception is needed; "
            "the gate reads its provenance again and refuses anything but bound)",
        ]
    else:
        lines += [
            f"{redeploy} --allow-unbound-provenance --owner-exception <owner approval reference>  {WRITE_MARK}",
            "   (the target record does not state a bound digest; the provenance gate refuses an image built from an uploaded "
            "archive unless the owner approves that exception, and refuses an image with no stored provenance whatever the "
            "flags; the exception is never a pass)",
        ]
    lines += [
        f"   which runs, once its provenance gate passes: gcloud run deploy {service} --image {image}@{digest} --project {project} --region {region} --no-traffic "
        f"--tag c-{commit[:12]} --quiet  {WRITE_MARK}",
        f"2. gcloud run services update-traffic {service} --to-revisions <the revision step 1 printed>=100 --project {project} "
        f"--region {region} --quiet  {WRITE_MARK}",
        f"   or, while the target revision still exists: gcloud run services update-traffic {service} --to-revisions "
        f"{revision or '<target revision>'}=100 --project {project} --region {region} --quiet  {WRITE_MARK}",
        f"3. python scripts/deployment_record.py --commit {commit} --project {project} --region {region} --backup-id <backup id> --provenance-result <the provenance result "
        "step 1 printed, saved to a file> --sbom-digest <service>=<sbom sha256> --sbom-ci-run <CI run id> --write deploy/records, then commit the "
        "record by PR (one --provenance-result per serving digest and one --sbom-digest per service, from the check_sbom.py CI "
        "output)",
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
        # A qcai-api plan reads its manifest through corpus governance (R79-01); a qcai-frontend plan uses none.
        if args.manifest is None:
            manifest = None
        elif args.service == "qcai-api":
            manifest = read_target_manifest(args.manifest)
        else:
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        # Only a qcai-api plan reads the list (its manifest check); a qcai-frontend plan never does.
        withdrawals = load_withdrawals(args.withdrawals) if args.service == "qcai-api" else []
        lines = plan(load_records(args.records), args.service, manifest, withdrawals, args.project, args.region)
    except RollbackRefused as refusal:
        print(f"Rollback refused: {refusal}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
