"""scripts/corpus_refresh.py and scripts/check_citations_resolvable.py (AC-12-6, PD-263, DI-410; D-02, D-18).

The stored citations come from an own database in memory through the real export command. People, manifests of three
items and reviews are synthetic."""

from __future__ import annotations

import ast
from collections import Counter
from contextlib import contextmanager
import copy
from datetime import UTC, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from textwrap import dedent
from types import SimpleNamespace

import pytest
from sqlalchemy import insert

from app.core import corpus_governance, reviewer_access
from app.core.config import SOURCE_DOCUMENT_NAMES
from app.core.config_package import canonical_sha256, get_config_package
from app.core.corpus_governance import load_license_register
from app.core.manifest_v2 import compute_corpus_version, dumps_manifest
from app.core.source_assets import source_asset_id
from app.db_models import QAInteraction, TutorThread, TutorTurn
from app.services import content_assembler
from app.services.span_store import persist_spans
from app.services.spans import authored_canonical_bytes, authored_sha256, build_identity_registry, build_spans, canonical_authored, make_splitter, span_set_digest
from scripts import check_citations_resolvable as citations, corpus_refresh as refresh, export_citation_spans, phase12_packet, read_only_export
from test_cloud_write_gate import imported_process_uses
import v3_fakes

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
NAMES = ("check_citations_resolvable.py", "corpus_refresh.py")
SAMPLE = ROOT / "docs" / "evaluation" / "phase12" / "corpus_refresh_v1.json"
NOW = datetime(2027, 1, 11, tzinfo=UTC)
QA, TURNS, CLAIMS = "qa_interactions.citations", "tutor_turns.citations", "tutor_turns.claims"
OWN = "authored-curriculum"
MARKER = "marker licence text"
SMALL_DOCUMENT = "Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence_Models.docx"

REFRESH_CODES = """manifest_field_unknown manifest_unchanged manifest_refused outside_development_d18_d02 other_environment time_in_the_future
    approved_catalogue_not_reviewed rights_reviews_do_not_match_the_changes review_of_another_version review_decision_differs_from_the_manifest
    review_role review_basis two_approvals_needed same_person_twice same_role_twice unknown_role approver_kind_not_admitted approval_of_another_manifest
    approved_before_the_review citation_checks_of_different_exports citation_check_of_another_build citation_export_too_old
    stored_citation_not_resolvable""".split()
CITATION_CODES = "time_in_the_future build_differs_from_its_manifest unresolved original_version_missing unreadable no_stored_citation".split()


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(phase12_packet, "now", lambda: NOW)


def key(name: str) -> str:
    return "p-" + hashlib.sha256(name.encode()).hexdigest()[:32]


def run(command, capsysbinary, *arguments, stdin: bytes = b"") -> tuple[int, dict]:
    """The command's exit code and its one object."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(stdin)))
        code = command.main([str(argument) for argument in arguments])
    out = capsysbinary.readouterr().out
    assert out.endswith(b"\n") and out.count(b"\n") == 1
    return code, json.loads(out)


# ------------------------------------------------------------------------------------------- synthetic manifests


def spans_of(count: int, digit: str) -> dict:
    return {"scheme": "span-v2", "canonical_text": "sections-v1", "count": count, "set_sha256": digit * 64}


def item(item_id: str, kind: str, digit: str, **changes) -> dict:
    return {"id": item_id, "kind": kind, "plane": "public", "asset_filenames": [], "asset_paths": [], "storage": "git", "sha256": digit * 64,
            "hash_basis": "content-sha256", "size_bytes": 1000, "version": "sha256:" + digit * 16, "bound": True, "unbound_reason": None, "spans": None,
            "media": None, "source": MARKER, "license": MARKER, "permitted_use": MARKER, "public_service": False, **changes}


def text_of(*items: dict, **changes) -> bytes:
    ordered = sorted(items, key=lambda row: row["id"])
    return dumps_manifest({"schema_version": "2.0", "manifest_status": "synthetic", "generator": "synthetic", "span_scheme": "span-v2",
                           "corpus_version": compute_corpus_version(ordered), "items": ordered, **changes}).encode()


LESSONS = item(OWN, "authored", "1", spans=spans_of(3, "a"))
NEW_LESSONS = {**LESSONS, "sha256": "4" * 64, "version": "sha256:" + "4" * 16, "size_bytes": 1010, "spans": spans_of(4, "c")}
READING = item("synthetic-reading", "document", "2", asset_filenames=["synthetic-reading.docx"], spans=spans_of(5, "b"))
CLIP = item("synthetic-clip", "video", "3", asset_filenames=["synthetic-clip.mp4"], media={"duration_s": 1.0})
OLD, NEW = text_of(LESSONS, READING, CLIP), text_of(NEW_LESSONS, READING)
# The corpus_version of the first manifest under another span scheme.
OTHER_SCHEME = compute_corpus_version([CLIP, LESSONS, READING], "span-v9")
REGISTER_HEAD = "item_id,version,source,license,permitted_use,public_service,library_confirmation,asset_filenames,reviewed_by,reviewed_at,notes\n"


def resolution(side: dict, spans: int, *, current: int = 2, registered: int = 0) -> dict:
    """What the citation check prints for a build, with the same counts in each of the three places."""
    row = {**dict.fromkeys(citations.COUNTERS, 0), "stored": current + registered, "resolved_current": current, "resolved_registered": registered}
    return {"report": "qcai-citation-resolution", "format_version": 1, "environment": "development", "exported_utc": "2027-01-10T08:00:00Z",
            "export_sha256": "6" * 64, "build": {"manifest_sha256": side["manifest_sha256"], "corpus_version": side["corpus_version"], "spans": spans},
            **{name: 3 * count for name, count in row.items()}, "by_place": {place: dict(row) for place in (QA, TURNS, CLAIMS)},
            "not_covered": ["response_ledger.entry", "v3_gold_labels.entry", "tutor_turn_idempotency.response_body", "evidential_cache_entries.value"],
            "problems": []}


def evidence(old: bytes, new: bytes) -> dict:
    """A complete packet for this pair of manifests."""
    registries, compared, _ = refresh.compare(old, new)
    spans = [refresh._built_spans(registry) for registry in registries]
    basis = {"own_text": "P2-12-D-22", "removed": "PD-263", "withdrawn": "PD-116", "not_approved": "D-31"}
    return {
        "report": "qcai-corpus-refresh-packet", "format_version": 1, "environment": "development", "prepared_utc": "2027-01-10T09:00:00Z",
        "preparer": {"role": "Platform Owner", "person": key("preparer"), "kind": "synthetic"},
        "rights_reviews": [{"item_id": row["item_id"], "version": row["version_to"] or row["version_from"], "decision": row["decision"],
                            "basis": basis.get(row["decision"], "license-register:" + row["item_id"]), "role": "Content Owner",
                            "reviewed_utc": "2027-01-10T10:00:00Z"} for row in compared["changed"]],
        "approvals": [{"role": role, "person": key(role), "kind": "synthetic", "manifest_sha256": compared["to"]["manifest_sha256"], "approved_utc": when}
                      for role, when in (("Product Owner", "2027-01-10T11:00:00Z"), ("PI", "2027-01-10T12:00:00Z"))],
        "citation_checks": {"old_build": resolution(compared["from"], spans[0]), "new_build": resolution(compared["to"], spans[1], current=1, registered=1)}}


def judged(change=None, *, old: bytes = OLD, new: bytes = NEW, register: str = REGISTER_HEAD, environment: str = "development") -> list[str]:
    """The codes of the record, after `change` edited a complete packet."""
    packet = evidence(old, new)
    if change is not None:
        change(packet)
    code, result = refresh.record(old, new, register.encode(), packet, environment=environment, now=NOW)
    assert (code, result["state"]) == ((1, "refused") if result["problems"] else (0, "valid"))
    if code:
        assert set(result) == {"report", "format_version", "environment", "state", "problems"}
    assert not any(secret in json.dumps(result) for secret in (MARKER, key("preparer"), key("PI"), key("Product Owner")))
    return result["problems"]


# -------------------------------------------------------------------------------------------------------- builds


def lesson_builds() -> tuple[list, list]:
    """The lessons of the old and of the new release: the last module is removed and an earlier lesson gets a word."""
    old = copy.deepcopy(content_assembler.MODULE_BLUEPRINTS)
    new = copy.deepcopy(old[:-1])
    lesson = (new[-1].get("lessons") or [new[-1]["lesson"]])[-1]
    lesson["summary"] = "Note: " + lesson["summary"]
    return old, new


def manifest_of(blueprints: list, **documents: dict) -> bytes:
    """This checkout's manifest with the authored item of these lessons."""
    manifest = json.loads((ROOT / "corpus/public/manifest.json").read_bytes())
    version = "sha256:" + authored_sha256(blueprints)[:16]
    records = build_spans(canonical_authored(blueprints, item_version=version), make_splitter(get_config_package(refresh_settings())))
    for row in manifest["items"]:
        if row["kind"] == "authored":
            row.update(sha256=authored_sha256(blueprints), version=version, size_bytes=len(authored_canonical_bytes(blueprints)),
                       spans={**row["spans"], "count": len(records), "set_sha256": span_set_digest(record.span_id for record in records)})
        row.update(documents.get(row["id"], {}))
    manifest["corpus_version"] = compute_corpus_version(manifest["items"])
    return dumps_manifest(manifest).encode()


def refresh_settings():
    return citations.governed(ROOT / "corpus/public/manifest.json").settings


@contextmanager
def checkout(folder: Path, blueprints: list, manifest: bytes):
    """A checkout with these lessons and this manifest; the rest is this checkout."""
    path = folder / "manifest.json"
    path.write_bytes(manifest)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(content_assembler, "MODULE_BLUEPRINTS", blueprints)
        patch.setattr(citations, "MANIFEST", path)
        yield


def built_spans():
    settings = citations.governed(citations.MANIFEST).settings.model_copy(update={"source_assets_root": str(ROOT)})
    registry, _ = build_identity_registry(settings, include_unapproved=False)
    return registry.records


def answer(factory, records, corpus_version: str, number: int) -> None:
    """What the application stores when an answer and a turn cite these spans: the citations, the claims and the span rows."""
    cited = [{"chunk_id": row.span_id, "span_id": row.span_id, "content_hash": row.content_hash, "item_id": row.item_id, "item_version": row.item_version,
              "citation_schema": 2, "resolution": "resolved", "excerpt": MARKER} for row in records]
    old_form = {"chunk_id": "legacy-chunk", "excerpt": MARKER}
    with factory() as db:
        db.execute(insert(TutorThread).values(id=f"thread-{number}", user_id="synthetic-learner", title=MARKER))
        db.execute(insert(QAInteraction).values(user_id="synthetic-learner", question=MARKER, answer=MARKER, citations=[*cited, old_form]))
        db.execute(insert(TutorTurn).values(
            id=f"turn-{number}", thread_id=f"thread-{number}", user_id="synthetic-learner", resolved_query=MARKER, retrieval_mode="m", provider="none", model="m",
            decision="answer", decision_reason="r", citations=cited, corpus_version="c", policy_version="p",
            claims=[{"claim_id": "claim", "text": MARKER, "cited_span_ids": [row.span_id]} for row in records]))
        persist_spans(db, records, corpus_version=corpus_version, registered_by="write-through")
        db.commit()


def exported(engine) -> dict:
    """The output of the real export command."""
    out = io.BytesIO()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(read_only_export, "clock", lambda: datetime(2027, 1, 10, 8, tzinfo=UTC))
        assert export_citation_spans.main(["--environment", "development"], engine=engine, stdout=out) == 0
    return json.loads(out.getvalue())


@pytest.fixture(scope="module")
def releases(tmp_path_factory):
    """Two releases, and the export after both of them were asked: every span of each build is cited."""
    old, new = lesson_builds()
    folder = tmp_path_factory.mktemp("releases")
    result = SimpleNamespace(old=old, new=new, old_manifest=manifest_of(old), new_manifest=manifest_of(new))
    with v3_fakes.fresh_v3_sessions() as (factory, engine):
        with checkout(folder, old, result.old_manifest):
            result.old_spans = built_spans()
            answer(factory, result.old_spans, "corpus-old", 1)
            result.before = exported(engine)
        with checkout(folder, new, result.new_manifest):
            result.new_spans = built_spans()
            answer(factory, result.new_spans, "corpus-new", 2)
            result.after = exported(engine)
    return result


def check(capsysbinary, export: dict, environment: str = "development") -> tuple[int, dict]:
    return run(citations, capsysbinary, "--environment", environment, stdin=json.dumps(export).encode())


def three(citations_: int, claims: int | None = None) -> int:
    """The number over the three places."""
    return 2 * citations_ + (citations_ if claims is None else claims)


# ------------------------------------------------------------------------------------------------------- AC-12-6


def test_ac_12_6_after_a_refresh_every_prior_citation_resolves_to_its_original_span_version(releases, tmp_path, capsysbinary):
    old, new = ({row.span_id for row in rows} for rows in (releases.old_spans, releases.new_spans))
    assert old & new and old - new and new - old
    results = {}
    # Forward: the citations of the old release in both builds. Back: the citations of both releases in both builds.
    for name, export in (("before", releases.before), ("after", releases.after)):
        for build, blueprints, manifest, current in (("old", releases.old, releases.old_manifest, old), ("new", releases.new, releases.new_manifest, new)):
            with checkout(tmp_path, blueprints, manifest):
                code, result = results[name, build] = check(capsysbinary, export)
            stored = [old] if name == "before" else [old, new]
            assert (code, result["problems"]) == (0, []) and result["build"]["spans"] == len(current)
            assert result["stored"] == sum(three(len(ids)) for ids in stored)
            assert result["resolved_current"] == sum(three(len(ids & current)) for ids in stored)
            assert result["resolved_registered"] == sum(three(len(ids - current)) for ids in stored)
            assert result["legacy_unresolved"] == len(stored) and result["withheld"] == result["unresolved"] == result["original_version_missing"] == 0
            assert "span-" not in json.dumps(result) and MARKER not in json.dumps(result)

    # The printed objects are the citation checks of a packet for the same two manifests.
    packet = evidence(releases.old_manifest, releases.new_manifest)
    packet["citation_checks"] = {"old_build": results["before", "old"][1], "new_build": results["before", "new"][1]}
    files = tmp_path / "from.json", tmp_path / "to.json"
    for path, data in zip(files, (releases.old_manifest, releases.new_manifest), strict=True):
        path.write_bytes(data)
    code, record = run(refresh, capsysbinary, "--record", "--environment", "development", "--from-manifest", files[0], "--to-manifest", files[1],
                       stdin=json.dumps(packet).encode())
    assert code == 0 and record["state"] == "valid" and [row["item_id"] for row in record["changed"]] == [OWN]
    assert record["changed"][0]["classes"] == ["content", "segmentation"]


def test_ac_12_6_a_replaced_or_discarded_binding_is_found(releases, tmp_path, capsysbinary):
    kept = {row.span_id for row in releases.old_spans} & {row.span_id for row in releases.new_spans}
    versions = {row.item_version for row in releases.old_spans}, {row.item_version for row in releases.new_spans}
    assert [len(found) for found in versions] == [1, 1] and versions[0] != versions[1]
    replaced, discarded = copy.deepcopy(releases.before), copy.deepcopy(releases.before)
    for row in replaced["registered_spans"]:
        row["item_version"] = next(iter(versions[1])) if row["span_id"] in kept else row["item_version"]
    discarded["registered_spans"] = []
    with checkout(tmp_path, releases.new, releases.new_manifest):
        code, result = check(capsysbinary, replaced)
        # A claim holds no version, so only the two places with citations can show the loss.
        assert (code, result["problems"], result["original_version_missing"]) == (1, ["original_version_missing"], 2 * len(kept))
        assert result["unresolved"] == 0
        code, result = check(capsysbinary, discarded)
        assert (code, result["problems"]) == (1, ["unresolved", "original_version_missing"])
        assert result["unresolved"] == three(len(releases.old_spans) - len(kept)) and result["original_version_missing"] == 2 * len(kept)


def _third(packet):
    packet["approvals"].append({**packet["approvals"][0], "role": "Content Owner", "person": key("third")})


@pytest.mark.parametrize("change,codes", [
    (lambda p: p["approvals"].clear(), ["two_approvals_needed"]),
    (lambda p: p["approvals"].pop(), ["two_approvals_needed"]),
    (_third, ["two_approvals_needed"]),
    (lambda p: p["approvals"][1].update(person=p["approvals"][0]["person"]), ["same_person_twice"]),
    (lambda p: p["approvals"][1].update(role=p["approvals"][0]["role"]), ["same_role_twice"]),
    (lambda p: p["approvals"][1].update(person=p["preparer"]["person"]), ["same_person_twice"]),
    (lambda p: p["approvals"][1].update(role=p["preparer"]["role"]), ["same_role_twice"]),
    (lambda p: p["approvals"].__setitem__(1, copy.deepcopy(p["approvals"][0])), ["same_person_twice", "same_role_twice"]),
    (lambda p: p["approvals"][0].update(approved_utc="2027-01-10T10:00:00Z"), []),
    (lambda p: None, []),
], ids=["none", "one", "three", "one-person-twice", "one-role-twice", "the-preparer", "the-preparers-role", "one-approval-copied", "same-second", "two"])
def test_ac_12_6_a_refresh_without_two_distinct_approvals_is_refused(change, codes):
    assert judged(change) == codes


@pytest.mark.parametrize("environment", ["staging", "preview", "production"])
def test_ac_12_6_outside_development_a_refresh_is_refused_with_a_staffed_pool_too(environment, monkeypatch):
    monkeypatch.setattr(reviewer_access, "reviewer_admitted", lambda settings: True)

    def moved(packet):
        for row in (packet, *packet["citation_checks"].values()):
            row["environment"] = environment

    assert judged(moved, environment=environment) == ["outside_development_d18_d02"]


def test_ac_12_6_a_refresh_writes_a_new_manifest_hash_and_opens_a_dual_id_window():
    sample = json.loads(SAMPLE.read_bytes())
    texts = [sample["inputs"][name].encode() for name in ("from_manifest", "to_manifest", "register")]
    code, record = refresh.record(*texts, sample["inputs"]["packet"], environment="development", now=NOW)
    assert code == 0
    hashes = [canonical_sha256(json.loads(sample["inputs"][name])) for name in ("from_manifest", "to_manifest")]
    assert hashes == ["6162efb96b5a639f80f609f9afc35cf85698a77e58017c6a958bd6586740e4b8", "79067cb15bc6bf9c75434e24e05514f80200b3a239e2ded21038e56f4310fc5d"]
    assert [record[side] for side in ("from", "to")] == [{"manifest_sha256": hashes[0], "corpus_version": "corpus-3dd2309e5c55f5aa", "items": 3},
                                                       {"manifest_sha256": hashes[1], "corpus_version": "corpus-297a13ff1882e83b", "items": 2}]
    assert record["dual_id_window"] == {"corpus_versions": ["corpus-3dd2309e5c55f5aa", "corpus-297a13ff1882e83b"], "until": "next_promotion"}
    assert record["promotion_authorized"] is False and record["state"] == "valid" and record["evidence"] == "synthetic"


# ---------------------------------------------------------------------------------------------------------- plan


def test_the_plan_names_each_change_by_class_and_never_prints_a_value(tmp_path, capsysbinary):
    new = text_of(NEW_LESSONS, {**READING, "license": MARKER + " two", "source_year": 2025}, item("another-reading", "document", "7", asset_filenames=["another-reading.docx"]))
    paths = tmp_path / "from.json", tmp_path / "to.json"
    paths[0].write_bytes(OLD)
    paths[1].write_bytes(new)
    code, plan = run(refresh, capsysbinary, "--plan", "--from-manifest", paths[0], "--to-manifest", paths[1])
    assert code == 0 and list(plan) == ["report", "format_version", "from", "to", "changed", "problems", "promotion_authorized"] and MARKER not in json.dumps(plan)
    two = "sha256:" + "2" * 16
    row = ("item_id", "kind", "classes", "fields", "version_from", "version_to", "spans_from", "spans_to", "decision")
    assert [tuple(changed) for changed in plan["changed"]] == [row] * 4 and [tuple(changed.values()) for changed in plan["changed"]] == [
        ("another-reading", "document", ["added"], [], None, "sha256:" + "7" * 16, None, None, "not_approved"),
        (OWN, "authored", ["content", "segmentation"], ["sha256", "size_bytes", "spans", "version"], "sha256:" + "1" * 16, "sha256:" + "4" * 16, 3, 4, "own_text"),
        ("synthetic-clip", "video", ["removed"], [], "sha256:" + "3" * 16, None, None, None, "removed"),
        ("synthetic-reading", "document", ["licence", "metadata"], ["license", "source_year"], two, two, 5, 5, "not_approved")]


@pytest.mark.parametrize("name,fields", [
    ("content", ("hash_basis", "sha256", "size_bytes", "version")), ("segmentation", ("spans",)), ("approval", ("public_service",)),
    ("licence", ("license", "permitted_use", "source")), ("plane", ("bound", "plane", "unbound_reason")), ("media", ("media",)),
    ("metadata", ("peer_reviewed", "source_role", "source_year")), ("files", ("asset_filenames", "asset_paths", "source_module", "storage"))])
def test_every_field_of_a_manifest_item_has_its_class(name, fields):
    assert refresh.CLASSES[name] == fields and len(refresh.CLASSES) == 8
    known = {field for item_ in json.loads((ROOT / "corpus/public/manifest.json").read_bytes())["items"] for field in item_}
    assert known <= {"id", "kind", *refresh.CLASS_OF}


def test_the_decision_is_the_first_word_that_fits(monkeypatch):
    name = SOURCE_DOCUMENT_NAMES[0]
    approved = item(source_asset_id(name, "document"), "document", "8", asset_filenames=[name], public_service=True)

    def decision(*items, item_id):
        return {row["item_id"]: row["decision"] for row in refresh.compare(text_of(LESSONS, CLIP), text_of(*items))[1]["changed"]}[item_id]

    assert decision(NEW_LESSONS, item_id=OWN) == "own_text" and decision(NEW_LESSONS, item_id="synthetic-clip") == "removed"
    assert decision(LESSONS, approved, item_id=approved["id"]) == "approved"
    # An approval of an item on the private plane, or of an unbound one, serves nothing.
    assert decision(LESSONS, {**approved, "plane": "private"}, item_id=approved["id"]) == "not_approved"
    assert decision(LESSONS, {**approved, "bound": False, "unbound_reason": "synthetic"}, item_id=approved["id"]) == "not_approved"
    listed = ({"item_id": approved["id"], "sha256": "0" * 64, "basis": "D-02", "withdrawn_on": "2027-01-01"},
              {"item_id": "another", "sha256": "4" * 64, "basis": "D-02", "withdrawn_on": "2027-01-01"})
    monkeypatch.setattr(corpus_governance, "current_withdrawals", lambda: listed)
    assert decision(LESSONS, approved, item_id=approved["id"]) == decision(NEW_LESSONS, item_id=OWN) == "withdrawn"


# --------------------------------------------------------------------------------------------- the refresh codes


NAME = SOURCE_DOCUMENT_NAMES[0]
SERVED = item(source_asset_id(NAME, "document"), "document", "8", asset_filenames=[NAME], public_service=True, spans=spans_of(2, "d"))
SERVED_ROW = f"{SERVED['id']},{SERVED['version']},x,{MARKER},{MARKER},true,confirmed,{NAME},synthetic,2027-01-01,x\n"
WITH_SERVED = {"new": text_of(NEW_LESSONS, READING, SERVED), "register": REGISTER_HEAD + SERVED_ROW}


def review(**changes):
    """Change the review of the authored item, which is the first one."""
    return lambda packet: packet["rights_reviews"][0].update(changes)


def approval(**changes):
    return lambda packet: packet["approvals"][0].update(changes)


def both_checks(**changes):
    return lambda packet: [check.update(changes) for check in packet["citation_checks"].values()]


def served_basis(basis):
    return lambda packet: next(row for row in packet["rights_reviews"] if row["item_id"] == SERVED["id"]).update(basis=basis)


def lost(name, value=1, *, total=True, place=True, builds=("new_build",)):
    def change(packet):
        for check in (packet["citation_checks"][build] for build in builds):
            for row in ([check] if total else []) + ([check["by_place"][QA]] if place else []):
                row[name] += value
    return change


BOTH = ("old_build", "new_build")


def one_stored(packet):
    """The new build judged one citation, the old build all of them."""
    check = packet["citation_checks"]["new_build"]
    no_stored({"citation_checks": {"new_build": check}})
    for row in (check, check["by_place"][QA]):
        row.update(stored=1, resolved_current=1)


def of(name, number, **changes):
    """Change one row of a list of the packet."""
    return lambda packet: packet[name][number].update(changes)


def new_check(**changes):
    return lambda packet: packet["citation_checks"]["new_build"].update(changes)


def new_build(**changes):
    return lambda packet: packet["citation_checks"]["new_build"]["build"].update(changes)


def no_stored(packet):
    for check in packet["citation_checks"].values():
        for row in (check, *check["by_place"].values()):
            row.update(stored=0, resolved_current=0, resolved_registered=0)


def swapped(packet):
    checks = packet["citation_checks"]
    checks["old_build"], checks["new_build"] = checks["new_build"], checks["old_build"]


# code, refused case, accepted neighbour; each case is (change of the packet, arguments of `judged`).
REFRESH_CASES = [
    ("manifest_field_unknown", (None, {"new": text_of(NEW_LESSONS, {**READING, "surprise": MARKER})}), (None, {"new": text_of(NEW_LESSONS, {**READING, "source_year": 2025})})),
    ("manifest_field_unknown", (None, {"new": text_of(NEW_LESSONS, READING, {**SERVED, "public_service": False, "surprise": 1})}),
     (None, {"new": text_of(NEW_LESSONS, READING, {**SERVED, "public_service": False})})),
    ("manifest_field_unknown", (None, {"new": text_of(LESSONS, READING, CLIP, span_scheme="span-v9", corpus_version=OTHER_SCHEME)}),
     (None, {"new": text_of(LESSONS, READING, CLIP, generator="synthetic, second")})),
    ("manifest_field_unknown", (None, {"new": text_of(NEW_LESSONS, READING, licence_note=MARKER)}), (None, {"new": text_of(NEW_LESSONS, READING, manifest_status="synthetic, second")})),
    ("manifest_field_unknown", (None, {"old": text_of(LESSONS, READING, CLIP, licence_note=MARKER)}),
     (None, {"old": text_of(LESSONS, READING, CLIP, licence_note=MARKER), "new": text_of(NEW_LESSONS, READING, licence_note=MARKER)})),
    ("manifest_unchanged", (None, {"new": OLD}), (None, {"new": text_of(LESSONS, READING, CLIP, manifest_status="synthetic, second")})),
    ("other_environment", (lambda p: p.update(environment="staging"), {}), (None, {})),
    ("other_environment", (lambda p: p["citation_checks"]["old_build"].update(environment="staging"), {}), (None, {})),
    ("other_environment", (new_check(environment="staging"), {}), (None, {})),
    ("time_in_the_future", (approval(approved_utc="2027-01-11T00:00:01Z"), {}), (approval(approved_utc="2027-01-11T00:00:00Z"), {})),
    ("approved_catalogue_not_reviewed", (None, {**WITH_SERVED, "register": REGISTER_HEAD}), (None, WITH_SERVED)),
    ("rights_reviews_do_not_match_the_changes", (lambda p: p["rights_reviews"].pop(), {}), (None, {})),
    ("rights_reviews_do_not_match_the_changes", (lambda p: p["rights_reviews"].append(dict(p["rights_reviews"][0])), {}), (None, {})),
    ("rights_reviews_do_not_match_the_changes", (lambda p: p["rights_reviews"].append({**p["rights_reviews"][0], "item_id": "synthetic-reading"}), {}), (None, {})),
    ("rights_reviews_do_not_match_the_changes", (lambda p: p["rights_reviews"].clear(), {"new": text_of(LESSONS, READING, {**CLIP, "media": {"duration_s": 2.0}})}),
     (None, {"new": text_of(LESSONS, READING, {**CLIP, "media": {"duration_s": 2.0}})})),
    ("review_of_another_version", (review(version="sha256:" + "1" * 16), {}), (review(version="sha256:" + "4" * 16), {})),
    ("review_of_another_version", (lambda p: p["rights_reviews"][1].update(version="sha256:" + "4" * 16), {}),
     (lambda p: p["rights_reviews"][1].update(version="sha256:" + "3" * 16), {})),
    ("review_decision_differs_from_the_manifest", (review(decision="approved"), {}), (review(decision="own_text"), {})),
    ("review_decision_differs_from_the_manifest", (of("rights_reviews", -1, decision="withdrawn"), {}), (of("rights_reviews", -1, decision="removed"), {})),
    ("review_role", (of("rights_reviews", -1, role="PI"), {}), (of("rights_reviews", -1, role="Content Owner"), {})),
    ("review_role", (review(role="Product Owner"), {}), (review(role="Content Owner"), {})),
    ("review_basis", (review(basis="looks fine to me"), {}), (review(basis="DI-410"), {})),
    ("review_basis", (review(basis="license-register:" + OWN), {}), (review(basis="D-16(b)"), {})),
    ("review_basis", (served_basis("D-02"), WITH_SERVED), (served_basis("license-register:" + SERVED["id"]), WITH_SERVED)),
    ("review_basis", (served_basis("license-register:another"), WITH_SERVED), (None, WITH_SERVED)),
    ("review_basis", (of("rights_reviews", -1, basis="license-register:synthetic-clip"), {}), (of("rights_reviews", -1, basis="PD-264"), {})),
    ("two_approvals_needed", (_third, {}), (None, {})),
    ("same_person_twice", (approval(person=key("preparer")), {}), (approval(person=key("another")), {})),
    ("same_role_twice", (approval(role="Platform Owner"), {}), (approval(role="Content Owner"), {})),
    ("unknown_role", (approval(role="Release Engineer"), {}), (approval(role="Content Owner"), {})),
    ("unknown_role", (lambda p: p["preparer"].update(role="Release Engineer"), {}), (lambda p: p["preparer"].update(role="Content Owner"), {})),
    ("unknown_role", (of("approvals", 1, role="Release Engineer"), {}), (of("approvals", 1, role="Content Owner"), {})),
    ("approver_kind_not_admitted", (of("approvals", 1, kind="model"), {}), (of("approvals", 1, kind="synthetic"), {})),
    ("approver_kind_not_admitted", (approval(kind="model"), {}), (approval(kind="synthetic"), {})),
    ("approver_kind_not_admitted", (lambda p: p["preparer"].update(kind="person"), {}), (None, {})),
    ("approval_of_another_manifest", (approval(manifest_sha256=canonical_sha256(json.loads(OLD))), {}), (approval(manifest_sha256=canonical_sha256(json.loads(NEW))), {})),
    ("approval_of_another_manifest", (of("approvals", 1, manifest_sha256="0" * 64), {}), (None, {})),
    ("approved_before_the_review", (of("approvals", 1, approved_utc="2027-01-10T09:59:59Z"), {}), (of("approvals", 1, approved_utc="2027-01-10T10:00:00Z"), {})),
    ("approved_before_the_review", (of("rights_reviews", -1, reviewed_utc="2027-01-10T11:00:01Z"), {}), (of("rights_reviews", -1, reviewed_utc="2027-01-10T11:00:00Z"), {})),
    ("approved_before_the_review", (approval(approved_utc="2027-01-10T09:59:59Z"), {}), (approval(approved_utc="2027-01-10T10:00:00Z"), {})),
    ("approved_before_the_review", (lambda p: p.update(prepared_utc="2027-01-10T11:00:01Z"), {}), (lambda p: p.update(prepared_utc="2027-01-10T11:00:00Z"), {})),
    ("citation_checks_of_different_exports", (lambda p: p["citation_checks"]["old_build"].update(export_sha256="7" * 64), {}), (both_checks(export_sha256="7" * 64), {})),
    ("citation_checks_of_different_exports", (lambda p: p["citation_checks"]["old_build"].update(exported_utc="2027-01-10T07:00:00Z"), {}),
     (both_checks(exported_utc="2027-01-10T07:00:00Z"), {})),
    ("citation_check_of_another_build", (swapped, {}), (None, {})),
    ("citation_check_of_another_build", (lambda p: p["citation_checks"]["new_build"]["build"].update(corpus_version="corpus-" + "0" * 16), {}), (None, {})),
    # A change of the licence only keeps corpus_version, so the hash alone tells the two builds apart.
    ("citation_check_of_another_build", (new_build(manifest_sha256="0" * 64), {}), (None, {})),
    ("citation_export_too_old", (both_checks(exported_utc="2027-01-03T10:59:59Z"), {}), (both_checks(exported_utc="2027-01-03T11:00:00Z"), {})),
    ("citation_export_too_old", (both_checks(exported_utc="2027-01-10T11:00:01Z"), {}), (both_checks(exported_utc="2027-01-10T11:00:00Z"), {})),
    ("stored_citation_not_resolvable", (lost("unresolved"), {}), (lost("legacy_unresolved", builds=BOTH), {})),
    ("stored_citation_not_resolvable", (lost("unresolved", builds=("old_build",)), {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("original_version_missing"), {}), (lost("withheld"), {})),
    ("stored_citation_not_resolvable", (lost("unreadable"), {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("unresolved", place=False), {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("unresolved", total=False), {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("stored"), {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("legacy_unresolved", place=False), {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("legacy_unresolved"), {}), (None, {})),
    ("stored_citation_not_resolvable", (one_stored, {}), (None, {})),
    ("stored_citation_not_resolvable", (lost("withheld", 3), {}), (lost("withheld", 2), {})),
    *(("citation_check_of_another_build", (new_build(spans=number), {}), (new_build(spans=4), {})) for number in (1, 3, 5, 99999)),
    *(("citation_check_of_another_build", (lambda p, number=number: p["citation_checks"]["old_build"]["build"].update(spans=number), {}), (None, {}))
      for number in (1, 2, 4, 99999)),
    ("stored_citation_not_resolvable", (lambda p: p["citation_checks"]["old_build"].update(problems=["unresolved"]), {}), (None, {})),
    ("stored_citation_not_resolvable", (no_stored, {}), (None, {})),
]


@pytest.mark.parametrize("code,refused,accepted", REFRESH_CASES, ids=[f"{number}-{case[0]}" for number, case in enumerate(REFRESH_CASES)])
def test_each_refresh_code_has_a_refused_case_and_an_accepted_neighbour(code, refused, accepted):
    assert judged(refused[0], **refused[1]) == [code] and judged(accepted[0], **accepted[1]) == []


@pytest.mark.parametrize("change,codes", [
    (lambda p, when: p.update(prepared_utc=when), ["time_in_the_future", "approved_before_the_review"]),
    (lambda p, when: p["rights_reviews"][-1].update(reviewed_utc=when), ["time_in_the_future", "approved_before_the_review"]),
    (lambda p, when: p["approvals"][1].update(approved_utc=when), ["time_in_the_future"]),
    (lambda p, when: both_checks(exported_utc=when)(p), ["time_in_the_future", "citation_export_too_old"])], ids=["prepared", "reviewed", "approved", "exported"])
def test_each_time_of_the_packet_is_compared_with_the_clock(change, codes):
    def at_the_clock(packet):
        packet["prepared_utc"] = "2027-01-11T00:00:00Z"
        for row, name in (*((row, "reviewed_utc") for row in packet["rights_reviews"]), *((row, "approved_utc") for row in packet["approvals"])):
            row[name] = "2027-01-11T00:00:00Z"
        both_checks(exported_utc="2027-01-11T00:00:00Z")(packet)

    def one_second_later(packet):
        at_the_clock(packet)
        change(packet, "2027-01-11T00:00:01Z")

    assert judged(at_the_clock) == [] and judged(one_second_later) == codes


def test_the_record_command_uses_the_clock_of_the_process(tmp_path, capsysbinary, monkeypatch):
    paths = tmp_path / "from.json", tmp_path / "to.json"
    paths[0].write_bytes(OLD)
    paths[1].write_bytes(NEW)
    (tmp_path / "register.csv").write_bytes(REGISTER_HEAD.encode())
    monkeypatch.setattr(refresh, "REGISTER", tmp_path / "register.csv")
    packet = evidence(OLD, NEW)
    packet["approvals"][1]["approved_utc"] = "2027-01-11T00:00:01Z"
    arguments = ("--record", "--environment", "development", "--from-manifest", paths[0], "--to-manifest", paths[1])
    code, result = run(refresh, capsysbinary, *arguments, stdin=json.dumps(packet).encode())
    assert (code, result["problems"]) == (1, ["time_in_the_future"])
    monkeypatch.setattr(phase12_packet, "now", lambda: datetime(2027, 1, 11, 0, 0, 1, tzinfo=UTC))
    assert run(refresh, capsysbinary, *arguments, stdin=json.dumps(packet).encode())[0] == 0


def test_a_manifest_that_governance_refuses_ends_the_plan_and_the_record():
    edited = json.loads(NEW)
    edited["items"][-1]["public_service"] = True   # without a new corpus_version, as after an edit by hand
    for old, new in ((OLD, dumps_manifest(edited).encode()), (b"\xef\xbb\xbf" + OLD, NEW), (OLD, b'{"schema_version": "3.0"}')):
        assert refresh.plan(old, new) == (1, {"report": "qcai-corpus-refresh-plan", "format_version": 1, "state": "refused", "problems": ["manifest_refused"]})
        code, result = refresh.record(old, new, REGISTER_HEAD.encode(), evidence(OLD, NEW), environment="development", now=NOW)
        assert (code, result["problems"]) == (1, ["manifest_refused"])
    assert refresh.plan(OLD, NEW)[0] == 0


def test_the_plan_refuses_an_unknown_field_and_an_unchanged_manifest_without_naming_a_field():
    head = {"report": "qcai-corpus-refresh-plan", "format_version": 1, "state": "refused"}
    assert refresh.plan(OLD, OLD) == (1, {**head, "problems": ["manifest_unchanged"]})
    assert refresh.plan(OLD, text_of(NEW_LESSONS, {**READING, "surprise": 1})) == (1, {**head, "problems": ["manifest_field_unknown"]})
    assert refresh.plan(OLD, text_of(NEW_LESSONS, READING, licence_note=MARKER)) == (1, {**head, "problems": ["manifest_field_unknown"]})
    # Only the two free fields and the order of the items leave `changed` empty.
    turned = {**json.loads(OLD), "items": json.loads(OLD)["items"][::-1]}
    for new in (text_of(LESSONS, READING, CLIP, generator="synthetic, second"), text_of(LESSONS, READING, CLIP, manifest_status="synthetic, second"), dumps_manifest(turned).encode()):
        code, plan = refresh.plan(OLD, new)
        assert code == 0 and plan["changed"] == [] and plan["from"]["manifest_sha256"] != plan["to"]["manifest_sha256"]


def test_several_codes_stand_in_the_order_of_the_docstring():
    def change(packet):
        packet["approvals"].pop()
        packet["rights_reviews"].clear()
        lost("unresolved")(packet)

    assert judged(change) == ["rights_reviews_do_not_match_the_changes", "two_approvals_needed", "stored_citation_not_resolvable"]
    found = [refresh.__doc__.index("  " + code + " ") for code in REFRESH_CODES]
    assert found == sorted(found)


# -------------------------------------------------------------------------------------------- the citation codes


def small_export(records, *, claims=True) -> dict:
    """An export with one citation of each record, whose rows are registered."""
    rows = [{"span_id": row.span_id, "scheme": row.scheme, "item_id": row.item_id, "item_version": row.item_version, "item_kind": row.item_kind, "plane": "public",
             "section_ordinal": row.section_ordinal, "char_start": row.start, "char_end": row.end, "content_hash": row.content_hash,
             "corpus_version_first_seen": "corpus-old"} for row in records]
    cited = [{"place": QA, **{name: row[name] for name in ("span_id", "item_id", "item_version", "content_hash")}, "count": 1} for row in rows]
    claim = [{"place": CLAIMS, "span_id": row["span_id"], "item_id": None, "item_version": None, "content_hash": None, "count": 1} for row in rows if claims]
    return {"report": "qcai-citation-span-export", "format_version": 1, "environment": "development", "exported_utc": "2027-01-10T08:00:00Z", "citations": cited + claim,
            "not_checked": {place: {"legacy_unresolved": 0, "unreadable": 0} for place in (QA, TURNS, CLAIMS)}, "registered_spans": rows}


def _unregister(export):
    export["registered_spans"].clear()


def _other_text(export):
    export["citations"][0]["content_hash"] = "0" * 64


def _other_version(export):
    export["citations"][0]["item_version"] = "sha256:" + "0" * 16


@pytest.mark.parametrize("code,old_span,refused,accepted", [
    ("time_in_the_future", False, lambda e: e.update(exported_utc="2027-01-11T00:00:01Z"), lambda e: e.update(exported_utc="2027-01-11T00:00:00Z")),
    ("unresolved", True, _unregister, lambda e: None),
    ("unresolved", False, _other_text, _unregister),
    ("original_version_missing", False, _other_version, _unregister),
    ("unreadable", False, lambda e: e["not_checked"][TURNS].update(unreadable=1), lambda e: e["not_checked"][TURNS].update(legacy_unresolved=1)),
    ("no_stored_citation", False, lambda e: e["citations"].clear(), lambda e: e["citations"].pop()),
], ids=["future", "row-lost", "other-text", "other-version", "unreadable", "none-stored"])
def test_each_citation_code_has_a_refused_case_and_an_accepted_neighbour(releases, tmp_path, capsysbinary, code, old_span, refused, accepted):
    new = {row.span_id for row in releases.new_spans}
    record = next(row for row in releases.old_spans if row.span_id not in new) if old_span else releases.new_spans[0]
    with checkout(tmp_path, releases.new, releases.new_manifest):
        for change, expected in ((refused, (1, [code])), (accepted, (0, []))):
            export = small_export([record])
            change(export)
            exit_code, result = check(capsysbinary, export)
            assert (exit_code, result["problems"]) == expected


def test_a_checkout_that_is_not_the_build_of_its_manifest_is_reported(releases, tmp_path, capsysbinary):
    export = small_export(releases.old_spans[:1])
    with checkout(tmp_path, releases.old, releases.new_manifest):
        code, result = check(capsysbinary, export)
        assert (code, result["problems"], result["stored"]) == (1, ["build_differs_from_its_manifest"], 2)
    # The same spans under another version of the item are another build too.
    renamed = copy.deepcopy(releases.old)
    renamed[0]["slug"] += "-renamed"
    with checkout(tmp_path, renamed, releases.old_manifest):
        assert check(capsysbinary, small_export(releases.old_spans[:1]))[1]["problems"] == ["build_differs_from_its_manifest"]
    with checkout(tmp_path, releases.old, releases.old_manifest):
        assert check(capsysbinary, export)[0] == 0


def test_each_item_of_the_build_is_compared_by_version_span_count_and_span_set(releases, tmp_path, capsysbinary):
    document = source_asset_id(SMALL_DOCUMENT, "document")
    export = small_export(releases.old_spans[:1])

    def problems(changes):
        with checkout(tmp_path, releases.old, manifest_of(releases.old, **changes)):
            return check(capsysbinary, export)[1]["problems"]

    spans = {row["id"]: row["spans"] for row in json.loads(manifest_of(releases.old))["items"]}
    # The version agrees in each case. The document is served, so its spans belong to the build.
    for item_id, served in ((OWN, {}), (document, {"public_service": True})):
        assert problems({item_id: served}) == []
        assert problems({item_id: {**served, "spans": {**spans[item_id], "set_sha256": "0" * 64}}}) == ["build_differs_from_its_manifest"]
        assert problems({item_id: {**served, "spans": {**spans[item_id], "count": spans[item_id]["count"] + 1}}}) == ["build_differs_from_its_manifest"]


def test_equal_citations_are_added_with_their_count(releases, tmp_path, capsysbinary):
    document = source_asset_id(SMALL_DOCUMENT, "document")
    with checkout(tmp_path, releases.old, manifest_of(releases.old, **{document: {"public_service": True}})):
        cited = next(row for row in built_spans() if row.item_id == document)
    names = ("stored", "resolved_current", "resolved_registered", "withheld", "unresolved", "original_version_missing")
    with checkout(tmp_path, releases.old, releases.old_manifest):
        for record, change, expected in ((cited, None, (5, 0, 5, 5, 0, 0)), (releases.old_spans[0], _other_text, (5, 2, 0, 0, 3, 0)),
                                         (releases.old_spans[0], _other_version, (5, 5, 0, 0, 0, 3))):
            export = small_export([record])
            for row, count in zip(export["citations"], (3, 2), strict=True):
                row["count"] = count
            if change is not None:
                change(export)
            result = check(capsysbinary, export)[1]
            assert tuple(result[name] for name in names) == expected


def test_withheld_counts_a_document_that_the_build_does_not_serve_and_never_the_own_text(releases, tmp_path, capsysbinary, monkeypatch):
    document = source_asset_id(SMALL_DOCUMENT, "document")
    served = manifest_of(releases.old, **{document: {"public_service": True}})
    with checkout(tmp_path, releases.old, served):
        cited = next(row for row in built_spans() if row.item_id == document)
        export = small_export([releases.old_spans[0], cited])
        code, result = check(capsysbinary, export)
        assert (code, result["stored"], result["resolved_current"], result["withheld"]) == (0, 4, 4, 0)
        listed = ({"item_id": document, "sha256": "0" * 64, "basis": "D-02", "withdrawn_on": "2027-01-01"},)
        with monkeypatch.context() as patch:
            patch.setattr(corpus_governance, "current_withdrawals", lambda: listed)
            assert check(capsysbinary, export)[1]["withheld"] == 2
    with checkout(tmp_path, releases.old, releases.old_manifest):
        code, result = check(capsysbinary, export)
        assert (code, result["resolved_current"], result["resolved_registered"], result["withheld"], result["problems"]) == (0, 2, 2, 2, [])
    # On the private plane the application resolves it no more.
    with checkout(tmp_path, releases.old, manifest_of(releases.old, **{document: {"plane": "private"}})):
        code, result = check(capsysbinary, export)
        assert (code, result["unresolved"], result["withheld"], result["problems"]) == (1, 2, 0, ["unresolved"])


@pytest.mark.parametrize("environment", ["development", "staging", "preview", "production"])
def test_the_citation_check_refuses_no_environment_but_an_export_of_another_one(releases, tmp_path, capsysbinary, environment):
    export = {**small_export(releases.old_spans[:1]), "environment": environment}
    with checkout(tmp_path, releases.old, releases.old_manifest):
        code, result = check(capsysbinary, export, environment)
        assert (code, result["environment"], result["export_sha256"]) == (0, environment, canonical_sha256(export))
        other = "staging" if environment != "staging" else "production"
        assert check(capsysbinary, export, other) == (2, {"report": "qcai-citation-resolution", "format_version": 1, "environment": other, "state": "refused",
                                                          "problems": ["input: export.environment"]})


# ------------------------------------------------------------------------------------------------- unreadable input


@pytest.mark.parametrize("change,place", [
    (lambda e: e.pop("not_checked"), "export.not_checked"), (lambda e: e.update(marker=1), "export"), (lambda e: e.update(format_version=True), "export.format_version"),
    (lambda e: e.update(exported_utc="2027-02-30T00:00:00Z"), "export.exported_utc"), (lambda e: e["citations"][0].update(place="marker"), "export.citations.place"),
    (lambda e: e["citations"][0].update(count=0), "export.citations.count"), (lambda e: e["citations"][0].update(count=True), "export.citations.count"),
    (lambda e: e["citations"][0].update(content_hash=None), "export.citations.content_hash"), (lambda e: e["citations"][-1].update(item_id=OWN), "export.citations.item_id"),
    (lambda e: e["citations"][0].update(span_id="marker"), "export.citations.span_id"), (lambda e: e["not_checked"].pop(QA), "export.not_checked." + QA),
    (lambda e: e["not_checked"][QA].update(unreadable=-1), f"export.not_checked.{QA}.unreadable"),
    (lambda e: e["registered_spans"][0].update(plane="private"), "export.registered_spans.plane"),
    (lambda e: e["registered_spans"][0].update(char_end=2**31), "export.registered_spans.char_end"),
    (lambda e: e["registered_spans"].append(e["registered_spans"][0]), "export.registered_spans.item_version")])
def test_an_unreadable_export_is_named_by_its_part_and_field(releases, capsysbinary, change, place):
    export = small_export(releases.old_spans[:1])
    change(export)
    code, result = check(capsysbinary, export)
    assert (code, result["state"], result["problems"]) == (2, "refused", [f"input: {place}"]) and "marker" not in json.dumps(result)


@pytest.mark.parametrize("change,place", [
    (lambda p: p.pop("preparer"), "packet.preparer"), (lambda p: p["preparer"].update(person="marker"), "packet.preparer.person"),
    (lambda p: p["preparer"].update(name="marker"), "packet.preparer"), (lambda p: p["approvals"][0].update(person="p-" + "A" * 32), "packet.approvals.person"),
    (lambda p: p["approvals"][0].update(approved_utc="2027-01-10T11:00:00+00:00"), "packet.approvals.approved_utc"),
    (lambda p: p["approvals"][0].update(manifest_sha256="marker"), "packet.approvals.manifest_sha256"), (lambda p: p.update(approvals={}), "packet.approvals"),
    (lambda p: p["rights_reviews"][0].update(basis=7), "packet.rights_reviews.basis"), (lambda p: p["rights_reviews"][0].pop("role"), "packet.rights_reviews.role"),
    (lambda p: p.update(prepared_utc="2027-01-10"), "packet.prepared_utc"), (lambda p: p.update(environment="marker"), "packet.environment"),
    (lambda p: p["citation_checks"].pop("new_build"), "packet.citation_checks.new_build"),
    (lambda p: p["citation_checks"]["new_build"].pop("unresolved"), "packet.citation_checks.new_build.unresolved"),
    (lambda p: p["citation_checks"]["new_build"].update(not_covered=[]), "packet.citation_checks.new_build.not_covered"),
    (lambda p: p["citation_checks"]["new_build"]["by_place"][QA].update(stored=1.0), f"packet.citation_checks.new_build.by_place.{QA}.stored"),
    (lambda p: p["citation_checks"]["new_build"].update(problems=["marker text"]), "packet.citation_checks.new_build.problems")])
def test_an_unreadable_packet_is_named_by_its_part_and_field(change, place):
    packet = evidence(OLD, NEW)
    change(packet)
    with pytest.raises(phase12_packet.Unreadable) as error:
        refresh.record(OLD, NEW, REGISTER_HEAD.encode(), packet, environment="development", now=NOW)
    assert error.value.place == place


@pytest.mark.parametrize("data,place", [
    (b"", "from_manifest"), (b"{" * 100_000, "from_manifest"), (b'{"schema_version": NaN}', "from_manifest"), (OLD.replace(b'"bound"', b'"kind": "x", "kind"', 1), "from_manifest"),
    (json.dumps({"schema_version": "1.0", "items": []}).encode(), "from_manifest.schema_version"),
    (text_of({**LESSONS, "spans": {"count": MARKER}}, READING), "from_manifest.items.spans.count"), (text_of(LESSONS, {**READING, "asset_paths": 5}), "from_manifest"),
    (OLD.replace(b'"synthetic"', b'"\\ud800"', 1), "from_manifest")], ids=["empty", "deep", "nan", "key-twice", "schema-1", "spans", "type", "surrogate"])
def test_an_unreadable_manifest_is_named_by_its_part(tmp_path, capsysbinary, data, place):
    paths = tmp_path / "from.json", tmp_path / "to.json"
    paths[0].write_bytes(data)
    paths[1].write_bytes(NEW)
    code, result = run(refresh, capsysbinary, "--plan", "--from-manifest", paths[0], "--to-manifest", paths[1])
    assert (code, result) == (2, {"report": "qcai-corpus-refresh-plan", "format_version": 1, "state": "refused", "problems": [f"input: {place}"]})
    assert run(refresh, capsysbinary, "--plan", "--from-manifest", tmp_path / "absent.json", "--to-manifest", paths[1])[1]["problems"] == ["input: from_manifest"]


def test_the_register_is_read_as_the_application_reads_it_and_a_broken_one_is_unreadable(tmp_path, capsysbinary, monkeypatch):
    path = ROOT / "corpus/license-register.csv"
    assert refresh.REGISTER == path and refresh.read_register(path.read_bytes()) == load_license_register(path)
    raw = REGISTER_HEAD.encode()
    packet = evidence(OLD, NEW)
    unix, windows = (refresh.record(OLD, NEW, data, packet, environment="development", now=NOW)[1]["register_sha256"] for data in (raw, raw.replace(b"\n", b"\r\n")))
    assert unix == windows == hashlib.sha256(raw).hexdigest()
    paths = tmp_path / "from.json", tmp_path / "to.json"
    paths[0].write_bytes(OLD)
    paths[1].write_bytes(NEW)
    arguments = ("--record", "--environment", "development", "--from-manifest", paths[0], "--to-manifest", paths[1])
    monkeypatch.setattr(refresh, "REGISTER", tmp_path / "register.csv")
    for data in (None, b"", b"\xff", b"\xef\xbb\xbf" + raw, raw.replace(b"reviewed_by", b"another"), raw + b"one,two\n", raw + b'"open\n', raw.replace(b"notes", b"version")):
        if data is not None:
            (tmp_path / "register.csv").write_bytes(data)
        assert run(refresh, capsysbinary, *arguments, stdin=json.dumps(packet).encode()) == (2, {
            "report": "qcai-corpus-refresh", "format_version": 1, "environment": "development", "state": "refused", "problems": ["input: register"]})
    (tmp_path / "register.csv").write_bytes(raw)
    assert run(refresh, capsysbinary, *arguments, stdin=json.dumps(packet).encode())[0] == 0


@pytest.mark.parametrize("name", ["CONFIG_PACKAGE_PATH", "config_package_path", "Config_Package_Path"])
@pytest.mark.parametrize("mode", ["--plan", "--record", "--check", "--write"])
def test_a_named_package_path_stops_every_mode(tmp_path, capsysbinary, monkeypatch, mode, name):
    files = [] if mode in ("--check", "--write") else ["--from-manifest", tmp_path / "a", "--to-manifest", tmp_path / "b"]
    monkeypatch.setattr(os, "environ", {**os.environ, name: ""})
    code, result = run(refresh, capsysbinary, mode, *files, *(["--environment", "development"] if mode == "--record" else []))
    assert (code, result["problems"]) == (2, ["input: environment.CONFIG_PACKAGE_PATH"])


def test_a_variable_that_the_settings_refuse_is_unreadable_input(capsysbinary, releases, monkeypatch):
    monkeypatch.setenv("V1_PIPELINE", "marker")
    assert run(refresh, capsysbinary, "--check")[1]["problems"] == ["input: environment"]
    code, result = check(capsysbinary, small_export(releases.old_spans[:1]))
    assert (code, result["problems"]) == (2, ["input: environment"])


@pytest.mark.parametrize("name,value", [("ROLLOUT_REFRESH", "on"), ("ROLLOUT_AUDIT", "on"), ("ROLLOUT_SMOKE", "on"), ("ROLLOUT_COHORT", "on"),
                                        ("ROLLOUT_CONTROLLER", "plan"), ("rollout_refresh", "on"), ("ROLLOUT_CONTROLLER", "marker")])
def test_a_rollout_variable_changes_no_answer_and_stays_in_place(capsysbinary, releases, tmp_path, monkeypatch, name, value):
    paths = tmp_path / "from.json", tmp_path / "to.json"
    paths[0].write_bytes(OLD)
    paths[1].write_bytes(NEW)
    export = small_export(releases.old_spans[:1])

    def answers():
        with checkout(tmp_path, releases.old, releases.old_manifest):
            return [run(refresh, capsysbinary, "--check"), run(refresh, capsysbinary, "--plan", "--from-manifest", paths[0], "--to-manifest", paths[1]), check(capsysbinary, export)]

    expected = answers()
    assert [code for code, _ in expected] == [0, 0, 0]
    # A dictionary keeps the letter case on Windows too.
    environment = {**os.environ, name: value}
    monkeypatch.setattr(os, "environ", environment)
    assert answers() == expected and environment[name] == value


@pytest.mark.parametrize("command,arguments", [
    (refresh, []), (refresh, ["--plan"]), (refresh, ["--plan", "--check"]), (refresh, ["--check", "--environment", "development"]),
    (refresh, ["--check", "--from-manifest", "a"]), (refresh, ["--plan", "--from-manifest", "a"]), (refresh, ["--record", "--from-manifest", "a", "--to-manifest", "b"]),
    (refresh, ["--plan", "--from-manifest", "a", "--from-manifest", "a", "--to-manifest", "b"]), (refresh, ["--plan", "--from", "a", "--to-manifest", "b"]),
    (citations, []), (citations, ["--environment", "marker"]), (citations, ["--env", "development"]),
    (citations, ["--environment", "development", "--environment", "development"])])
def test_wrong_arguments_end_with_code_2_and_no_object(command, arguments, capsys):
    with pytest.raises(SystemExit) as stop:
        command.main(arguments)
    assert stop.value.code == 2 and capsys.readouterr().out == ""


# --------------------------------------------------------------------------------------------- the committed sample


VALID = {"report": "qcai-corpus-refresh-sample", "format_version": 1, "state": "valid", "problems": []}


def refused(text: str) -> dict:
    return {**VALID, "state": "refused", "problems": [text]}


def test_the_committed_sample_is_what_its_inputs_give_and_a_change_is_found(tmp_path, capsysbinary, monkeypatch):
    raw = SAMPLE.read_bytes()
    assert refresh.SAMPLE_FILE == SAMPLE and run(refresh, capsysbinary, "--check") == (0, VALID)
    sample = json.loads(raw)
    assert list(sample) == ["report", "format_version", "now_utc", "inputs", "expected"] and list(sample["expected"]) == ["plan", "record"]
    copy_ = tmp_path / SAMPLE.name
    monkeypatch.setattr(refresh, "SAMPLE_FILE", copy_)
    fewer = json.loads(raw)
    fewer["inputs"]["packet"]["approvals"].pop()
    for data in (raw[:-1], raw.replace(b"\n", b"\r\n"), raw.replace(b'"state": "valid"', b'"state": "refused"'), phase12_packet.dump(fewer)):
        copy_.write_bytes(data)
        assert run(refresh, capsysbinary, "--check") == (1, refused("refused: corpus_refresh_v1.json differs from its sources"))
    copy_.write_bytes(raw)
    assert run(refresh, capsysbinary, "--check") == (0, VALID)
    copy_.unlink()
    assert run(refresh, capsysbinary, "--check") == (2, refused("input: sample"))


def test_write_makes_the_sample_once_and_only_a_valid_one(tmp_path, capsysbinary, monkeypatch):
    raw = SAMPLE.read_bytes()
    source = json.loads(raw)
    del source["expected"]
    target = tmp_path / SAMPLE.name
    monkeypatch.setattr(refresh, "SAMPLE_FILE", target)
    broken = copy.deepcopy(source)
    broken["inputs"]["packet"]["approvals"].pop()
    assert run(refresh, capsysbinary, "--write", stdin=json.dumps(broken).encode()) == (1, refused("two_approvals_needed"))
    assert run(refresh, capsysbinary, "--write", stdin=raw) == (2, refused("input: sample")) and not target.exists()
    assert run(refresh, capsysbinary, "--write", stdin=json.dumps(source).encode()) == (0, VALID) and target.read_bytes() == raw
    target.write_bytes(b"kept")
    assert run(refresh, capsysbinary, "--write", stdin=json.dumps(source).encode()) == (1, refused("refused: corpus_refresh_v1.json exists"))
    assert target.read_bytes() == b"kept"


def test_the_record_holds_a_digest_of_each_person_and_no_key():
    assert refresh.person_digest("de28dd134ef3756f5b5be3154bfb685cbafb24722cfcb53adfb9b3498a43a60a", "p-fcfd1b47cb790c32f83f67faabfa806d") == (
        "eba1eae39e94b529e485e910e369788ab3381af0f077844a98ef3fe5aad84bea")
    sample = json.loads(SAMPLE.read_bytes())
    record, packet = sample["expected"]["record"], sample["inputs"]["packet"]
    people = [packet["preparer"], *packet["approvals"]]
    assert [row["person_digest"] for row in (record["preparer"], *record["approvals"])] == [
        refresh.person_digest(record["to"]["manifest_sha256"], row["person"]) for row in people]
    assert not any(row["person"] in json.dumps(sample["expected"]) for row in people)


# --------------------------------------------------------------------------------------------- the programs themselves


def _tree(name: str) -> ast.Module:
    return ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,codes", [("corpus_refresh.py", REFRESH_CODES), ("check_citations_resolvable.py", CITATION_CODES)])
def test_each_code_stands_once_in_the_code_and_in_the_docstring(name, codes):
    tree = _tree(name)
    documented = ast.get_docstring(tree)
    first = tree.body.pop(0)
    assert isinstance(first, ast.Expr)
    words = Counter(node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str))
    assert {code: words[code] for code in codes} == dict.fromkeys(codes, 1)
    listed = documented.split("Codes in `problems`")[1].splitlines()
    assert [line.split()[0] for line in listed if line.startswith("  ") and "_" in line.split()[0] or line.startswith(("  unresolved ", "  unreadable "))] == codes
    if name == "corpus_refresh.py":
        assert {case[0] for case in REFRESH_CASES} | {"manifest_refused", "outside_development_d18_d02"} == set(codes)
        assert "refused: corpus_refresh_v1.json differs from its sources" in documented and "refused: corpus_refresh_v1.json exists" in documented


@pytest.mark.parametrize("name", NAMES)
def test_the_programs_import_no_process_network_or_http_module(name):
    source = (SCRIPTS / name).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add("." * node.level + (node.module or ""))
    outside = {module.partition(".")[0] for module in imported} - {"", "app"}
    assert outside <= {"__future__", "argparse", "collections", "contextlib", "csv", "datetime", "hashlib", "io", "os", "pathlib", "pydantic", "re", "sqlalchemy", "sys", "types",
                       "typing", "phase12_harness_db", "phase12_packet", "rollback_by_digest", "check_citations_resolvable"}
    assert imported_process_uses(name, source, None, SCRIPTS / name) == []
    # No rollout setting is named; the prefix alone stands where the variables are hidden.
    assert re.findall(r"ROLLOUT_\w+", source.upper()) == []


def _environment(tmp_path: Path, **changes) -> dict[str, str]:
    environment = {name: value for name, value in os.environ.items() if name not in ("DATABASE_URL", "TEST_DATABASE_URL")}
    return {**environment, "TMP": str(tmp_path), "TEMP": str(tmp_path), "TMPDIR": str(tmp_path), **changes}


def _program(name: str) -> list[str]:
    return ["--check"] if name == "corpus_refresh.py" else ["--environment", "development"]


def _own_export() -> dict:
    """An export that this checkout's build resolves; from a time that is past for the real clock too."""
    return {**small_export(built_spans()[:1]), "exported_utc": "2026-12-01T00:00:00Z"}


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("mode", ["unset", "memory", "scratch", "test-only", "repository", "test-repository"])
def test_each_program_selects_its_database_before_the_first_app_import_and_connects_nowhere(tmp_path, name, mode):
    code = dedent("""
        import os, runpy, sys
        path, expected, tests = sys.argv[1:4]
        seen = []
        class CheckBeforeImport:
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "app" or fullname.startswith("app."):
                    assert expected != "refuse", "application import reached for a refused database"
                    assert os.environ.get("DATABASE_URL") == os.environ.get("TEST_DATABASE_URL") == expected
                    seen.append(fullname)
        sys.path.insert(0, tests)
        import network_guard
        network_guard.install()
        sys.path.remove(tests)
        sys.meta_path.insert(0, CheckBeforeImport())
        sys.argv = [path] + sys.argv[4:]
        try:
            runpy.run_path(path, run_name="__main__")
        except SystemExit as stop:
            assert (stop.code, bool(seen)) == ((2, False) if expected == "refuse" else (0, True)), (stop.code, seen[:1])
        else:
            raise AssertionError("the program did not finish through its entry point")
        assert network_guard.take_blocked() == []
    """)
    memory, scratch = "sqlite:///:memory:", "sqlite:///" + (tmp_path / "disposable.db").as_posix()
    # A linked worktree inside the permitted temporary folder stands for the checkout.
    repository = tmp_path / "worktree"
    repository.mkdir()
    (repository / ".git").write_text("gitdir: fixture\n", encoding="utf-8")
    forbidden = "sqlite:///" + (repository / "data.db").as_posix()
    urls, expected = {"unset": ({}, memory), "memory": ({"DATABASE_URL": memory}, memory), "scratch": ({"DATABASE_URL": scratch}, scratch),
                      "test-only": ({"TEST_DATABASE_URL": scratch}, scratch), "repository": ({"DATABASE_URL": forbidden, "TEST_DATABASE_URL": memory}, "refuse"),
                      "test-repository": ({"DATABASE_URL": memory, "TEST_DATABASE_URL": forbidden}, "refuse")}[mode]
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(SCRIPTS / name), expected, str(ROOT / "apps/api/tests"), *_program(name)], cwd=tmp_path,
                            env=_environment(tmp_path, **urls), input=json.dumps(_own_export()).encode(), capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr[-900:]
    assert not (repository / "data.db").exists() and not (tmp_path / "disposable.db").exists()


@pytest.mark.parametrize("name", NAMES)
def test_an_active_rollout_variable_does_not_stop_a_program(tmp_path, name):
    result = subprocess.run([sys.executable, "-B", str(SCRIPTS / name), *_program(name)], cwd=tmp_path, input=json.dumps(_own_export()).encode(), capture_output=True, timeout=90,
                            env=_environment(tmp_path, ROLLOUT_REFRESH="on", ROLLOUT_AUDIT="on", ROLLOUT_SMOKE="on", ROLLOUT_CONTROLLER="plan"))
    assert result.returncode == 0 and json.loads(result.stdout)["problems"] == []


@pytest.mark.parametrize("data,code,problem", [
    (None, 0, None), ("mark", 0, None), (b'{"report": "caf\xe9 marker"}', 2, "input: export"), ('{"marker é λ": 1}'.encode(), 2, "input: export.report"),
    (b'{"report": 1, "report": 1}', 2, "input: export"), (b'{"report": Infinity}', 2, "input: export"), (b"[" * 200_000, 2, "input: export"), (b"", 2, "input: export")],
    ids=["plain", "byte-order-mark", "latin-1", "other-letters", "key-twice", "infinity", "deep", "empty"])
def test_hostile_bytes_through_a_real_pipe_give_one_object_and_no_echo(tmp_path, data, code, problem):
    whole = json.dumps(_own_export()).encode()
    data = whole if data is None else b"\xef\xbb\xbf" + whole if data == "mark" else data
    result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "check_citations_resolvable.py"), "--environment", "development"], cwd=tmp_path,
                            env=_environment(tmp_path, PYTHONIOENCODING="cp1252"), input=data, capture_output=True, timeout=90)
    assert result.returncode == code and b"arker" not in result.stdout + result.stderr and b"Traceback" not in result.stderr
    assert json.loads(result.stdout)["problems"] == ([problem] if problem else [])


@pytest.mark.parametrize("name", NAMES)
def test_a_closed_output_is_never_exit_0(tmp_path, name):
    process = subprocess.Popen([sys.executable, "-B", str(SCRIPTS / name), *_program(name)], cwd=tmp_path, env=_environment(tmp_path), stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process.stdout.close()
    process.stdin.write(json.dumps(_own_export()).encode())
    process.stdin.close()
    error = process.stderr.read()
    process.stderr.close()
    assert process.wait(timeout=90) == 2 and b"Traceback" not in error


def test_the_codes_and_fixed_texts_stand_in_the_specification_and_the_runbook():
    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    part = spec.split("\n#### W12-13 corpus refresh and stored citations\n", 1)[1].split("\n## ", 1)[0]
    listed = re.findall(r"^\| `([a-z0-9_]+)` \| ", part, re.MULTILINE)
    assert listed == [*REFRESH_CODES, *CITATION_CODES]
    steps = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    steps = steps.split("\n### Corpus refresh and stored citations (W12-13, PD-263)\n", 1)[1].split("\n### ", 1)[0]
    assert "refused: corpus_refresh_v1.json differs from its sources" in part and "refused: corpus_refresh_v1.json exists" in part
    remedies = [code for row in re.findall(r"^\| (`[a-z].*?`) \| \S", steps, re.MULTILINE) for code in re.findall(r"`([a-z0-9_]+)`", row)]
    assert remedies == [*REFRESH_CODES, *(code for code in CITATION_CODES if code != "time_in_the_future")]
    for text in ("refused: corpus_refresh_v1.json differs from its sources", "refused: corpus_refresh_v1.json exists", "`input: environment.CONFIG_PACKAGE_PATH`"):
        assert text in steps


def test_resolved_citations_need_a_build_with_spans():
    check = resolution({"manifest_sha256": "0" * 64, "corpus_version": "corpus-" + "0" * 16}, 1)
    assert not refresh._not_resolvable(check)
    check["build"]["spans"] = 0
    assert refresh._not_resolvable(check)
