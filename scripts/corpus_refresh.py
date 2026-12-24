"""Plan a corpus refresh and check its evidence packet, offline (AC-12-6, PD-263, DI-410; D-02, D-18).

  python scripts/corpus_refresh.py --plan --from-manifest FILE --to-manifest FILE
  python scripts/corpus_refresh.py --record --environment E --from-manifest FILE --to-manifest FILE < packet.json
  python scripts/corpus_refresh.py --check
  python scripts/corpus_refresh.py --write < sample_without_expected.json

A refresh is any change of manifest_sha256. This program writes no manifest, changes no database and sends nothing.
--plan compares two manifests, each read as a governed build reads it, and names for each changed item its classes of
fields, versions, span counts and the decision that a rights review has to state. It never prints a field's value.
Of the manifest's own fields only manifest_status and generator may change freely. A plan with an empty `changed` means
that only these two or the order of the items differ.
--record judges the packet: one rights review for each changed item, two approvals of the new manifest, and the two
citation checks of scripts/check_citations_resolvable.py (old and new build). The licence register is
corpus/license-register.csv of this checkout, so run it in the checkout of the new manifest. A valid record holds a
digest of each person key, never the key.
--check makes docs/evaluation/phase12/corpus_refresh_v1.json again from its inputs and compares the bytes; --write makes
the file once and never overwrites it. All its data are synthetic.

Codes in `problems`, each with the condition that sets it:
  manifest_field_unknown                    a changed field of an item or of the manifest has no class
  manifest_unchanged                        both manifests have the same manifest_sha256
  manifest_refused                          corpus governance refuses a manifest
  outside_development_d18_d02               --environment is not development (D-18, D-02; DI-410)
  other_environment                         the packet or a citation check names another environment
  time_in_the_future                        a time after the clock
  approved_catalogue_not_reviewed           review_problems finds something in the new manifest and the register
  rights_reviews_do_not_match_the_changes   not exactly one review for each changed item
  review_of_another_version                 not the new version, for a removed item the old one
  review_decision_differs_from_the_manifest the decision is not that of the plan
  review_role                               the role is not Content Owner
  review_basis                              no decision id; `approved` needs license-register:<this item id>, only it
  two_approvals_needed                      not exactly two approvals
  same_person_twice                         preparer and approvers share a person key
  same_role_twice                           preparer and approvers share a role
  unknown_role                              a role outside Content Owner, PI, Platform Owner, Product Owner
  approver_kind_not_admitted                the kind of preparer or approver is not synthetic
  approval_of_another_manifest              an approval does not name the new manifest_sha256
  approved_before_the_review                an approval before prepared_utc or a reviewed_utc; the same second is allowed
  citation_checks_of_different_exports      export_sha256 or exported_utc differs
  citation_check_of_another_build           old_build or new_build does not name the old or new manifest, or its number of
                                            spans is not that of the manifest's built items
  citation_export_too_old                   more than 7 days before the first approval, or after it
  stored_citation_not_resolvable            a check has a problem, a lost citation, no stored one, or counts that disagree
Two fixed texts belong to the sample: `refused: corpus_refresh_v1.json differs from its sources` and
`refused: corpus_refresh_v1.json exists`.
Exit codes: 0 plan, valid record, or the sample agrees; 1 everything else that could be judged; 2 wrong arguments,
unreadable input (`input: <part>.<field>`) or closed output. While CONFIG_PACKAGE_PATH is set, in any letter case, the
program stops with 2 and `input: environment.CONFIG_PACKAGE_PATH`.
A variable that the application's settings refuse gives `input: environment`. The ROLLOUT_* variables are not read.
Limits: two different keys do not prove two people, and evidence that is false in itself stays unseen.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
from hashlib import sha256
import io
import os
from pathlib import Path
import sys
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.config import ALL_VIDEO_NAMES, SOURCE_DOCUMENT_NAMES
from app.core.config_package import canonical_json
from app.core.corpus_governance import REGISTER_REVIEW_FIELDS, CorpusGovernanceError, CorpusRegistry, review_problems
from app.core.withdrawals import BASIS, is_listed

if __package__:
    from . import check_citations_resolvable as citations, phase12_packet as strict, rollback_by_digest as rollback
else:
    import check_citations_resolvable as citations
    import phase12_packet as strict
    import rollback_by_digest as rollback

REGISTER = REPO_ROOT / "corpus" / "license-register.csv"
SAMPLE_FILE = REPO_ROOT / "docs" / "evaluation" / "phase12" / "corpus_refresh_v1.json"
PLAN, PACKET, RECORD, SAMPLE = "qcai-corpus-refresh-plan", "qcai-corpus-refresh-packet", "qcai-corpus-refresh", "qcai-corpus-refresh-sample"
CLASSES = {
    "content": ("hash_basis", "sha256", "size_bytes", "version"),
    "segmentation": ("spans",),
    "approval": ("public_service",),
    "licence": ("license", "permitted_use", "source"),
    "plane": ("bound", "plane", "unbound_reason"),
    "media": ("media",),
    "metadata": ("peer_reviewed", "source_role", "source_year"),
    "files": ("asset_filenames", "asset_paths", "source_module", "storage"),
}
CLASS_OF = {field: name for name, fields in CLASSES.items() for field in fields}
# The manifest's own fields that a refresh may change. corpus_version and items are compared through the items.
FREE_FIELDS = {"corpus_version", "generator", "items", "manifest_status"}
REVIEWER = "Content Owner"
ROLES = (REVIEWER, "PI", "Platform Owner", "Product Owner")
REGISTER_BASIS = "license-register:"
REGISTER_COLUMNS = ("item_id", "version", "license", "permitted_use", "public_service", "asset_filenames", *REGISTER_REVIEW_FIELDS)
EXPORT_AGE = timedelta(days=7)


class Stopped(Exception):
    """A code that ends the judgement: nothing after it can be compared."""


def _head(report: str, **more: str) -> dict[str, Any]:
    return {"report": report, "format_version": 1, **more}


def _refused(head: dict[str, Any], problems: list[str]) -> tuple[int, dict[str, Any]]:
    return 1, {**head, "state": "refused", "problems": problems}


# ------------------------------------------------------------------------------------------------------------ plan


def _manifest(raw: bytes, part: str) -> tuple[CorpusRegistry, dict[str, Any], dict[str, Any]]:
    """One manifest: corpus governance's reading, its identity, and its JSON object."""
    value = strict.decode(raw, part)
    try:
        canonical_json(value)
        with rollback.manifest_snapshot(raw, "manifest.json") as path:
            registry = citations.governed(path)
            side = {"manifest_sha256": registry.manifest_sha256, "corpus_version": registry.corpus_version, "items": len(registry.items)}
    except CorpusGovernanceError:
        raise Stopped("manifest_refused") from None
    except (TypeError, UnicodeError):
        raise strict.Unreadable(part) from None
    # A manifest of schema 1.0 has no hash, plane or kind of an item, so there is nothing to compare.
    strict.need(registry.schema_version == "2.0", f"{part}.schema_version")
    return registry, side, value


def _differing(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return sorted(name for name in {*before, *after}
                  if (name in before) != (name in after) or canonical_json(before[name]) != canonical_json(after[name]))


def _spans(item: dict | None, part: str) -> int | None:
    spans = item and item.get("spans")
    if spans is None:
        return None
    strict.need(isinstance(spans, dict), f"{part}.items.spans")
    return strict.count(spans.get("count"), f"{part}.items.spans.count")


def _decision(item: dict | None, registry: CorpusRegistry) -> str:
    """The first of the five words that fits; `approved` as corpus governance reads it."""
    if item is None:
        return "removed"
    if is_listed(item["id"], item["sha256"], list(registry.withdrawals)):
        return "withdrawn"
    if item["kind"] == "authored":
        return "own_text"
    return "approved" if item["id"] in {approved.item_id for approved in registry.approved_items} else "not_approved"


def _built_spans(registry: CorpusRegistry) -> int:
    """What check_citations_resolvable.py counts in a build that agrees with this manifest."""
    return sum(item.spans_count for item in registry.built_items if item.kind != "video")


def compare(old_raw: bytes, new_raw: bytes) -> tuple[tuple[CorpusRegistry, CorpusRegistry], dict[str, Any], list[str]]:
    """The two registries, the two sides with each changed item, and the codes that forbid a plan."""
    old_registry, old_side, old_value = _manifest(old_raw, "from_manifest")
    registry, new_side, new_value = _manifest(new_raw, "to_manifest")
    old, new = ({item["id"]: item for item in value["items"]} for value in (old_value, new_value))
    changed, unknown = [], not set(_differing(old_value, new_value)) <= FREE_FIELDS
    for item_id in sorted({*old, *new}):
        before, after = old.get(item_id), new.get(item_id)
        if before is None or after is None:
            fields, classes = [], ["added" if before is None else "removed"]
            unknown = unknown or not set(after or {}) <= {"id", "kind", *CLASS_OF}
        else:
            fields = _differing(before, after)
            if not fields:
                continue
            classes = sorted({CLASS_OF[name] for name in fields if name in CLASS_OF})
            unknown = unknown or not set(fields) <= set(CLASS_OF)
        changed.append({
            "item_id": strict.text(item_id, citations.ITEM_ID, "to_manifest.items.id" if after else "from_manifest.items.id"),
            "kind": (after or before)["kind"], "classes": classes, "fields": fields,
            "version_from": before and before["version"], "version_to": after and after["version"],
            "spans_from": _spans(before, "from_manifest"), "spans_to": _spans(after, "to_manifest"), "decision": _decision(after, registry)})
    judged = (("manifest_field_unknown", unknown), ("manifest_unchanged", old_side["manifest_sha256"] == new_side["manifest_sha256"]))
    return (old_registry, registry), {"from": old_side, "to": new_side, "changed": changed}, [code for code, found in judged if found]


def plan(old_raw: bytes, new_raw: bytes) -> tuple[int, dict[str, Any]]:
    head = _head(PLAN)
    try:
        _, compared, problems = compare(old_raw, new_raw)
    except Stopped as stop:
        return _refused(head, [str(stop)])
    if problems:
        return _refused(head, problems)
    return 0, {**head, **compared, "problems": [], "promotion_authorized": False}


# ---------------------------------------------------------------------------------------------------------- record


def read_register(raw: bytes) -> list[dict[str, str]]:
    """The rows as app.core.corpus_governance.load_license_register gives them, from a whole table only."""
    try:
        table = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        raise strict.Unreadable("register") from None
    rows = [row for row in table if row]
    strict.need(rows and rows[0] == table[0] and len(set(rows[0])) == len(rows[0]) and set(REGISTER_COLUMNS) <= set(rows[0]), "register")
    strict.need(all(len(row) == len(rows[0]) for row in rows), "register")
    return [{name: value.strip() for name, value in zip(rows[0], row, strict=True)} for row in rows[1:]]


def _string(value: Any, place: str) -> None:
    strict.need(isinstance(value, str) and value, place)


def _person(value: Any, part: str, *more: str) -> None:
    strict.keys(value, ("role", "person", "kind", *more), part)
    _string(value["role"], f"{part}.role")
    strict.need(isinstance(value["person"], str) and value["person"].startswith("p-") and len(value["person"]) == 34
                and set(value["person"][2:]) <= set("0123456789abcdef"), f"{part}.person")
    _string(value["kind"], f"{part}.kind")


def read_packet(value: Any) -> dict[str, Any]:
    """The packet's form. What a role, kind, decision or basis says is judged, not refused here."""
    strict.envelope(value, PACKET, ("environment", "prepared_utc", "preparer", "rights_reviews", "approvals", "citation_checks"), "packet")
    strict.word(value["environment"], citations.ENVIRONMENTS, "packet.environment")
    strict.moment(value["prepared_utc"], "packet.prepared_utc")
    _person(value["preparer"], "packet.preparer")
    part = "packet.rights_reviews"
    for row in strict.items(value["rights_reviews"], part):
        strict.keys(row, ("item_id", "version", "decision", "basis", "role", "reviewed_utc"), part)
        for name in ("item_id", "version", "decision", "basis", "role"):
            _string(row[name], f"{part}.{name}")
        strict.moment(row["reviewed_utc"], f"{part}.reviewed_utc")
    part = "packet.approvals"
    for row in strict.items(value["approvals"], part):
        _person(row, part, "manifest_sha256", "approved_utc")
        strict.text(row["manifest_sha256"], strict.SHA256, f"{part}.manifest_sha256")
        strict.moment(row["approved_utc"], f"{part}.approved_utc")
    part = "packet.citation_checks"
    for name, check in strict.keys(value["citation_checks"], ("old_build", "new_build"), part).items():
        citations.read_resolution(check, f"{part}.{name}")
    return value


def _not_resolvable(check: dict[str, Any]) -> bool:
    """Judged from the counts, not from the other program's word: a loss in any place, or counts that do not add up."""
    places = list(check["by_place"].values())
    counts = [check, *places]
    return bool(check["problems"] or check["stored"] == 0 or any(row[name] for row in counts for name in citations.LOST)
                or any(row["resolved_current"] + row["resolved_registered"] != row["stored"] or row["withheld"] > row["stored"] for row in counts)
                or (check["resolved_current"] > 0 and check["build"]["spans"] == 0)
                or any(check[name] != sum(row[name] for row in places) for name in citations.COUNTERS))


def _export_counts_differ(old_check: dict[str, Any], new_check: dict[str, Any]) -> bool:
    """These counts come from the export and not from the build, so one export gives them twice."""
    return old_check["export_sha256"] == new_check["export_sha256"] and any(
        old_check["by_place"][place][name] != new_check["by_place"][place][name]
        for place in citations.PLACES for name in ("stored", *citations.NOT_CHECKED))


def _basis_differs(review: dict[str, str], decision: str) -> bool:
    if BASIS.fullmatch(review["basis"]) is None:
        return True
    if decision == "approved":
        return review["basis"] != REGISTER_BASIS + review["item_id"]
    return review["basis"].startswith(REGISTER_BASIS)


def person_digest(manifest_sha256: str, key: str) -> str:
    return sha256(f"qcai-corpus-refresh-v1|{manifest_sha256}|{key}".encode()).hexdigest()


def _judge(compared: dict[str, Any], registries: tuple[CorpusRegistry, CorpusRegistry], register: list[dict[str, str]], packet: dict[str, Any], *,
           environment: str, now: datetime) -> list[str]:
    new_sha = compared["to"]["manifest_sha256"]
    planned = {row["item_id"]: row for row in compared["changed"]}
    reviews, approvals = packet["rights_reviews"], packet["approvals"]
    matched = [(row, planned[row["item_id"]]) for row in reviews if row["item_id"] in planned]
    people = [packet["preparer"], *approvals]
    old_check, new_check = checks = [packet["citation_checks"][name] for name in ("old_build", "new_build")]
    prepared = strict.moment(packet["prepared_utc"], "packet")
    reviewed = [strict.moment(row["reviewed_utc"], "packet") for row in reviews]
    approved = [strict.moment(row["approved_utc"], "packet") for row in approvals]
    exported = [strict.moment(check["exported_utc"], "packet") for check in checks]
    first = min(approved, default=None)
    judged = (
        ("outside_development_d18_d02", environment != "development"),
        ("other_environment", any(row["environment"] != environment for row in (packet, *checks))),
        ("time_in_the_future", any(when > now for when in (prepared, *reviewed, *approved, *exported))),
        ("approved_catalogue_not_reviewed", bool(review_problems(registries[1], register, [*SOURCE_DOCUMENT_NAMES, *ALL_VIDEO_NAMES]))),
        ("rights_reviews_do_not_match_the_changes", sorted(row["item_id"] for row in reviews) != sorted(planned)),
        ("review_of_another_version", any(row["version"] != (item["version_to"] or item["version_from"]) for row, item in matched)),
        ("review_decision_differs_from_the_manifest", any(row["decision"] != item["decision"] for row, item in matched)),
        ("review_role", any(row["role"] != REVIEWER for row in reviews)),
        ("review_basis", any(_basis_differs(row, planned.get(row["item_id"], row)["decision"]) for row in reviews)),
        ("two_approvals_needed", len(approvals) != 2),
        ("same_person_twice", len({row["person"] for row in people}) != len(people)),
        ("same_role_twice", len({row["role"] for row in people}) != len(people)),
        ("unknown_role", any(row["role"] not in ROLES for row in people)),
        ("approver_kind_not_admitted", any(row["kind"] != "synthetic" for row in people)),
        ("approval_of_another_manifest", any(row["manifest_sha256"] != new_sha for row in approvals)),
        ("approved_before_the_review", first is not None and first < max([prepared, *reviewed])),
        ("citation_checks_of_different_exports", any(old_check[name] != new_check[name] for name in ("export_sha256", "exported_utc"))),
        ("citation_check_of_another_build", any(check["build"] != {**{name: compared[side][name] for name in ("manifest_sha256", "corpus_version")},
                                                                   "spans": _built_spans(registry)}
                                                for check, side, registry in zip(checks, ("from", "to"), registries, strict=True))),
        ("citation_export_too_old", first is not None and any(not first - EXPORT_AGE <= when <= first for when in exported)),
        ("stored_citation_not_resolvable", any(_not_resolvable(check) for check in checks) or _export_counts_differ(*checks)),
    )
    return [code for code, found in judged if found]


def record(old_raw: bytes, new_raw: bytes, register_raw: bytes, packet: Any, *, environment: str, now: datetime) -> tuple[int, dict[str, Any]]:
    head = _head(RECORD, environment=environment)
    register, packet = read_register(register_raw), read_packet(packet)
    try:
        registries, compared, problems = compare(old_raw, new_raw)
    except Stopped as stop:
        return _refused(head, [str(stop)])
    problems += _judge(compared, registries, register, packet, environment=environment, now=now)
    if problems:
        return _refused(head, problems)
    new_sha = compared["to"]["manifest_sha256"]
    reviews = {row["item_id"]: row for row in packet["rights_reviews"]}
    changed = []
    for row in compared["changed"]:
        review = reviews[row["item_id"]]
        changed.append({**{name: value for name, value in row.items() if name != "decision"},
                        "review": {name: review[name] for name in ("decision", "basis", "role", "reviewed_utc")}})
    return 0, {
        **head, "state": "valid", "problems": [], "evidence": "synthetic", "prepared_utc": packet["prepared_utc"],
        "from": compared["from"], "to": compared["to"], "changed": changed,
        "preparer": {"role": packet["preparer"]["role"], "person_digest": person_digest(new_sha, packet["preparer"]["person"])},
        "approvals": [{"role": row["role"], "person_digest": person_digest(new_sha, row["person"]), "approved_utc": row["approved_utc"]}
                      for row in packet["approvals"]],
        "citation_checks": {name: {key: packet["citation_checks"][name][key] for key in ("export_sha256", "exported_utc", *citations.COUNTERS)}
                            for name in ("old_build", "new_build")},
        "register_sha256": sha256(register_raw.replace(b"\r\n", b"\n")).hexdigest(),
        "dual_id_window": {"corpus_versions": [compared[side]["corpus_version"] for side in ("from", "to")], "until": "next_promotion"},
        "promotion_authorized": False}


# ---------------------------------------------------------------------------------------------------------- sample


def make_sample(data: bytes, *, committed: bool) -> tuple[bytes, list[str]]:
    """The whole file from its own `inputs` and fixed clock, and the problems of its plan and record."""
    value = strict.envelope(strict.decode(data, "sample"), SAMPLE, ("now_utc", "inputs", *(("expected",) if committed else ())), "sample")
    now = strict.moment(value["now_utc"], "sample.now_utc")
    inputs = strict.keys(value["inputs"], ("from_manifest", "to_manifest", "register", "packet"), "sample.inputs")
    texts = []
    for name in ("from_manifest", "to_manifest", "register"):
        _string(inputs[name], f"sample.inputs.{name}")
        try:
            texts.append(inputs[name].encode("utf-8"))
        except UnicodeError:
            raise strict.Unreadable(f"sample.inputs.{name}") from None
    _, planned = plan(texts[0], texts[1])
    _, recorded = record(*texts, inputs["packet"], environment="development", now=now)
    sources = {name: value[name] for name in ("report", "format_version", "now_utc", "inputs")}
    return strict.dump({**sources, "expected": {"plan": planned, "record": recorded}}), [*planned["problems"], *recorded["problems"]]


def _sample(write: bool) -> tuple[int, dict[str, Any]]:
    head = _head(SAMPLE)
    try:
        if write:
            data, problems = make_sample(strict.read_stdin("sample"), committed=False)
            if problems:
                return _refused(head, list(dict.fromkeys(problems)))
            strict.write_file(SAMPLE_FILE, data)
        else:
            strict.check_file(SAMPLE_FILE, make_sample(strict.read_file(SAMPLE_FILE, "sample"), committed=True)[0])
    except strict.Refused as error:
        return _refused(head, [str(error)])
    return 0, {**head, "state": "valid", "problems": []}


def main(argv: list[str] | None = None) -> int:
    parser = strict.Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--plan", action="store_true", help="compare the two manifests")
    modes.add_argument("--record", action="store_true", help="judge the packet on standard input and print the record")
    modes.add_argument("--check", action="store_true", help="make the committed sample again and compare its bytes")
    modes.add_argument("--write", action="store_true", help="write the committed sample once, from its inputs on standard input")
    parser.add_argument("--environment", choices=citations.ENVIRONMENTS, help="the environment of the refresh, for --record")
    parser.add_argument("--from-manifest", type=Path, metavar="FILE", help="the manifest in service")
    parser.add_argument("--to-manifest", type=Path, metavar="FILE", help="the manifest of the refresh")
    args = parser.parse_args(argv)
    if (args.environment is not None) != args.record:
        parser.wrong("--record needs --environment, and no other mode takes it")
    if any((path is not None) != (args.plan or args.record) for path in (args.from_manifest, args.to_manifest)):
        parser.wrong("--plan and --record need --from-manifest and --to-manifest, and no other mode takes them")

    @citations.without_rollout()
    def work() -> tuple[int, dict[str, Any]]:
        # governed_registry does not read this variable. The stop keeps every later reader of the package out of doubt.
        strict.need(not any(name.upper() == "CONFIG_PACKAGE_PATH" for name in os.environ), "environment.CONFIG_PACKAGE_PATH")
        if args.check or args.write:
            return _sample(args.write)
        old_raw, new_raw = strict.read_file(args.from_manifest, "from_manifest"), strict.read_file(args.to_manifest, "to_manifest")
        if args.plan:
            return plan(old_raw, new_raw)
        packet = strict.decode(strict.read_stdin("packet"), "packet")
        return record(old_raw, new_raw, strict.read_file(REGISTER, "register"), packet, environment=args.environment, now=strict.now())

    head = _head(RECORD, environment=args.environment) if args.record else _head(PLAN if args.plan else SAMPLE)
    return strict.finish(work, head={**head, "state": "refused"}, unreadable=2)


if __name__ == "__main__":
    raise SystemExit(main())
