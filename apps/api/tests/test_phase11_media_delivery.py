"""Phase 11 slice 11-D: media delivery, withdrawals and the media store (design E14, E14e, E15; PD-116, PD-117;
SC-11D-6, SC-11D-24, SC-11D-28). Mechanism only: no test here is evidence for AC-11-5 or plan H.

C3: the committed withdrawals list and its one parser, app.core.withdrawals (standard library only), read from a
code-relative path and refused on any shape but PD-116's.
C4 (PD-117; SC-11D-4, SC-11D-9, SC-11D-20, SC-11D-23): the list is read once per process and applied by the registry's
is_servable_asset, the media store and validate_corpus.py --check-public-assets. A withdrawn item is the "not approved"
404 in every mode and leaves the catalogue; approved_items, the index inputs and source_assets_approved keep it.
C5 (design E14c; PD-114; SC-11D-10, SC-11D-11, SC-11D-16): MEDIA_VERIFY=size is V-1's check; sha256 serves an object only
once one background thread has hashed it (503 with Retry-After until then, 404 for a mismatch, logged once by item id).
C6 (design E15; PD-118; SC-11D-7): /ready slis.asset_store, two strings and seven counts, the last SLI, from one registry
per call.
C7 (PD-123, SC-11D-8): scripts/stage_assets.py prints the bucket's cloud writes from a checked staging tree and runs
none; scripts/check_asset_store.py checks owner exports (the listing and the bucket IAM policy) against PD-123's keep
set and reader-only access, and prints counts, member kinds and predefined role names only (a custom role is
counted, never named). Synthetic bytes and placeholder members only.
DI-198 (P2-12-D-44) and SC-11D-29: PD-123's two releases are qcai-api's, chosen by the rollback planner's one selection
(rollback_by_digest.release_pair: a split, canary, record is never a release), and each manifest must name its
release's recorded corpus_version; over the Phase 12 brief's three split sequences, on synthetic records.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from app.core import withdrawals as withdrawals_module
from app.core.manifest_v2 import compute_corpus_version
from app.core.withdrawals import EMPTY_FILE_TEXT, WithdrawalsError, is_listed, load_withdrawals_file, parse_withdrawals

REPO_ROOT = Path(__file__).resolve().parents[3]
COMMITTED = REPO_ROOT / "corpus" / "public" / "withdrawals.json"
SHA_A = "a" * 64
SHA_B = "b" * 64


def _entry(**changes) -> dict:
    entry = {"item_id": "lesson-one-video", "sha256": SHA_A, "basis": "D-16(b)", "withdrawn_on": "2026-12-05"}
    entry.update(changes)
    return entry


def _document(*entries: dict, version: str = "1.0") -> dict:
    return {"schema_version": version, "withdrawals": list(entries)}


# --- C3: the file and its parser (PD-116) ---


def test_the_committed_withdrawals_file_is_stored_lf():
    # PD-116: the file is stored LF. A Windows checkout may hold CRLF on disk, so the blob git stores is read from the
    # index, where a CRLF commit would show.
    stored = subprocess.run(["git", "show", ":corpus/public/withdrawals.json"], cwd=REPO_ROOT, capture_output=True,
                            check=True).stdout
    assert b"\r" not in stored and stored == EMPTY_FILE_TEXT.encode("utf-8")


def test_the_committed_withdrawals_file_is_valid_and_empty():
    assert COMMITTED.is_file()
    # The repository stores it LF; a Windows checkout may hold CRLF, so the text is compared with its line ends undone.
    assert COMMITTED.read_text(encoding="utf-8").replace("\r\n", "\n") == EMPTY_FILE_TEXT
    assert load_withdrawals_file(COMMITTED) == []
    assert json.loads(EMPTY_FILE_TEXT) == {"schema_version": "1.0", "withdrawals": []} and EMPTY_FILE_TEXT.endswith("}\n")


def test_a_valid_entry_parses_and_an_item_is_listed_by_its_id_or_its_sha256():
    entries = parse_withdrawals(_document(_entry(), _entry(item_id="lesson-two-video", sha256=SHA_B,
                                                          basis="license-register:lesson-two-video", withdrawn_on="2026-01-31")))
    assert [entry["item_id"] for entry in entries] == ["lesson-one-video", "lesson-two-video"]
    assert is_listed("lesson-one-video", None, entries) and is_listed("renamed-item", SHA_B, entries)
    assert is_listed(None, SHA_A, entries) and not is_listed("other", "c" * 64, entries)
    assert not is_listed(None, None, entries) and not is_listed("", "", entries)
    for basis in ("P2-12-D-14", "P1-D-18", "OD-1", "Q-20", "D-16(b)", "DI-193", "PD-116", "SC-11D-20",
                  "license-register:a-b_c.1"):
        assert parse_withdrawals(_document(_entry(basis=basis)))[0]["basis"] == basis
    # A later 1.x schema is read; the parser hands back copies, never the caller's objects.
    document = _document(_entry(), version="1.1")
    parsed = parse_withdrawals(document)
    parsed[0]["item_id"] = "changed"
    assert document["withdrawals"][0]["item_id"] == "lesson-one-video"


def _without(key: str) -> dict:
    entry = _entry()
    del entry[key]
    return entry


BROKEN = {
    "a bare list": [_entry()],
    "a missing schema_version": {"withdrawals": []},
    "an extra top-level key": {**_document(), "note": "x"},
    "schema 2.0": _document(_entry(), version="2.0"),
    "schema 1": _document(version="1"),
    "withdrawals not a list": {"schema_version": "1.0", "withdrawals": {"item_id": "x"}},
    "an entry not an object": _document("lesson-one-video"),
    "a missing item_id": _document(_without("item_id")),
    "a missing sha256 (the old one-key form)": _document({"item_id": "lesson-one-video"}),
    "a missing basis": _document(_without("basis")),
    "a missing withdrawn_on": _document(_without("withdrawn_on")),
    "an extra field": _document(_entry(reason="D-16(b)")),
    "an empty item_id": _document(_entry(item_id="")),
    "an item_id with spaces around it": _document(_entry(item_id=" lesson-one-video")),
    "an upper-case sha256": _document(_entry(sha256="A" * 64)),
    "a 63-character sha256": _document(_entry(sha256="a" * 63)),
    "a prefixed sha256": _document(_entry(sha256="sha256:" + "a" * 57)),
    "a basis that is a name": _document(_entry(basis="Given Surname")),
    # Id shapes from the registers only: a surname-shaped id is no decision id.
    "a surname-shaped basis": _document(_entry(basis="SURNAME-1")),
    "a two-part surname-shaped basis": _document(_entry(basis="GIVEN-SURNAME-2")),
    "a basis with a non-ASCII digit": _document(_entry(basis="D-\u0661\u0666")),
    "a schema_version with a non-ASCII digit": _document(version="1.\u0661"),
    "a date with non-ASCII digits": _document(_entry(withdrawn_on="\u0662\u0660\u0662\u0666-12-05")),
    "an item_id that is a name": _document(_entry(item_id="Given Surname")),
    "an item_id with capitals": _document(_entry(item_id="Lesson-One-Video")),
    "an item_id with a colon": _document(_entry(item_id="lesson:one")),
    "an empty basis": _document(_entry(basis="")),
    "a date that is not a date": _document(_entry(withdrawn_on="2026-13-01")),
    "a timestamp for a date": _document(_entry(withdrawn_on="2026-12-05T00:00:00Z")),
    "a duplicate item_id": _document(_entry(), _entry(sha256=SHA_B)),
    "a duplicate sha256": _document(_entry(), _entry(item_id="lesson-two-video")),
}


@pytest.mark.parametrize("case", sorted(BROKEN))
def test_each_schema_case_is_refused_never_read_as_empty(case, tmp_path):
    with pytest.raises(WithdrawalsError):
        parse_withdrawals(copy.deepcopy(BROKEN[case]))
    path = tmp_path / "withdrawals.json"
    path.write_text(json.dumps(BROKEN[case]), encoding="utf-8")
    with pytest.raises(WithdrawalsError):
        load_withdrawals_file(path)


@pytest.mark.parametrize("text", [
    # The second "withdrawals" would hide the first entry: json.loads keeps a repeated key's last value.
    '{"schema_version": "1.0", "withdrawals": [ENTRY], "withdrawals": []}',
    '{"schema_version": "1.0", "schema_version": "1.0", "withdrawals": []}',
    # Inside an entry, the repeated item_id would hide the one a reviewer reads first.
    '{"schema_version": "1.0", "withdrawals": [{"item_id": "lesson-one-video", "item_id": "other", "sha256": "SHA", '
    '"basis": "D-16(b)", "withdrawn_on": "2026-12-05"}]}',
])
def test_a_repeated_key_is_refused(tmp_path, text):
    path = tmp_path / "withdrawals.json"
    path.write_text(text.replace("ENTRY", json.dumps(_entry())).replace("SHA", SHA_A), encoding="utf-8")
    with pytest.raises(WithdrawalsError, match="withdrawals.json cannot be read: an object repeats the key"):
        load_withdrawals_file(path)


def test_a_missing_or_unreadable_file_is_refused(tmp_path):
    with pytest.raises(WithdrawalsError, match="missing"):
        load_withdrawals_file(tmp_path / "withdrawals.json")
    (tmp_path / "withdrawals.json").mkdir()
    with pytest.raises(WithdrawalsError, match="missing"):
        load_withdrawals_file(tmp_path / "withdrawals.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(WithdrawalsError, match="cannot be read"):
        load_withdrawals_file(broken)
    broken.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(WithdrawalsError, match="cannot be read"):
        load_withdrawals_file(broken)


def test_withdrawals_path_is_code_relative_in_a_checkout_and_in_the_image_layout(tmp_path):
    # A checkout: the repository's corpus/public file, whatever the working directory (SC-11D-28).
    assert withdrawals_module.withdrawals_path() == COMMITTED
    # The image layout (apps/api/Dockerfile: the app at /app/app, corpus/public at /app/corpus/public): parents[2].
    image = tmp_path / "image" / "app"
    (image / "app" / "core").mkdir(parents=True)
    (image / "corpus" / "public").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "apps" / "api" / "app" / "core" / "withdrawals.py", image / "app" / "core" / "withdrawals.py")
    (image / "corpus" / "public" / "withdrawals.json").write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("phase11_image_layout_withdrawals", image / "app" / "core" / "withdrawals.py")
    copied = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copied)
    assert copied.withdrawals_path() == image / "corpus" / "public" / "withdrawals.json"
    # With the file absent, the path still names the place it belongs (the loader then refuses).
    (image / "corpus" / "public" / "withdrawals.json").unlink()
    assert copied.withdrawals_path().name == "withdrawals.json"
    with pytest.raises(copied.WithdrawalsError):
        copied.load_withdrawals_file(copied.withdrawals_path())


def test_the_parser_uses_the_standard_library_only():
    # The stdlib-only planner and the plan-only scripts import it; the cloud-write gate follows imports into the app.
    tree = ast.parse((REPO_ROOT / "apps" / "api" / "app" / "core" / "withdrawals.py").read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert imported == {"__future__", "datetime", "json", "pathlib", "re"}


# --- C7: stage_assets.py (plan-only) and check_asset_store.py (no write verb) over owner exports (PD-123, SC-11D-8) ---
# The bucket, the members and the project below are placeholders (fence 4): no real name, address or project id.

BUCKET = "placeholder-media-bucket"
API_MEMBER = "serviceAccount:placeholder-api-reader"
STAGING_MEMBER = "serviceAccount:placeholder-media-stager"
RECORD_PROJECT, RECORD_REGION = "placeholder-project", "placeholder-region"
RECORD_IMAGE = "registry.example.test/placeholder-project/qcai-api"
REPO_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
REPO_VIDEOS = [item["asset_filenames"][0] for item in json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))["items"]
               if item["kind"] == "video" and item["public_service"] and item["asset_filenames"]][:4]


def _script(name: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _media_manifest(path: Path, approved: dict[str, bytes]) -> Path:
    """The committed manifest with every approval withdrawn, then the given videos approved with synthetic bytes."""
    manifest = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    for entry in manifest["items"]:
        entry["public_service"] = False
        name = (entry["asset_filenames"] or [None])[0]
        if name in approved:
            sha = hashlib.sha256(approved[name]).hexdigest()
            entry.update(sha256=sha, size_bytes=len(approved[name]), version=f"sha256:{sha[:16]}", public_service=True)
    manifest["corpus_version"] = compute_corpus_version(manifest["items"], manifest["span_scheme"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def _api_record(corpus_version: str | None, *routes: tuple[str, int]) -> dict:
    """A deployment record of qcai-api alone (placeholder project, region and image): each route a digest digit and its
    percent; /ready names the corpus_version (none, as before slice 11-A, when None)."""
    traffic = [{"revision": f"qcai-api-{digit}", "percent": percent, "image_digest": f"{RECORD_IMAGE}@sha256:{digit * 64}"}
               for digit, percent in routes]
    entry = {"service": "qcai-api", "traffic": traffic, "problems": []}
    if corpus_version is not None:
        entry["ready"] = {"status": "ready", "corpus_version": corpus_version}
    return {"record_version": 3, "kind": "deployment", "commit": "1" * 40, "ok": True, "project": RECORD_PROJECT,
            "region": RECORD_REGION, "services": [entry]}


def _write_history(directory: Path, *records: dict) -> Path:
    directory.mkdir(parents=True)
    for number, record in enumerate(records, 1):
        (directory / f"2026-12-0{number}T000000Z.json").write_text(json.dumps(record), encoding="utf-8")
    return directory


@pytest.fixture
def media(tmp_path, capsys):
    """Videos A, B and C approved now (staged under tmp_path), A, B and D by the previous release: synthetic bytes only."""
    stage_assets = _script("stage_assets")
    names = dict(zip("ABCD", REPO_VIDEOS))
    data = {key: f"synthetic media object for {name}\n".encode("utf-8") for key, name in names.items()}
    current = _media_manifest(tmp_path / "current" / "manifest.json", {names[key]: data[key] for key in "ABC"})
    previous = _media_manifest(tmp_path / "previous" / "manifest.json", {names[key]: data[key] for key in "ABD"})
    source = tmp_path / "hydrated"
    source.mkdir()
    for key in "ABC":
        (source / names[key]).write_bytes(data[key])
    staging = tmp_path / "staged"
    assert stage_assets.stage_media.stage([source], staging, current) == []
    capsys.readouterr()
    withdrawals = tmp_path / "withdrawals.json"
    withdrawals.write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    items = {item["asset_filenames"][0]: item["id"] for item in json.loads(current.read_text(encoding="utf-8"))["items"] if item["asset_filenames"]}
    # The releases (DI-198, SC-11D-29): the previous release's record, then the current one's, each naming its manifest's
    # corpus_version.
    corpus = {name: json.loads(path.read_text(encoding="utf-8"))["corpus_version"] for name, path in (("current", current), ("previous", previous))}
    records = _write_history(tmp_path / "records", _api_record(corpus["previous"], ("a", 100)), _api_record(corpus["current"], ("b", 100)))
    return SimpleNamespace(tmp=tmp_path, current=current, previous=previous, staging=staging, withdrawals=withdrawals,
                           sha={key: hashlib.sha256(value).hexdigest() for key, value in data.items()},
                           ids={key: items[name] for key, name in names.items()}, corpus=corpus, records=records)


def _listing(path: Path, names, *, json_form: bool = False, bucket: str = BUCKET) -> Path:
    urls = [f"gs://{bucket}/{name}" for name in sorted(names)]
    if json_form:
        text = json.dumps([{"url": f"gs://{bucket}/media/", "type": "prefix"}] + [{"url": url, "type": "cloud_object"} for url in urls])
    else:
        text = "\n".join(urls) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _objects(media, keys: str) -> set[str]:
    return {f"media/sha256/{media.sha[key]}" for key in keys}


def _withdraw(media, *entries: tuple[str, str]) -> None:
    """Write a withdrawals list: each (key, "id" or "sha256") lists that video by its id or by its sha256 alone."""
    rows = [{"item_id": media.ids[key] if how == "id" else f"re-ingested-{key.lower()}",
             "sha256": media.sha[key] if how == "sha256" else "f" * 63 + str(index),
             "basis": "D-16(b)", "withdrawn_on": "2026-12-05"} for index, (key, how) in enumerate(entries)]
    media.withdrawals.write_text(json.dumps({"schema_version": "1.0", "withdrawals": rows}), encoding="utf-8")


def _stage(media, capsys, *extra: str):
    code = _script("stage_assets").main(["--bucket", BUCKET, "--manifest", str(media.current), "--withdrawals", str(media.withdrawals),
                                         "--records", str(media.records), "--project", RECORD_PROJECT, "--region", RECORD_REGION, *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_stage_assets_prints_every_write_with_the_mark_and_runs_none(media, capsys, monkeypatch):
    calls = []

    def recorder(name):
        def record(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not run")
        return record

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, recorder(f"subprocess.{name}"))
    for name in ("system", "popen", "execv", "execvp", "spawnv"):
        monkeypatch.setattr(os, name, recorder(f"os.{name}"))
    stray = "e" * 64
    listing = _listing(media.tmp / "listing.json", _objects(media, "AD") | {f"media/sha256/{stray}"}, json_form=True)
    code, out, err = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing), "--previous-manifest", str(media.previous))
    assert (code, calls) == (0, []), err
    writes = [line for line in out.splitlines() if "gcloud storage" in line]
    assert writes and all(line.endswith("# cloud write, D-05 approval") for line in writes)
    # A listed object (A) gets no cp; B and C are uploaded from the checked staging tree.
    copies = sorted(shlex.split(line.split("  #")[0])[3:] for line in writes if line.startswith("gcloud storage cp "))
    assert copies == sorted([str((media.staging / "media" / "sha256" / media.sha[key]).resolve()),
                             f"gs://{BUCKET}/media/sha256/{media.sha[key]}"] for key in "BC")
    # PD-123: the previous release's object (D) is kept; only the stray object is removed.
    assert [line for line in writes if line.startswith("gcloud storage rm ")] == [f"gcloud storage rm gs://{BUCKET}/media/sha256/{stray}  # cloud write, D-05 approval"]
    # Without the previous manifest nothing is removed for retention, and the plan says so.
    code, out, _ = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing))
    assert code == 0 and "gcloud storage rm" not in out and "--previous-manifest not given" in out
    # With every approved object listed (a plain URL list) there is nothing to upload.
    full = _listing(media.tmp / "listing.txt", _objects(media, "ABC"))
    code, out, _ = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(full))
    assert code == 0 and "gcloud storage cp" not in out and "No upload" in out


def test_a_withdrawn_object_is_removed_never_uploaded_and_an_approved_withdrawn_item_refuses(media, capsys):
    listing = _listing(media.tmp / "listing.txt", _objects(media, "ABD"))
    # D (the previous release's) is withdrawn by its sha256 under another id: removed even with no previous manifest, and
    # not kept by it.
    _withdraw(media, ("D", "sha256"))
    for extra in ((), ("--previous-manifest", str(media.previous))):
        code, out, err = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing), *extra)
        assert code == 0, err
        removals = [line for line in out.splitlines() if line.startswith("gcloud storage rm ")]
        assert removals == [f"gcloud storage rm gs://{BUCKET}/media/sha256/{media.sha['D']}  # cloud write, D-05 approval"]
        assert f"media/sha256/{media.sha['D']}" not in "".join(line for line in out.splitlines() if " cp " in line)
    # A current approved item listed by its id, or by its sha256 alone, refuses the whole plan: nothing is printed.
    for how in ("id", "sha256"):
        _withdraw(media, ("C", how))
        code, out, err = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing))
        assert (code, out) == (1, "") and "approves 1 withdrawn item(s)" in err, how
    # A withdrawals file that is not the PD-116 shape refuses too (one parser, app.core.withdrawals).
    media.withdrawals.write_text(json.dumps([{"item_id": media.ids["D"]}]), encoding="utf-8")
    code, out, err = _stage(media, capsys, "--staging", str(media.staging))
    assert (code, out) == (1, "") and err.count("withdrawals.json") == 1  # named once, by the parser


def test_withdraw_prints_the_rm_line_and_a_checked_entry_and_refuses_an_unknown_item(media, capsys):
    code, out, err = _stage(media, capsys, "--withdraw", media.ids["C"], "--basis", "D-16(b)", "--on", "2026-12-05")
    assert code == 0, err
    lines = out.splitlines()
    assert f"gcloud storage rm gs://{BUCKET}/media/sha256/{media.sha['C']}  # cloud write, D-05 approval" in lines
    entry = json.loads(next(line for line in lines if line.startswith("{")))
    assert entry == {"item_id": media.ids["C"], "sha256": media.sha["C"], "basis": "D-16(b)", "withdrawn_on": "2026-12-05"}
    assert parse_withdrawals({"schema_version": "1.0", "withdrawals": [entry]}) == [entry]
    assert any("unapprove it in the same change" in line for line in lines)
    # Refused: an item the manifest does not name, a basis that is not a reference, and an item already withdrawn.
    code, out, err = _stage(media, capsys, "--withdraw", "no-such-item", "--basis", "D-16(b)")
    assert (code, out) == (1, "") and "names no item 'no-such-item'" in err
    code, out, err = _stage(media, capsys, "--withdraw", media.ids["C"], "--basis", "because")
    assert (code, out) == (1, "") and "basis" in err
    _withdraw(media, ("D", "id"))
    code, out, err = _stage(media, capsys, "--withdraw", media.ids["D"], "--basis", "D-16(b)")
    assert (code, out) == (1, "") and "duplicate item_id" in err
    # --withdraw needs --basis and takes no staging tree.
    for extra in ((), ("--basis", "D-16(b)", "--staging", str(media.staging))):
        assert _stage(media, capsys, "--withdraw", media.ids["C"], *extra)[0] == 2


# A manifest whose item has no id (CorpusGovernanceError), one of another schema (stage_media's SystemExit), and approved
# items whose id or sha256 is a list or a dict: the withdrawal check, which runs first, must not raise on them.
_APPROVED = {"public_service": True, "plane": "public"}
_UNGOVERNED_MANIFESTS = {"no-id.json": {"schema_version": "2.0", "items": [{"id": 1}]},
                         "old-schema.json": {"schema_version": "1.0", "items": []},
                         "list-id.json": {"schema_version": "2.0", "items": [{"id": [1], **_APPROVED}]},
                         "dict-id.json": {"schema_version": "2.0", "items": [{"id": {"a": 1}, **_APPROVED}]},
                         "list-sha256.json": {"schema_version": "2.0", "items": [{"id": "x", "sha256": ["a"], **_APPROVED}]},
                         "dict-sha256.json": {"schema_version": "2.0", "items": [{"id": "x", "sha256": {"a": 1}, **_APPROVED}]}}


def test_the_withdrawal_check_compares_string_ids_and_hashes_only():
    # An approved item is listed when a withdrawal names its string id or its string sha256; an id that is no string is
    # listed as "?", and an id or a hash that is no string never raises (a list or a dict cannot be looked up).
    check = _script("stage_assets").rollback_by_digest.withdrawn_approvals
    withdrawals = [{"item_id": "a", "sha256": "1" * 64}, {"item_id": "b", "sha256": "2" * 64}]
    items = [{"id": "a", **_APPROVED}, {"id": [1], "sha256": "2" * 64, **_APPROVED}, {"id": "c", "sha256": {"x": 1}, **_APPROVED},
             {"id": {"b": 1}, "sha256": ["1" * 64], **_APPROVED}, {"id": "b", "public_service": False, "plane": "public"}]
    assert check({"items": items}, withdrawals) == ["?", "a"]
    assert check({"items": items}, [{"item_id": ["a"], "sha256": {"h": 1}}]) == []


def test_stage_assets_refuses_bad_inputs(media, capsys):
    with pytest.raises(SystemExit) as raised:  # --bucket is required: no default bucket
        _script("stage_assets").main(["--staging", str(media.staging)])
    assert raised.value.code == 2
    capsys.readouterr()
    for bucket in (f"gs://{BUCKET}", f"{BUCKET}/media", "A"):
        code = _script("stage_assets").main(["--bucket", bucket, "--staging", str(media.staging), "--manifest", str(media.current)])
        assert code == 2 and "--bucket must be a bucket name" in capsys.readouterr().err
    assert _stage(media, capsys)[0] == 2  # neither --staging nor --withdraw
    code, _, err = _stage(media, capsys, "--staging", str(media.staging), "--previous-manifest", str(media.previous))
    assert code == 2 and "--previous-manifest needs --listing" in err
    other = _listing(media.tmp / "other.txt", _objects(media, "A"), bucket="another-placeholder-bucket")
    code, _, err = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(other))
    assert code == 2 and "another bucket" in err
    (media.tmp / "bad.txt").write_text("not a url\n", encoding="utf-8")
    assert _stage(media, capsys, "--staging", str(media.staging), "--listing", str(media.tmp / "bad.txt"))[0] == 2
    # A manifest that fails corpus governance is an unreadable input (exit 2), not a refusal of the plan; the message
    # names which manifest (R79-01).
    for name, payload in _UNGOVERNED_MANIFESTS.items():
        (media.tmp / name).write_text(json.dumps(payload), encoding="utf-8")
        code, out, err = _stage(media, capsys, "--staging", str(media.staging), "--manifest", str(media.tmp / name))
        assert (code, out) == (2, "") and f"stage_assets: the current manifest ({name}) fails corpus governance: " in err, err
    # The staging tree is checked first (stage_media.check): a damaged object refuses the plan.
    object_file = media.staging / "media" / "sha256" / media.sha["B"]
    object_file.write_bytes(bytes(object_file.stat().st_size))
    code, out, err = _stage(media, capsys, "--staging", str(media.staging))
    assert (code, out) == (1, "") and "fails stage_media.check" in err


PASSING_BINDINGS = (
    ("roles/storage.objectViewer", API_MEMBER),
    ("roles/storage.objectAdmin", STAGING_MEMBER),
    ("roles/storage.legacyBucketReader", "projectViewer:placeholder-project"),
)


def _check(media, capsys, *, objects: set[str], bindings=PASSING_BINDINGS, previous: bool = True, extra=()):
    listing = _listing(media.tmp / "check-listing.json", objects, json_form=True)
    policy = media.tmp / "policy.json"
    grouped: dict[str, list[str]] = {}
    for role, member in bindings:
        grouped.setdefault(role, []).append(member)
    policy.write_text(json.dumps({"bindings": [{"role": role, "members": members} for role, members in grouped.items()], "etag": "CAE="}), encoding="utf-8")
    arguments = ["--listing", str(listing), "--iam-policy", str(policy), "--api-member", API_MEMBER, "--staging-member", STAGING_MEMBER,
                 "--manifest", str(media.current), "--withdrawals", str(media.withdrawals), "--records", str(media.records),
                 "--project", RECORD_PROJECT, "--region", RECORD_REGION, *extra]
    if previous:
        arguments += ["--previous-manifest", str(media.previous)]
    code = _script("check_asset_store").main(arguments)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_check_asset_store_passes_a_bucket_at_pd123_with_reader_only_access(media, capsys):
    code, out, err = _check(media, capsys, objects=_objects(media, "ABCD"))
    assert (code, err) == (0, ""), err
    assert out.rstrip().endswith("media bucket matches PD-123 and its access policy")
    assert "by kind: projectViewer 1, serviceAccount 2" in out
    # Without the previous manifest, the current release's objects alone pass.
    assert _check(media, capsys, objects=_objects(media, "ABC"), previous=False)[0] == 0


CHECK_CASES = {
    "an object not named media/sha256/<64 hex>": ({"media/other/object"}, (), None, "not named media/sha256/<64 hex>"),
    "an object outside the keep set": ({"media/sha256/" + "e" * 64}, (), None, "1 object(s) outside the keep set"),
    "a missing current object": (set(), (), "C", "1 current approved object(s) missing"),
    "a withdrawn object present": (set(), (), "withdraw-D", "1 withdrawn object(s) present"),
    "a current manifest approving a withdrawn item": (set(), (), "withdraw-A", "approves 1 withdrawn item(s)"),
    "allUsers": (set(), (("roles/storage.objectViewer", "allUsers"),), None, "allUsers or allAuthenticatedUsers"),
    "allAuthenticatedUsers": (set(), (("roles/storage.legacyObjectReader", "allAuthenticatedUsers"),), None, "allUsers or allAuthenticatedUsers"),
    "the API member with objectAdmin": (set(), (("roles/storage.objectAdmin", API_MEMBER),), None, "API member holds 1 role(s)"),
    "the API member with legacyBucketWriter": (set(), (("roles/storage.legacyBucketWriter", API_MEMBER),), None, "API member holds 1 role(s)"),
    "a project editor with legacyBucketOwner (a default binding)": (
        set(), (("roles/storage.legacyBucketOwner", "projectEditor:placeholder-project"),), None, "write-capable role (by kind: projectEditor 1)"),
    "another service account with objectCreator": (
        set(), (("roles/storage.objectCreator", "serviceAccount:placeholder-other"),), None, "write-capable role (by kind: serviceAccount 1)"),
    "a custom role (fail closed)": (
        set(), (("projects/placeholder-project/roles/mediaReader", "group:placeholder-readers"),), None, "write-capable role (by kind: group 1)"),
    # A custom role's name holds a project or an organisation id: the API member's custom roles are counted, not named.
    "the API member with a custom role": (
        set(), (("projects/placeholder-project/roles/mediaReader", API_MEMBER),), None,
        "API member holds 1 role(s) other than an object reader role: custom role(s): 1"),
    "the API member with objectAdmin and an organisation's custom role": (
        set(), (("roles/storage.objectAdmin", API_MEMBER), ("organizations/placeholder-organisation/roles/x", API_MEMBER)), None,
        "API member holds 2 role(s) other than an object reader role: roles/storage.objectAdmin, custom role(s): 1"),
}


@pytest.mark.parametrize("case", sorted(CHECK_CASES))
def test_check_asset_store_fails_each_case_and_names_no_member(media, capsys, case):
    added, bindings, change, finding = CHECK_CASES[case]
    objects = _objects(media, "ABCD") | added
    if change == "C":
        objects -= _objects(media, "C")
    elif change == "withdraw-D":
        _withdraw(media, ("D", "sha256"))
    elif change == "withdraw-A":
        _withdraw(media, ("A", "id"))
    code, out, err = _check(media, capsys, objects=objects, bindings=PASSING_BINDINGS + bindings)
    assert code == 1 and finding in err, err
    if change == "withdraw-D":
        # L79-7: the keep set the check reports is less the withdrawn: D, which only the previous release approves, is
        # withdrawn, so the keep set is A, B and C (the callers' own subtraction keeps the finding either way).
        assert "keep set 3 (current 3, previous release given)" in out, out
    # Counts, member kinds and predefined role names only: no member identifier, no custom role's name and no bucket
    # name is printed.
    for secret in ("placeholder-api-reader", "placeholder-media-stager", "placeholder-other", "placeholder-readers",
                   "placeholder-project", "placeholder-organisation", BUCKET):
        assert secret not in out + err, (case, secret)


def test_the_test_strategy_and_this_module_state_what_check_asset_store_prints():
    # check_asset_store prints predefined role names (roles/...) besides counts and member kinds; a custom role, whose name
    # holds a project or an organisation id, is counted only.
    strategy = " ".join((REPO_ROOT / "docs" / "testing" / "test-strategy.md").read_text(encoding="utf-8").split())
    assert ("`scripts/check_asset_store.py` fails each case of PD-123's keep set and of reader-only access over owner "
            "exports, printing counts, member kinds and predefined role names only (a custom role is counted, never "
            "named)") in strategy
    assert "printing counts and member kinds only" not in strategy
    assert "prints counts, member kinds and predefined role names only" in " ".join(__doc__.split())


def test_check_asset_store_refuses_bad_inputs(media, capsys):
    objects = _objects(media, "ABC")
    for api, staging in (("placeholder-api-reader", STAGING_MEMBER), (API_MEMBER, API_MEMBER)):
        listing = _listing(media.tmp / "l.txt", objects)
        code = _script("check_asset_store").main(["--listing", str(listing), "--iam-policy", str(listing), "--api-member", api,
                                                  "--staging-member", staging, "--manifest", str(media.current)])
        assert code == 2
    capsys.readouterr()
    two = media.tmp / "two.txt"
    two.write_text(f"gs://{BUCKET}/media/sha256/{media.sha['A']}\ngs://another-placeholder-bucket/media/sha256/{media.sha['B']}\n", encoding="utf-8")
    policy = media.tmp / "policy.json"
    policy.write_text(json.dumps({"bindings": []}), encoding="utf-8")
    common = ["--iam-policy", str(policy), "--api-member", API_MEMBER, "--staging-member", STAGING_MEMBER, "--manifest", str(media.current),
              "--withdrawals", str(media.withdrawals)]
    assert _script("check_asset_store").main(["--listing", str(two), *common]) == 2
    assert "spans 2 buckets" in capsys.readouterr().err
    policy.write_text(json.dumps({"etag": "CAE="}), encoding="utf-8")
    assert _script("check_asset_store").main(["--listing", str(_listing(media.tmp / "l.txt", objects)), *common]) == 2
    # A manifest that fails corpus governance is an unreadable input (exit 2), not a finding; the message names which
    # manifest (R79-01).
    for name, payload in _UNGOVERNED_MANIFESTS.items():
        bad = media.tmp / name
        bad.write_text(json.dumps(payload), encoding="utf-8")
        code, out, err = _check(media, capsys, objects=objects, previous=False, extra=("--manifest", str(bad)))
        assert (code, out) == (2, "") and f"check_asset_store: the current manifest ({name}) fails corpus governance: " in err, err
    # A missing withdrawals list is refused, never read as empty.
    media.withdrawals.unlink()
    code, _, err = _check(media, capsys, objects=objects)
    assert code == 1 and "withdrawals.json is missing" in err


def _retention(media, capsys, script: str, records: Path, *, manifest: Path | None = None, previous: Path | None = None):
    """Run stage_assets (listing A, B, D and a stray object) or check_asset_store (objects A to D) with both manifests
    and the given records: (exit code, stdout, stderr)."""
    common = ("--manifest", str(manifest or media.current), "--previous-manifest", str(previous or media.previous),
              "--records", str(records))
    if script == "check_asset_store":
        return _check(media, capsys, objects=_objects(media, "ABCD"), previous=False, extra=common)
    listing = _listing(media.tmp / "retention-listing.txt", _objects(media, "ABD") | {f"media/sha256/{'e' * 64}"})
    return _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing), *common)


@pytest.mark.parametrize("script", ["stage_assets", "check_asset_store"])
def test_pd123_releases_are_the_planners_and_a_split_record_is_never_one(media, capsys, script):
    # DI-198 over the Phase 12 brief's three split sequences (P previous release, I incumbent, C canary candidate): the
    # retention reads qcai-api's releases with the planner's one selection (rollback_by_digest.release_pair).
    previous, current = media.corpus["previous"], media.corpus["current"]
    split = _api_record(current, ("b", 90), ("c", 10))
    sequences = {
        "two-splits": (_api_record(previous, ("a", 100)), _api_record(current, ("b", 100)), split, split),
        "promoted": (_api_record(previous, ("a", 100)), _api_record(None, ("a", 90), ("b", 10)), _api_record(current, ("b", 100))),
        "rolled-back": (_api_record(previous, ("a", 100)), _api_record(current, ("b", 100)), split, _api_record(current, ("b", 100))),
    }
    for name, records in sequences.items():
        code, out, err = _retention(media, capsys, script, _write_history(media.tmp / f"{script}-{name}", *records))
        if name == "two-splits":
            # A canary in progress: no release is read and nothing is removed.
            assert (code, out) == (1, "") and "the current release is ambiguous" in err, name
            continue
        assert code == 0, (name, err)
        assert "previous release: 2026-12-01T000000Z.json" in out, name
        if script == "stage_assets":
            removals = [line for line in out.splitlines() if line.startswith("gcloud storage rm ")]
            assert removals == [f"gcloud storage rm gs://{BUCKET}/media/sha256/{'e' * 64}  # cloud write, D-05 approval"], name


@pytest.mark.parametrize("script", ["stage_assets", "check_asset_store"])
def test_pd123_manifests_must_be_the_releases(media, capsys, script):
    # SC-11D-29: the current manifest is the serving release's and the previous manifest the previous release's, each by
    # the corpus_version its record's /ready names; otherwise nothing is removed or passed. A rolled-back canary whose
    # candidate manifest is given as current is the case this closes: its keep set would drop the incumbent's objects.
    previous, current = media.corpus["previous"], media.corpus["current"]
    releases = (_api_record(previous, ("a", 100)), _api_record(current, ("b", 100)))
    history = _write_history(media.tmp / f"{script}-releases", *releases)
    code, out, err = _retention(media, capsys, script, history, manifest=media.previous, previous=media.current)
    assert (code, out) == (1, "") and "the current manifest's corpus_version" in err and "2026-12-02T000000Z.json" in err
    code, out, err = _retention(media, capsys, script, history, previous=media.current)
    assert (code, out) == (1, "") and "the previous manifest's corpus_version" in err
    # A release recorded before slice 11-A names no corpus_version: its manifest cannot be matched.
    old = _write_history(media.tmp / f"{script}-old", _api_record(None, ("a", 100)), _api_record(current, ("b", 100)))
    code, out, err = _retention(media, capsys, script, old)
    assert (code, out) == (1, "") and "names no corpus_version" in err
    # No history, or none in the project and region: refused, never an empty keep set.
    code, out, err = _retention(media, capsys, script, _write_history(media.tmp / f"{script}-empty"))
    assert (code, out) == (1, "") and "no deployment record" in err


def _stale_copy(source: Path, target: Path, item_id: str) -> Path:
    """A copy of a release's manifest after an ordinary approval edit (item_id unapproved) that left the generated
    corpus_version as it was: the field still names the release, and the items no longer compute it (R79-01)."""
    manifest = json.loads(source.read_text(encoding="utf-8"))
    (entry,) = [entry for entry in manifest["items"] if entry["id"] == item_id]
    assert entry["public_service"] is True
    entry["public_service"] = False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest), encoding="utf-8")
    return target


@pytest.mark.parametrize("script", ["stage_assets", "check_asset_store"])
def test_pd123_refuses_a_stale_manifest_by_name_before_any_plan_or_inventory_line(media, capsys, script):
    # R79-01 (SC-11D-32): a copy of the previous release's manifest with an ordinary approval edit (D, which only that
    # release approves, unapproved) and its generated corpus_version left stale still names the previous release by that
    # field. Read by its shape only, it was bound to the release and its keep set dropped D: the check reported D outside
    # the keep set and the plan printed D's removal. Both manifests are read through corpus governance before either is
    # bound to a release, so the copy is refused, by name, and nothing is printed on stdout.
    stale = _stale_copy(media.previous, media.tmp / "stale-previous" / "manifest.json", media.ids["D"])
    code, out, err = _retention(media, capsys, script, media.records, previous=stale)
    assert (code, out) == (2, ""), (out, err)
    assert f"{script}: the previous manifest (manifest.json) fails corpus governance: " in err
    assert f"corpus_version {media.corpus['previous']} does not match its items" in err
    # Every manifest the current manifest's governance refuses is refused the same way as the previous one (L79-1).
    for name, payload in _UNGOVERNED_MANIFESTS.items():
        bad = media.tmp / "ungoverned-previous" / name
        bad.parent.mkdir(exist_ok=True)
        bad.write_text(json.dumps(payload), encoding="utf-8")
        code, out, err = _retention(media, capsys, script, media.records, previous=bad)
        assert (code, out) == (2, "") and f"{script}: the previous manifest ({name}) fails corpus governance: " in err, (name, err)
    # The current manifest likewise (C, which only the current release approves), before either is bound.
    stale = _stale_copy(media.current, media.tmp / "stale-current" / "manifest.json", media.ids["C"])
    code, out, err = _retention(media, capsys, script, media.records, manifest=stale)
    assert (code, out) == (2, ""), (out, err)
    assert f"{script}: the current manifest (manifest.json) fails corpus governance: " in err
    assert f"corpus_version {media.corpus['current']} does not match its items" in err
    # Governance comes before the binding: that copy given as the previous manifest also names another release (the
    # current one), and it is refused as ungoverned (exit 2), never matched or refused by its field (exit 1).
    code, out, err = _retention(media, capsys, script, media.records, previous=stale)
    assert (code, out) == (2, ""), (out, err)
    assert f"{script}: the previous manifest (manifest.json) fails corpus governance: " in err
    assert "is not" not in err


@pytest.mark.parametrize("script", ["stage_assets", "check_asset_store"])
def test_pd123_keeps_an_object_only_the_previous_releases_own_manifest_approves(media, capsys, script):
    # The control of R79-01: the previous release's own manifest passes corpus governance and names that release, so D,
    # approved by the previous release only, is kept. The check passes with no finding; the plan prints no removal.
    if script == "check_asset_store":
        code, out, err = _check(media, capsys, objects=_objects(media, "ABCD"))
        assert (code, err) == (0, ""), err
        assert "keep set 4 (current 3, previous release given)" in out
        assert out.rstrip().endswith("media bucket matches PD-123 and its access policy")
    else:
        listing = _listing(media.tmp / "kept.txt", _objects(media, "ABCD"))
        code, out, err = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing),
                                "--previous-manifest", str(media.previous))
        assert code == 0, err
        assert "gcloud storage" not in out and "No upload: every approved object is already in the listing." in out
    assert "previous release: 2026-12-01T000000Z.json" in out


@pytest.mark.parametrize("script", ["stage_assets", "check_asset_store"])
def test_pd123_keeps_only_the_items_corpus_governance_approves(media, capsys, script):
    # R79-01 (SC-11D-32): the keep set is built from the approved items corpus governance read, never from a manifest's
    # own fields. This previous manifest marks approved and bound the video the configuration package keeps unbound
    # (Q-10): governance does not build it, so the corpus_version leaves it out, as the previous release's /ready did,
    # and that release never served it. The manifest passes governance and names the previous release, and the object
    # is outside the keep set.
    settings = Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                        corpus_manifest_path=str(media.previous))
    (unbound_id,) = sorted(CorpusRegistry(settings).package.q10_unbound_item_ids)
    manifest = json.loads(media.previous.read_text(encoding="utf-8"))
    (entry,) = [entry for entry in manifest["items"] if entry["id"] == unbound_id]
    data = b"synthetic media object for the Q-10 unbound video\n"
    sha = hashlib.sha256(data).hexdigest()
    entry.update(public_service=True, bound=True, sha256=sha, size_bytes=len(data), version=f"sha256:{sha[:16]}")
    entry.pop("unbound_reason", None)
    previous = media.tmp / "q10-previous" / "manifest.json"
    previous.parent.mkdir()
    previous.write_text(json.dumps(manifest), encoding="utf-8")
    assert CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                                   corpus_manifest_path=str(previous))).corpus_version == media.corpus["previous"]
    unbound_object = f"media/sha256/{sha}"
    if script == "check_asset_store":
        code, out, err = _check(media, capsys, objects=_objects(media, "ABCD") | {unbound_object}, previous=False,
                                extra=("--previous-manifest", str(previous)))
        assert code == 1 and err == "- 1 object(s) outside the keep set (PD-123)\n", err
        assert "keep set 4 (current 3, previous release given)" in out
    else:
        listing = _listing(media.tmp / "q10.txt", _objects(media, "ABD") | {unbound_object})
        code, out, err = _stage(media, capsys, "--staging", str(media.staging), "--listing", str(listing),
                                "--previous-manifest", str(previous))
        assert code == 0, err
        assert [line for line in out.splitlines() if line.startswith("gcloud storage rm ")] == [
            f"gcloud storage rm gs://{BUCKET}/{unbound_object}  # cloud write, D-05 approval"]


def test_the_rollback_planner_reads_the_target_manifest_through_corpus_governance(media, capsys):
    # R79-01's other binder (SC-11D-32): the rollback planner matches --manifest to the target release by its
    # corpus_version, then refuses a target whose manifest approves a withdrawn item. A copy with that item unapproved and
    # the field left stale named the target and hid the approval, so the plan printed. The planner reads the target
    # manifest through corpus governance first: the copy is refused, by name, and no plan is printed.
    rollback = _script("stage_assets").rollback_by_digest
    common = ["--service", "qcai-api", "--records", str(media.records), "--withdrawals", str(media.withdrawals),
              "--project", RECORD_PROJECT, "--region", RECORD_REGION]

    def plan(manifest: Path):
        code = rollback.main([*common, "--manifest", str(manifest)])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    # Controls: the target's own manifest plans; once D, which only the target approves, is withdrawn by its id, that
    # manifest is refused for the approval.
    code, out, err = plan(media.previous)
    assert (code, err) == (0, "") and f"  corpus_version: {media.corpus['previous']}" in out
    _withdraw(media, ("D", "id"))
    code, out, err = plan(media.previous)
    assert (code, out) == (1, "") and f"the target's manifest approves withdrawn item(s): {media.ids['D']}" in err
    stale = _stale_copy(media.previous, media.tmp / "stale-target" / "manifest.json", media.ids["D"])
    code, out, err = plan(stale)
    assert (code, out) == (1, ""), out
    assert "Rollback refused: the target manifest (manifest.json) fails corpus governance: " in err
    assert f"corpus_version {media.corpus['previous']} does not match its items" in err
    # The corpus_version the plan compares is the one governance computes: a schema 2.0 manifest's own field, once
    # governance has checked it, and for a schema 1.0 manifest, which records none, the value its release's /ready reports.
    assert rollback.read_target_manifest(media.previous)["corpus_version"] == media.corpus["previous"]
    old = media.tmp / "target-1.0" / "manifest.json"
    old.parent.mkdir()
    old.write_text(json.dumps({"schema_version": "1.0", "items": []}), encoding="utf-8")
    assert rollback.read_target_manifest(old)["corpus_version"] == f"manifest:{hashlib.sha256(old.read_bytes()).hexdigest()[:16]}"


def test_the_rollback_planner_refuses_a_1_0_target_whose_governed_approval_is_withdrawn(media, capsys):
    # R79-02 (Codex's review of 516c943): a schema 1.0 item names no plane and no binding; the application reads it on the
    # public plane and bound (CorpusItem's defaults), so the governed registry approves it. The planner checked the raw
    # items, whose filter needs an explicit public plane, so a 1.0 target that approves a listed item planned. The planner
    # now checks governance's approved items: the same target plans while the item is approved and nothing lists it, and
    # is refused once its id is listed.
    rollback = _script("stage_assets").rollback_by_digest
    target = _manifest_1_0(media.tmp / "legacy-target.json", ("legacy-approved-video", True),
                           ("legacy-unapproved-video", False))
    governed = rollback.governed_registry(target)
    assert [item.item_id for item in governed.approved_items] == ["legacy-approved-video"]
    version = f"manifest:{hashlib.sha256(target.read_bytes()).hexdigest()[:16]}"
    records = _write_history(media.tmp / "records-1.0", _api_record(version, ("a", 100)), _api_record(media.corpus["current"], ("b", 100)))
    common = ["--service", "qcai-api", "--records", str(records), "--manifest", str(target), "--project", RECORD_PROJECT,
              "--region", RECORD_REGION]

    def plan(*entries: dict):
        media.withdrawals.write_text(json.dumps({"schema_version": "1.0", "withdrawals": list(entries)}), encoding="utf-8")
        code = rollback.main([*common, "--withdrawals", str(media.withdrawals)])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    # Approved and listed by nobody (an unrelated item and the unapproved one listed): the target plans.
    code, out, err = plan(_listing_entry("another-item", "e" * 64), _listing_entry("legacy-unapproved-video", "d" * 64))
    assert (code, err) == (0, ""), err
    assert f"  corpus_version: {version}" in out and "  withdrawals: none of the 2 listed is approved by the target manifest" in out
    # The approved item's id listed: the same target is refused, and no plan is printed.
    code, out, err = plan(_listing_entry("legacy-approved-video", "e" * 64))
    assert (code, out) == (1, "")
    assert err == "Rollback refused: the target's manifest approves withdrawn item(s): legacy-approved-video\n", err
    # What plan checks is governance's approval set, each item's plane and binding stated (never the raw 1.0 item).
    assert rollback.read_target_manifest(target)["items"] == [
        {"id": "legacy-approved-video", "sha256": None, "plane": "public", "bound": True, "public_service": True}]


def test_the_governed_reader_takes_no_configuration_package_from_the_environment(media, monkeypatch):
    # P2-12-D-55: Settings reads CONFIG_PACKAGE_PATH, so the operator's shell could choose the package under which a
    # target's approvals are read. A path that names no package would show it: the reader must never look there.
    rollback = _script("stage_assets").rollback_by_digest
    target = _manifest_1_0(media.tmp / "ambient-target.json", ("ambient-approved-video", True))
    seen = []
    governance = importlib.import_module("app.core.corpus_governance")
    registry = governance.CorpusRegistry
    monkeypatch.setattr(governance, "CorpusRegistry", lambda settings: seen.append(settings) or registry(settings))
    monkeypatch.setenv("CONFIG_PACKAGE_PATH", str(media.tmp / "no-such-package.json"))
    assert [item.item_id for item in rollback.governed_registry(target).approved_items] == ["ambient-approved-video"]
    assert [settings.config_package_path for settings in seen] == [None]


@pytest.mark.parametrize("schema", ["2.0", "1.0"])
def test_the_rollback_planner_reads_the_target_manifest_once(media, monkeypatch, schema):
    # R79-03 (Codex's review of 516c943): the reader validated the file, then opened the path again for the items, so a
    # replacement in between returned the corpus_version of manifest A with the items of manifest B. The file is now
    # read once: governance, the corpus_version (for 1.0 the hash of the bytes) and the approvals all come from that one
    # snapshot. Here the path is replaced with B right after governance has read it; the result is A's, whole.
    rollback = _script("stage_assets").rollback_by_digest
    if schema == "2.0":
        first, second = media.previous, media.current
    else:
        first = _manifest_1_0(media.tmp / "first-1.0.json", ("legacy-first-video", True))
        second = _manifest_1_0(media.tmp / "second-1.0.json", ("legacy-second-video", True))
    target = media.tmp / f"swapped-{schema}" / "manifest.json"
    target.parent.mkdir()
    target.write_bytes(first.read_bytes())
    expected = rollback.read_target_manifest(first)
    other = rollback.read_target_manifest(second)
    assert expected["corpus_version"] != other["corpus_version"] and expected["items"] != other["items"]
    original, swaps = rollback.governed_registry, []

    def replaced_after_validation(path: Path):
        registry = original(path)
        target.write_bytes(second.read_bytes())
        swaps.append(path)
        return registry

    monkeypatch.setattr(rollback, "governed_registry", replaced_after_validation)
    read = rollback.read_target_manifest(target)
    assert len(swaps) == 1 and target.read_bytes() == second.read_bytes()
    assert read == expected, (read["corpus_version"], [item["id"] for item in read["items"]])


def test_the_rollback_planner_refuses_an_unreadable_target_by_its_name_and_leaves_no_snapshot(media, capsys, monkeypatch):
    # L79-9 (the lead's recheck of c320822): a --manifest that cannot be read (a missing path, a directory) is refused,
    # exit 1 and no plan, never an uncaught traceback; the refusal names the file name and the error's type only, never
    # the OS text, which holds the absolute local path. The private snapshot (R79-03) is removed after a plan and after a
    # refusal alike.
    rollback = _script("stage_assets").rollback_by_digest
    snapshots = media.tmp / "rollback-snapshots"
    snapshots.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshots))
    common = ["--service", "qcai-api", "--records", str(media.records), "--withdrawals", str(media.withdrawals),
              "--project", RECORD_PROJECT, "--region", RECORD_REGION]

    def plan(manifest: Path):
        code = rollback.main([*common, "--manifest", str(manifest)])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    code, out, err = plan(media.previous)
    assert (code, err) == (0, "") and f"  corpus_version: {media.corpus['previous']}" in out
    assert list(snapshots.iterdir()) == []
    stale = _stale_copy(media.previous, media.tmp / "stale-snapshot" / "manifest.json", media.ids["D"])
    code, out, err = plan(stale)
    assert (code, out) == (1, "") and "Rollback refused: the target manifest (manifest.json) fails corpus governance: " in err
    assert list(snapshots.iterdir()) == []
    folder = media.tmp / "a-directory.json"
    folder.mkdir()
    for path in (media.tmp / "absent" / "missing-manifest.json", folder):
        code, out, err = plan(path)
        assert (code, out) == (1, ""), path.name
        assert err.startswith(f"Rollback refused: the target manifest ({path.name}) cannot be read (") and err.endswith("Error)\n"), err
        assert str(media.tmp) not in err and str(path) not in err and "Errno" not in err, err
    assert list(snapshots.iterdir()) == []


@pytest.mark.parametrize("failure", ["setup", "write"])
@pytest.mark.parametrize("script", ["rollback_by_digest", "stage_assets", "check_asset_store"])
def test_a_snapshot_that_cannot_be_made_is_refused_by_the_inputs_name_and_leaves_no_snapshot(media, capsys, monkeypatch,
                                                                                               script, failure):
    # R79-04 (Codex's review of c35a565): a valid --manifest is read, then its private snapshot (manifest_snapshot) cannot
    # be made: the temporary folder cannot be created ("setup": the temporary directory is absent) or the copy cannot be
    # written ("write": the disk is full). That OSError escaped all three tools as a traceback naming the absolute
    # temporary path. Each tool now gives its own result for an input it cannot read (L79-9): the planner's refusal (exit
    # 1), PD-123's tools' input error (exit 2), naming the input's file name and the error's type only; nothing is
    # printed on stdout, and no snapshot is left behind.
    rollback = _script("stage_assets").rollback_by_digest
    snapshots = media.tmp / f"unavailable-snapshots-{script}-{failure}"
    snapshots.mkdir()
    attempts = []
    if failure == "setup":
        absent = snapshots / "absent"
        monkeypatch.setattr(tempfile, "tempdir", str(absent))
        original_mkdtemp = tempfile.mkdtemp

        def counted_mkdtemp(*args, **kwargs):
            attempts.append("mkdtemp")
            return original_mkdtemp(*args, **kwargs)

        monkeypatch.setattr(tempfile, "mkdtemp", counted_mkdtemp)
        hidden = (str(absent), str(snapshots), rollback.SNAPSHOT_PREFIX)
    else:
        monkeypatch.setattr(tempfile, "tempdir", str(snapshots))
        original_write = Path.write_bytes

        def full_disk(self, data):
            if self.parent.name.startswith(rollback.SNAPSHOT_PREFIX):
                attempts.append(self.parent)
                raise OSError(28, "No space left on device", str(self))
            return original_write(self, data)

        monkeypatch.setattr(Path, "write_bytes", full_disk)
        hidden = (str(snapshots), rollback.SNAPSHOT_PREFIX, "No space left", "Errno")
    if script == "rollback_by_digest":
        code = rollback.main(["--service", "qcai-api", "--records", str(media.records), "--withdrawals", str(media.withdrawals),
                              "--manifest", str(media.previous), "--project", RECORD_PROJECT, "--region", RECORD_REGION])
        captured = capsys.readouterr()
        out, err = captured.out, captured.err
        expected_code = 1
        prefix = "Rollback refused: the target manifest (manifest.json) cannot be copied to a private snapshot ("
    else:
        code, out, err = _retention(media, capsys, script, media.records)
        expected_code = 2
        prefix = f"{script}: manifest.json cannot be copied to a private snapshot ("
    assert attempts, "the snapshot was never attempted"
    assert (code, out) == (expected_code, ""), (code, out, err)
    assert err.startswith(prefix) and err.endswith("Error)\n") and err.count("\n") == 1, err
    assert err == prefix + ("FileNotFoundError" if failure == "setup" else "OSError") + ")\n", err
    assert all(text not in err for text in hidden) and str(media.tmp) not in err and "Traceback" not in err, err
    assert list(snapshots.iterdir()) == []


@pytest.mark.parametrize("which", ["current", "previous"])
@pytest.mark.parametrize("script", ["stage_assets", "check_asset_store"])
def test_pd123_tools_read_each_manifest_once(media, capsys, monkeypatch, script, which):
    # L79-8 (the lead's recheck of c320822), R79-03's class in PD-123's tools: stage_assets read --manifest three times
    # (raw for the withdrawal check and the withdrawn hashes, governed for the approvals, the version and the upload list,
    # and again in stage_media.check) and --previous-manifest twice, and check_asset_store read each twice, so a
    # replacement between reads mixed two versions. Each manifest is now read once into a private snapshot (the planner's
    # manifest_snapshot), and every later read is of that copy. Here the given path holds its release's own manifest A and
    # is replaced, right after its first read, with B, the other release's manifest, which alone is refused as not that
    # release's. The path is read once, the run is A's, whole, and no snapshot is left behind.
    first, second = (media.current, media.previous) if which == "current" else (media.previous, media.current)
    keyword = "manifest" if which == "current" else "previous"
    snapshots = media.tmp / "pd123-snapshots"
    snapshots.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(snapshots))

    def run(path: Path):
        return _retention(media, capsys, script, media.records, **{keyword: path})

    expected, other = run(first), run(second)
    assert expected[0] == 0 and "release: " in expected[1], expected  # stage_assets prints stage_media.check's lines on stderr
    assert other[:2] == (1, "") and f"the {which} manifest's corpus_version" in other[2], other
    assert list(snapshots.iterdir()) == []
    target = media.tmp / f"swapped-{script}-{which}" / "manifest.json"
    target.parent.mkdir()
    target.write_bytes(first.read_bytes())
    reads, original_bytes, original_text = [], Path.read_bytes, Path.read_text

    def replaced_after_the_first_read(read):
        def reader(self, *args, **kwargs):
            data = read(self, *args, **kwargs)
            if self == target:
                reads.append(read.__name__)
                if len(reads) == 1:
                    target.write_bytes(original_bytes(second))
            return data
        return reader

    monkeypatch.setattr(Path, "read_bytes", replaced_after_the_first_read(original_bytes))
    monkeypatch.setattr(Path, "read_text", replaced_after_the_first_read(original_text))
    swapped = run(target)
    assert reads == ["read_bytes"] and original_bytes(target) == original_bytes(second), reads
    assert swapped == expected, swapped
    assert list(snapshots.iterdir()) == []


def _check_the_rollback_outcome(rollback, records, manifest: Path, capsys, *options: str) -> list[str]:
    """Run the rollback planner for qcai-api with the target's own manifest and check its whole outcome over `records`,
    the scoped records its options select. The records decide the expected outcome (the planner's own helpers
    read them: release_pair, serving_digest, serving_route):

      - from the target on, every record of one image names one revision, or no record names a tutor_submission_keys mode (a
        history from before paid-request protection): the plan prints (exit 0). Its heading and every line of it with a
        command are the ones that the target's own record calls for, compared as whole lines;
      - a record from the target on names a second revision of an image (a settings-only revision, whose record holds no
        settings): the planner refuses (exit 1, no plan) for exactly that. Its reasons name each such record, the image's
        first record and both revisions. The whole line is compared, so no other reason and no other advice passes.

    A refused attempt counts as such a record, because it shows what served (the planner's rule). The reasons and the advice
    are worded here, never taken from the planner. In a protected history the records from the target on must show one
    verified mode: /health ok and /ready ready, with one full commit, and /ready with the revision that serves. The planner
    refuses a split after the target because it cannot verify one serving revision. Expect that exact refusal,
    including the evidence for each record. Other unverified full releases still fail this check.
    Returns the reasons expected, none for a plan."""
    (current_name, _current), (target_name, target) = rollback.release_pair(records, "qcai-api")
    entries = [next(entry for entry in record["services"] if entry["service"] == "qcai-api") for _name, record in records]
    since = [name for name, _record in records].index(target_name)
    first, reasons, modes = {}, [], []
    observations, splits = [], []
    for (name, record), entry in zip(records[since:], entries[since:]):
        image, health, ready = rollback.serving_digest(record, "qcai-api"), entry.get("health") or {}, entry.get("ready") or {}
        if image is None:
            refusal = rollback.record_kind(name, record) == "refused_attempt"
            if refusal and not any(route.get("percent") for route in entry.get("traffic", [])):
                continue
            # A single 90% route is incomplete evidence, not a canary with two measured sides.
            positive = [r for r in entry.get("traffic", []) if r.get("percent")]
            assert (rollback.is_split(record, "qcai-api") and sum(r["percent"] for r in positive) == 100
                    and len({r["revision"] for r in positive}) >= 2), f"{name} needs an expectation of its own"
            if refusal:
                splits.append(f"{name} (a refused attempt) shows qcai-api traffic that is not one revision serving 100%, "
                              "so it cannot confirm the mode that served")
            mode = health.get("tutor_submission_keys")
            assert mode in (None, "uuidv7", "replay-only")
            why = (f"{mode}, not verified (its /health, /ready and serving revision do not agree)" if mode else "no mode")
            observations.append(f"{name}: {why}")
            continue
        revision = rollback.serving_route(record, "qcai-api")["revision"]
        commit = health.get("commit")
        agree = (isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit) and commit == ready.get("commit")
                 and isinstance(revision, str) and revision.strip() == revision != "" and revision == ready.get("revision")
                 and (health.get("status"), ready.get("status")) == ("ok", "ready"))
        modes.append(health.get("tutor_submission_keys") if agree else f"{name}: not verified")
        observations.append(f"{name}: {modes[-1]}")
        first_name, first_revision = first.setdefault(image, (name, revision))
        if revision != first_revision:
            reasons.append(f"{name} serves the image of {first_name} under a new revision ({first_revision} to {revision}), a "
                           "settings change that no record holds")
    if any("tutor_submission_keys" in (entry.get("health") or {}) for entry in entries):
        assert set(modes) in ({"uuidv7"}, {"replay-only"}), f"this history needs an expectation of its own: {modes}"
        if len(observations) > len(modes):
            mismatch = ("the records from the target on do not show one verified paid-request protection mode ("
                        + "; ".join(observations) + ")")
            reasons = [*splits, mismatch, *reasons]
    else:
        reasons = []
    code = rollback.main(["--service", "qcai-api", "--manifest", str(manifest), *options])
    out, err = capsys.readouterr()
    if reasons:
        assert (code, out) == (1, ""), (code, out, err)
        assert err == (f"Rollback refused: paid-request protection: {'; '.join(reasons)}. A digest redeploy keeps the service's "
                       "current settings and a revision-name rollback restores the target revision's own, so neither is shown to "
                       "keep paid dispatch protected. Roll back by a revision name whose /health is checked live, keeping the "
                       "stored cutover marker (infra/cloudrun/deployment.md, \"Paid tutor submissions at package v11 (D-30)\")\n"), err
    else:
        assert (code, err) == (0, ""), (code, err)
        entry = next(entry for entry in target["services"] if entry["service"] == "qcai-api")
        [route] = [route for route in entry["traffic"] if route["percent"] == 100]
        lines, digest, commit = out.splitlines(), route["image_digest"].split("@")[1], entry["ready"]["commit"]
        place, mark = f"--project {target['project']} --region {target['region']}", "  # cloud write, D-05 approval"
        assert lines[0] == f"Rollback plan for qcai-api: target {target_name} (the latest is {current_name}).", out
        for line in (f"  image digest: {route['image_digest']}", f"  revision: {route['revision']}", f"  commit: {commit}",
                     f"  corpus_version: {entry['ready']['corpus_version']}",
                     f"  manifest: the target commit's corpus/public/manifest.json (git show {commit}:corpus/public/manifest.json)"):
            assert lines.count(line) == 1, (line, out)
        bound = (entry.get("verification"), entry.get("binding"), entry.get("owner_exception")) == ("fields_verified", "bound", None)
        exception = "" if bound else " --allow-unbound-provenance --owner-exception <owner approval reference>"
        assert [line for line in lines[1:] if re.search("gcloud|python|--", line) or line[:1].isdigit()] == [
            *([] if entry["ready"].get("asset_source") else [
                f"0. gcloud run services update qcai-api --update-env-vars ASSET_SOURCE=checkout {place} --quiet{mark}"]),
            f"Before step 1, read the startup probe: gcloud run services describe qcai-api {place} "
            '--format="yaml(spec.template.spec.containers[0].startupProbe)"',
            "   Only when it shows httpGet with path /startup, set the TCP probe again: gcloud run services update qcai-api "
            f"--no-traffic --startup-probe={rollback.TCP_PROBE} {place} --quiet{mark}",
            f"1. python scripts/deploy_by_digest.py --service qcai-api --commit {commit} --digest {digest} --execute --no-pin "
            f"{place}{exception}{mark}",
            f"   which runs, once its provenance gate passes: gcloud run deploy qcai-api --image {route['image_digest']} {place} "
            f"--no-traffic --tag c-{commit[:12]} --quiet{mark}",
            f"2. gcloud run services update-traffic qcai-api --to-revisions <the revision step 1 printed>=100 {place} --quiet{mark}",
            "   or, while the target revision still exists: gcloud run services update-traffic qcai-api --to-revisions "
            f"{route['revision']}=100 {place} --quiet{mark}",
            f"3. python scripts/deployment_record.py --commit {commit} {place} --backup-id <backup id> --provenance-result <the "
            "provenance result step 1 printed, saved to a file> --sbom-digest <service>=<sbom sha256> --sbom-ci-run <CI run id> "
            "--write deploy/records, then commit the record by PR (one --provenance-result per serving digest and one "
            "--sbom-digest per service, from the check_sbom.py CI output)",
        ], out
    return reasons


def _check_the_plan_at_the_current_images_release(rollback, records, source: Path, directory: Path, manifest: Path, capsys,
                                                  *options: str) -> list[str]:
    """Require a plan to the same target over the history as the current image's release left it: the deployment records of
    `records` up to the first one after the target that serves the current image. No settings-only revision of that image is
    in it. A refused attempt is left out, because it is no release: one that was recorded while the image already served,
    before the image's own deployment record, must not end this history. Copies the records from `source` to `directory`,
    runs the planner there and returns their names."""
    (_name, current), (target_name, _target) = rollback.release_pair(records, "qcai-api")
    image = rollback.serving_digest(current, "qcai-api")
    releases = [(name, record) for name, record in records if rollback.record_kind(name, record) == "deployment"]
    since = [name for name, _record in releases].index(target_name) + 1
    last = next(number for number, (_name, record) in enumerate(releases[since:], since)
                if rollback.serving_digest(record, "qcai-api") == image)
    released = releases[:last + 1]
    directory.mkdir()
    for name, _record in released:
        shutil.copy(source / name, directory / name)
    assert rollback.release_pair(released, "qcai-api")[1][0] == target_name
    reasons = _check_the_rollback_outcome(rollback, released, manifest, capsys, "--records", str(directory), *options)
    if reasons:
        # This helper removes settings-only changes. Only a recorded split may still prevent this plan.
        assert len(reasons) == 1 and reasons[0].startswith("the records from the target on do not show one verified")
        assert any(rollback.is_split(row, "qcai-api") for _, row in released[since:])
    return [name for name, _record in released]


@pytest.mark.parametrize("routes, changed, released", [
    (("a1", "b2"), (), (1, 2)),
    (("a1", "b2", "b2"), (), (1, 2)),
    (("a1", "b2", "a3"), (), (1, 2, 3)),
    (("a1", "b2", "b3"), (3,), (1, 2)),
    (("a1", "b2", "b3", "b4"), (3, 4), (1, 2)),
    (("a1", "b2", "b3", "b2"), (3,), (1, 2)),
    (("a1", "b2", "b3", "b4", "c5"), (), (1, 2, 3, 4, 5)),
    (("a1", "b2!", "b2"), (), (1, 3)),
    (("a1", "b2!", "b2", "b3!", "b3"), (4, 5), (1, 3)),
    (("a1", "a2!", "b3"), (2,), (1, 3)),
], ids=["an image release", "a second record of it", "a redeploy of the image before it", "a settings-only revision",
        "two settings-only revisions", "a return to the first revision", "an image release after two settings-only revisions",
        "a refused attempt before the image's own record", "refused attempts before both records of the image",
        "a refused attempt under a new revision of the image before it"])
def test_a_settings_only_record_gives_exactly_the_planners_refusal_and_any_other_history_a_plan(media, capsys, monkeypatch,
                                                                                               routes, changed, released):
    # The two checks of the committed records below, on histories with no settings-only record, one, two, and two that an
    # image release follows. Each route is an image (a letter) and a revision (a digit), with "!" for a refused attempt.
    # `changed` are the numbers of the records that the refusal names with a new revision. `released` are those of the
    # history at the current image's release: the last one is that release, the one before it the rollback target.
    rollback = _script("stage_assets").rollback_by_digest
    history = []
    for image, number, *refused in routes:
        record = _api_record(media.corpus["previous"], (image, 100))
        record["commit"] = f"{image}1" * 20
        if refused:
            record.update(kind="refused_attempt", ok=False)
        entry = record["services"][0]
        entry["traffic"][0]["revision"] = revision = f"qcai-api-0000{number}-syn"
        entry["ready"].update(commit=record["commit"], revision=revision)
        entry["health"] = {"status": "ok", "commit": record["commit"], "tutor_submission_keys": "uuidv7"}
        history.append(record)
    directory = _write_history(media.tmp / "settings-only-records", *history)
    records = rollback.scoped_records(rollback.load_records(directory), "qcai-api", RECORD_PROJECT, RECORD_REGION)
    names = [name for name, _record in records]
    target = released[-2]
    assert rollback.release_pair(records, "qcai-api")[1][0] == names[target - 1]
    options = ("--withdrawals", str(media.withdrawals), "--project", RECORD_PROJECT, "--region", RECORD_REGION)

    def check(checked=records, source=directory):
        return _check_the_rollback_outcome(rollback, checked, media.previous, capsys, "--records", str(source), *options)

    reasons = check()
    firsts = [next(first for first in range(target, number) if routes[first - 1][0] == routes[number - 1][0]) for number in changed]
    assert reasons == [f"{names[number - 1]} serves the image of {names[first - 1]} under a new revision (qcai-api-0000"
                       f"{routes[first - 1][1]}-syn to qcai-api-0000{routes[number - 1][1]}-syn), a settings change that no "
                       "record holds" for number, first in zip(changed, firsts)]
    assert _check_the_plan_at_the_current_images_release(rollback, records, directory, media.tmp / "released-records", media.previous,
                                                         capsys, *options) == [names[number - 1] for number in released]
    # The first check fails on any other outcome: another refusal, the right one with one more reason and, after a
    # settings-only record, a plan or one reason too few.
    for given in (["another reason"], [*reasons, "another reason"], *([[], reasons[1:]] if reasons else [])):
        with monkeypatch.context() as patched:
            patched.setattr(rollback, "paid_dispatch_problems", lambda _records, _target, given=given: given)
            with pytest.raises(AssertionError):
                check()
    # A history whose last record shows another protection mode, or one that its responses do not verify, has a second reason
    # to refuse, and so has one with a record of split traffic. The check fails on it before it runs the planner, so no
    # answer of the planner can pass (Codex's rechecks, REC-03).
    def fields(record):
        entry = record["services"][0]
        return entry["health"], entry["ready"], entry["traffic"][0]

    health, ready, route = fields(records[-1][1])
    others = [[(health, "tutor_submission_keys", "replay-only")], [(health, "tutor_submission_keys", "another mode")],
              [(health, "status", "degraded")], [(ready, "status", "starting")], [(ready, "commit", "0" * 40)],
              [(ready, "revision", "qcai-api-00009-syn")], [(part, "commit", health["commit"][:8]) for part in (health, ready)],
              [(part, "revision", route["revision"] + " ") for part in (ready, route)]]
    if routes[1] == "a2!":
        others.append([(part, "commit", "a1a1a1a1") for part in fields(records[1][1])[:2]])
    if routes[1:] == ("b2", "b2"):
        others.append([(fields(records[1][1])[2], "percent", 90)])
    for changes in others:
        with monkeypatch.context() as patched:
            for part, field, value in changes:
                patched.setitem(part, field, value)
            patched.setattr(rollback, "main", lambda _arguments: pytest.fail("the planner ran"))
            with pytest.raises(AssertionError, match="needs an expectation of its own"):
                check()
    # It fails too when only the text differs (Codex's reviews, REC-01, REC-02 and REC-04). A plan: step 1 missing, twice,
    # with the current image's digest or commit, or with that digest after the right one, which would win; the heading
    # alone; the current image in the heading, in what step 1 deploys or in the tag; the rollback by name missing or to
    # another revision; another commit in step 3. A refusal: a sentence more after its reasons, or a warning less.
    original = rollback.plan

    def check_the_text(changed_by, *checked):
        def changed(text):
            if changed_by(text) == text:  # never an AssertionError, which the check below would take for its own
                pytest.fail(f"this control changes nothing in: {text}")
            return changed_by(text)

        def plan(*given):
            try:
                return changed("\n".join(original(*given))).split("\n")
            except rollback.RollbackRefused as refusal:
                raise rollback.RollbackRefused(changed(str(refusal))) from None

        with monkeypatch.context() as patched:
            patched.setattr(rollback, "plan", plan)
            with pytest.raises(AssertionError):
                check(*checked)

    served, serves = (routes[number - 1][0] for number in released[-2:])
    step = re.compile("^1\\. .*\n", re.MULTILINE)
    for changed_by in (
        lambda text: step.sub("", text),
        lambda text: step.sub(lambda line: line[0] * 2, text),
        lambda text: text.replace(f"--digest sha256:{served * 64}", f"--digest sha256:{serves * 64}"),
        lambda text: step.sub(lambda line: line[0].replace(f"{served}1" * 20, f"{serves}1" * 20), text),
        lambda text: step.sub(lambda line: line[0].replace("  # ", f" --digest sha256:{serves * 64}  # "), text),
        lambda text: text[:text.index("Steps (")] + "Plan only. Nothing was run.",
        lambda text: text.replace(f"@sha256:{served * 64}\n", f"@sha256:{serves * 64}\n"),
        lambda text: text.replace(f"@sha256:{served * 64} --project", f"@sha256:{serves * 64} --project"),
        lambda text: re.sub("--to-revisions qcai-api-[0-9]+-syn=100", "--to-revisions qcai-api-preview=100", text),
        lambda text: re.sub("   or, while the target revision .*\n", "", text),
        lambda text: text.replace("3. python scripts/deployment_record.py --commit ", "3. python scripts/deployment_record.py --commit 0"),
        lambda text: text.replace(f"--tag c-{f'{served}1' * 6}", f"--tag c-{f'{serves}1' * 6}"),
    ):
        check_the_text(changed_by, [pair for pair in records if pair[0] in {names[number - 1] for number in released}],
                       media.tmp / "released-records")
    for before, after in ((" Roll back by", " The records are complete. Roll back by"), (", keeping the stored cutover marker", ""),
                          (" A digest redeploy keeps", " Any redeploy keeps")) if reasons else ():
        check_the_text(lambda text, before=before, after=after: text.replace(before, after))
    # From before paid-request protection (no record names a mode), the same history is planned.
    for record in history:
        del record["services"][0]["health"]["tutor_submission_keys"]
    unprotected = _write_history(media.tmp / "unprotected-records", *history)
    assert check(rollback.scoped_records(rollback.load_records(unprotected), "qcai-api", RECORD_PROJECT, RECORD_REGION),
                 unprotected) == []


def test_every_committed_release_manifest_passes_the_governed_read_and_the_rollback_target_still_plans(tmp_path, capsys):
    # R79-01 and L79-2 (SC-11D-32): the governed read refuses no committed release. Every committed deployment record that
    # is a release of qcai-api (one route serving 100%) and names its corpus_version: that commit's manifest, read from git,
    # passes corpus governance with the recorded corpus_version, as PD-123's tools and the planner read it. The planner's
    # outcome over all records, with the target's own manifest, is the one that they call for: a plan, or exactly the
    # refusal of a settings change or an intervening canary (_check_the_rollback_outcome). At the first release of
    # the current image a settings change is absent, but the split still blocks a protected digest plan
    # (_check_the_plan_at_the_current_images_release). A missing commit fails in a full clone and whenever
    # QCAI_REQUIRE_BASE_COMPARISON=1. Only an optional comparison in a shallow checkout may skip.
    stage = _script("stage_assets")
    rollback = stage.rollback_by_digest
    records = rollback.scoped_records(rollback.load_records(rollback.DEFAULT_RECORDS), "qcai-api", rollback.DEFAULT_PROJECT,
                                      rollback.DEFAULT_REGION)

    def committed_manifest(commit: str) -> Path:
        target = tmp_path / commit / "manifest.json"
        if not target.exists():
            blob = subprocess.run(["git", "cat-file", "blob", f"{commit}:corpus/public/manifest.json"], cwd=REPO_ROOT,
                                  capture_output=True, timeout=120)
            if blob.returncode != 0:
                shallow = subprocess.check_output(
                    ["git", "rev-parse", "--is-shallow-repository"], cwd=REPO_ROOT, text=True
                ).strip() == "true"
                message = f"commit {commit[:12]} is not in this checkout"
                if not shallow or os.environ.get("QCAI_REQUIRE_BASE_COMPARISON") == "1":
                    pytest.fail(message)
                pytest.skip(message + " (a shallow clone)")
            target.parent.mkdir(parents=True)
            target.write_bytes(blob.stdout)
        return target

    checked = {}
    for name, record in records:
        version = rollback.recorded_corpus_version(record, "qcai-api")
        if (version is None or rollback.record_kind(name, record) != "deployment"
                or rollback.serving_route(record, "qcai-api") is None):
            continue
        manifest = committed_manifest(rollback.service_commit(name, record, "qcai-api"))
        assert rollback.read_target_manifest(manifest)["corpus_version"] == version, name
        assert stage.governed_manifest(manifest, "previous").corpus_version == version, name
        checked[name] = version
    assert len(checked) >= 12, checked
    source = rollback.DEFAULT_RECORDS
    deployments = [(i, name, row) for i, (name, row) in enumerate(records)
                   if rollback.record_kind(name, row) == "deployment"]
    _, newest, row = deployments[-1]
    if rollback.is_split(row, "qcai-api"):
        assert rollback.main(["--service", "qcai-api", "--records", str(source)]) == 1
        out, err = capsys.readouterr()
        assert not out and err == (f"Rollback refused: the current release is ambiguous: {newest}, the newest deployment "
                                   "record, has no single serving digest for qcai-api\n")
        end = next(i for i, _, row in reversed(deployments) if rollback.serving_route(row, "qcai-api"))
        records = records[:end + 1]
        source = tmp_path / "last-full"
        source.mkdir()
        for name, _ in records:
            shutil.copy(rollback.DEFAULT_RECORDS / name, source / name)
    _current, (target_name, target) = rollback.release_pair(records, "qcai-api")
    manifest = committed_manifest(rollback.service_commit(target_name, target, "qcai-api"))
    _check_the_rollback_outcome(rollback, records, manifest, capsys, "--records", str(source))
    _check_the_plan_at_the_current_images_release(rollback, records, source, tmp_path / "records", manifest, capsys)


# --- C4: withdrawals in governance, the media store and the validator (PD-117; SC-11D-4, SC-11D-9, SC-11D-20, SC-11D-23) ---
# A withdrawn item is unservable in every mode: the asset routes, the catalogue and the media store. Retrieval, citation and
# transcripts keep reading approved_items (SC-11D-20), and source_assets_approved still counts it. Every fixture that writes
# its own manifest shares the committed, empty list, so none of them changes.

from fastapi import HTTPException  # noqa: E402

from app.core import corpus_governance  # noqa: E402
from app.core.config import MEDIA_STORE_VIDEO_NAMES, Settings  # noqa: E402
from app.core.corpus_governance import CorpusGovernanceError, CorpusRegistry, current_withdrawals  # noqa: E402
from app.core.media_store import MediaStore, object_path  # noqa: E402
from app.core.source_assets import legacy_source_asset_id  # noqa: E402

API_ROOT = REPO_ROOT / "apps" / "api"
V02, V05, V14 = "Industry Use Cases.mp4", "Quantum Computing and Artificial Intelligence 2025.mp4", MEDIA_STORE_VIDEO_NAMES[1]
# The guest-token signing secret of these tests, assembled at run time: synthetic, never a credential.
GUEST_SECRET = hashlib.sha256(b"phase 11 slice 11-D media delivery tests").hexdigest()
D11_MARKER = "D11-JSON "


def _bytes(name: str) -> bytes:
    return f"synthetic media object for {name}\n".encode("utf-8")


def _listing_entry(item_id: str, sha256: str) -> dict:
    return {"item_id": item_id, "sha256": sha256, "basis": "D-16(b)", "withdrawn_on": "2026-12-06"}


ASSET_STORE_KEYS = ["mode", "verify", "approved", "present", "missing", "verified", "unverified", "mismatched", "withdrawn"]


def _block(mode: str, verify: str, approved: int, present: int, missing: int, *, withdrawn: int = 0, verified: int = 0,
           unverified: int = 0, mismatched: int = 0) -> dict:
    """/ready slis.asset_store as PD-118 orders it."""
    return {"mode": mode, "verify": verify, "approved": approved, "present": present, "missing": missing, "verified": verified,
            "unverified": unverified, "mismatched": mismatched, "withdrawn": withdrawn}


def _cached(monkeypatch, *entries: dict) -> None:
    """The process's withdrawals list as start-up would have cached it (the file itself is the committed one)."""
    monkeypatch.setattr(corpus_governance, "_WITHDRAWALS", tuple(entries))


def _item_sha(manifest: Path, name: str) -> tuple[str, str]:
    item = next(item for item in json.loads(manifest.read_text(encoding="utf-8"))["items"] if item["asset_filenames"][:1] == [name])
    return item["id"], item["sha256"]


def test_the_withdrawals_list_is_read_once_per_process_and_no_registry_reads_it_again(monkeypatch, tmp_path):
    monkeypatch.setattr(corpus_governance, "_WITHDRAWALS", None)
    reads = []
    real = withdrawals_module.load_withdrawals_file
    monkeypatch.setattr(withdrawals_module, "load_withdrawals_file", lambda path: reads.append(path) or real(path))
    assert current_withdrawals() == () and [path.name for path in reads] == ["withdrawals.json"]
    registries = [CorpusRegistry(Settings(_env_file=None)) for _ in range(3)]
    assert len(reads) == 1 and all(registry.withdrawals == () for registry in registries)
    # After start-up has read it, a registry built later reads no file: a list removed or broken since then cannot make a
    # route answer 500.
    monkeypatch.setattr(withdrawals_module, "withdrawals_path", lambda: tmp_path / "gone.json")
    assert CorpusRegistry(Settings(_env_file=None)).withdrawals == () and len(reads) == 1


@pytest.mark.parametrize("text", [None, "[]", '{"schema_version": "1.0", "withdrawn": []}', "{not json"])
def test_a_missing_or_malformed_list_refuses_every_registry_and_is_never_cached(monkeypatch, tmp_path, text):
    path = tmp_path / "withdrawals.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(corpus_governance, "_WITHDRAWALS", None)
    monkeypatch.setattr(withdrawals_module, "withdrawals_path", lambda: path)
    for settings in (Settings(_env_file=None), Settings(_env_file=None, environment="production", enforce_corpus_governance=True)):
        with pytest.raises(CorpusGovernanceError, match=r"^withdrawals list: withdrawals\.json[ :]"):
            CorpusRegistry(settings)
    assert corpus_governance._WITHDRAWALS is None
    path.write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    assert current_withdrawals() == () and corpus_governance._WITHDRAWALS == ()


def _checkout_settings(tmp_path: Path, manifest: Path, **extra) -> Settings:
    assets = tmp_path / "assets"
    assets.mkdir(exist_ok=True)
    for name in (V02, V05):
        (assets / name).write_bytes(_bytes(name))
    return Settings(_env_file=None, corpus_manifest_path=str(manifest), source_assets_root=str(assets), **extra)


@pytest.mark.parametrize("governed", [True, False], ids=["enforced", "development"])
def test_a_listed_item_is_404_by_name_and_by_id_under_checkout_and_leaves_the_catalogue(monkeypatch, tmp_path, governed):
    import app.api.routes.assets as assets
    from app.main import _approved_source_assets
    from app.services.content_assembler import CourseStore

    manifest = _media_manifest(tmp_path / "manifest.json", {name: _bytes(name) for name in (V02, V05)})
    extra = {"environment": "production", "enforce_corpus_governance": True,
             "allowed_origins": ["https://qantumlearn.academy"]} if governed else {}
    settings = _checkout_settings(tmp_path, manifest, **extra)
    monkeypatch.setattr(assets, "get_settings", lambda: settings)
    item_id, _sha = _item_sha(manifest, V05)
    _cached(monkeypatch, _listing_entry(item_id, "e" * 64))
    registry = CorpusRegistry(settings)
    assert registry.is_withdrawn(V05) and not registry.is_withdrawn(V02) and not registry.is_servable_asset(V05)
    for refused in (lambda: assets._resolve_asset_path(V05), lambda: assets._resolve_asset_path_by_id(item_id),
                    lambda: assets._resolve_asset_path_by_id(legacy_source_asset_id(V05))):
        with pytest.raises(HTTPException) as error:
            refused()
        assert (error.value.status_code, error.value.detail) == (404, "Source asset is not approved for public service.")
    assert assets._resolve_asset_path(V02)[1] == V02
    # Not listed in the catalogue; still approved, so source_assets_approved and the index inputs keep it (SC-11D-20).
    listed = {asset.filename for asset in CourseStore(settings).overview.source_assets}
    assert V05 not in listed and V02 in listed
    assert {item.item_id for item in registry.approved_items} >= {item_id} and registry.is_indexable(V05)
    if governed:
        monkeypatch.setattr("app.main.settings", settings)
        assert _approved_source_assets() == 2
        assert [item.item_id for item in registry.withdrawn_approved()] == [item_id]


def test_a_listed_sha256_withdraws_an_item_under_another_id(monkeypatch, tmp_path):
    manifest = _media_manifest(tmp_path / "manifest.json", {V02: _bytes(V02)})
    _item_id, sha = _item_sha(manifest, V02)
    _cached(monkeypatch, _listing_entry("re-ingested-video", sha))
    registry = CorpusRegistry(_checkout_settings(tmp_path, manifest, environment="production", enforce_corpus_governance=True,
                                                 allowed_origins=["https://qantumlearn.academy"]))
    assert registry.is_withdrawn(V02) and not registry.is_servable_asset(V02) and registry.withdrawn_approved()
    # Without a manifest no file maps to an item, so the list cannot apply (a development-only build that approves nothing).
    bare = CorpusRegistry(Settings(_env_file=None, corpus_manifest_path=str(tmp_path / "absent.json")))
    assert bare.manifest_path is None and not bare.is_withdrawn(V02)


def _manifest_1_0(path: Path, *items: tuple[str, bool]) -> Path:
    """A schema 1.0 manifest (still read, never written; its loader does not refuse a repeated file name) whose items each
    name V05."""
    rows = [{"id": item_id, "version": "1", "source": "synthetic", "license": "synthetic", "permitted_use": "public_service",
             "public_service": approved, "asset_filenames": [V05]} for item_id, approved in items]
    path.write_text(json.dumps({"schema_version": "1.0", "items": rows}), encoding="utf-8")
    return path


@pytest.mark.parametrize("governed", [True, False], ids=["enforced", "development"])
@pytest.mark.parametrize("order", ["unapproved-first", "listed-first"])
def test_a_file_two_items_of_a_1_0_manifest_name_is_withdrawn_when_either_item_is_listed(monkeypatch, tmp_path, governed, order):
    # PD-117: a listed item is unservable in every mode. The withdrawal check reads every item naming the file, as
    # is_public_asset and withdrawn_approved do, never only the first one.
    items = [("unapproved-copy", False), ("listed-video", True)]
    manifest = _manifest_1_0(tmp_path / "manifest.json", *(items if order == "unapproved-first" else items[::-1]))
    extra = {"environment": "production", "enforce_corpus_governance": True,
             "allowed_origins": ["https://qantumlearn.academy"]} if governed else {}
    settings = _checkout_settings(tmp_path, manifest, **extra)
    _cached(monkeypatch)
    assert CorpusRegistry(settings).is_servable_asset(V05)
    _cached(monkeypatch, _listing_entry("listed-video", "e" * 64))
    registry = CorpusRegistry(settings)
    assert registry.is_withdrawn(V05) and not registry.is_servable_asset(V05)
    assert [item.item_id for item in registry.withdrawn_approved()] == ["listed-video"]


# Start-up and /ready in a fresh process: the driver points the withdrawals list at a temporary file before the app is
# imported (the path is code-relative and never a setting), then reads /ready and requests assets.
D11_PROBE = """
import json, os, sys
from pathlib import Path
import app.core.withdrawals as withdrawals
withdrawals.withdrawals_path = lambda: Path(os.environ["D11_WITHDRAWALS"])
from fastapi.testclient import TestClient
from app.main import app
requests = json.loads(os.environ["D11_REQUESTS"])
out = {"responses": []}
with TestClient(app, base_url="https://qantumlearn.academy") as client:
    if os.environ.get("D11_JOIN"):
        import app.main as main
        from app.core.media_store import get_media_store
        assert get_media_store(main.settings).join_verification(60)
    if os.environ.get("D11_COUNT"):
        import app.main as main_module
        fields = main_module._build_fields()
        main_module._build_fields = lambda: fields
        built, real = [], main_module.get_corpus_registry
        main_module.get_corpus_registry = lambda settings: built.append(1) or real(settings)
    ready = client.get("/ready")
    out["ready"] = {"status_code": ready.status_code, "body": ready.json()}
    if os.environ.get("D11_COUNT"):
        out["registries"] = len(built)
    for method, path in requests:
        response = client.request(method, path, headers={"range": "bytes=0-3"}, cookies={"qcai_guest_token": os.environ["D11_GUEST"]})
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else None
        out["responses"].append({"status_code": response.status_code, "detail": detail,
                                 "retry_after": response.headers.get("retry-after")})
print("D11-JSON " + json.dumps(out), flush=True)
"""


def _probe(database_url: str, tmp_path: Path, withdrawals: Path, *, manifest: Path | None = None, media_root: Path | None = None,
           requests=(), expect_start: bool = True, **env: str) -> tuple[dict | None, str]:
    import time
    from uuid import uuid4

    from app.core.guest_tokens import issue_guest_token

    base = {key: value for key, value in os.environ.items()
            if key not in {"TEST_DATABASE_URL", "ENFORCE_CORPUS_GOVERNANCE", "ENABLE_DEMO_AUTH", "ENVIRONMENT", "K_REVISION",
                           "CONFIG_PACKAGE_PATH", "SOURCE_ASSETS_ROOT", "CORPUS_MANIFEST_PATH", "ASSET_SOURCE", "SOURCE_MEDIA_ROOT",
                           "MANIFEST_DRIFT_CHECK", "TRANSCRIPT_POLICY", "MEDIA_VERIFY"}}
    assets = tmp_path / "empty-assets"
    assets.mkdir(parents=True, exist_ok=True)
    base.update({"DATABASE_URL": database_url, "SOURCE_ASSETS_ROOT": str(assets), "GUEST_TOKEN_SECRET": GUEST_SECRET,
                 "ALLOWED_ORIGINS": "https://qantumlearn.academy", "PYTHONUNBUFFERED": "1", "D11_WITHDRAWALS": str(withdrawals),
                 "D11_REQUESTS": json.dumps(list(requests)),
                 "D11_GUEST": issue_guest_token(GUEST_SECRET, f"guest-{uuid4()}", int(time.time()))})
    if media_root is not None:
        base.update({"ENVIRONMENT": "production", "ENFORCE_CORPUS_GOVERNANCE": "true", "ASSET_SOURCE": "mount",
                     "SOURCE_MEDIA_ROOT": str(media_root), "CORPUS_MANIFEST_PATH": str(manifest)})
    else:
        base.update({"ENVIRONMENT": "development"})
    base.update(env)
    completed = subprocess.run([sys.executable, "-c", D11_PROBE], cwd=API_ROOT, env=base, capture_output=True, text=True, timeout=300)
    output = completed.stdout + completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line.startswith(D11_MARKER)]
    if not expect_start:
        assert completed.returncode != 0 and not lines, output[-2000:]
        return None, output
    assert completed.returncode == 0 and len(lines) == 1, output[-3000:]
    return json.loads(lines[0][len(D11_MARKER):]), output


def _log_lines(output: str, event: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{") and f'"event": "{event}"' in line]


def _mount_fixture(tmp_path: Path, names=(V02, V05, V14)) -> tuple[Path, Path]:
    from app.core.media_store import object_path

    objects = {name: _bytes(name) for name in names}
    manifest = _media_manifest(tmp_path / "corpus" / "public" / "manifest.json", objects)
    root = tmp_path / "media-mount"
    for data in objects.values():
        path = object_path(root, hashlib.sha256(data).hexdigest())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return manifest, root


def _store_and_drift(monkeypatch, settings: Settings, checkout: Path, *entries: dict):
    _cached(monkeypatch, *entries)
    registry = CorpusRegistry(settings)
    store = MediaStore(settings, registry)
    report = store.open()
    return store, report, registry.drift_report(checkout, "fast", settings=settings, media_store=store)


def test_under_mount_a_listed_object_is_withdrawn_never_listed_and_never_counted_absent(monkeypatch, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    item_id, _sha = _item_sha(manifest, V05)
    settings = Settings(_env_file=None, environment="production", enforce_corpus_governance=True, corpus_manifest_path=str(manifest),
                        allowed_origins=["https://qantumlearn.academy"], asset_source="mount", source_media_root=str(root))
    checkout = tmp_path / "no-checkout"
    checkout.mkdir()
    _store, control, unlisted = _store_and_drift(monkeypatch, settings, checkout)
    assert (control.approved, control.present, control.missing, control.withdrawn) == (3, 3, (), ())
    # A withdrawn object gets its state before any stat: one the bucket still holds at another size never stops start-up.
    object_path(root, _sha).write_bytes(_bytes(V05) + b"changed")
    store, report, drift = _store_and_drift(monkeypatch, settings, checkout, _listing_entry(item_id, "e" * 64))
    assert (report.approved, report.present, report.missing, report.withdrawn) == (3, 2, (), (item_id,))
    assert store.lookup(V05) is None and [media.filename for media in store.present_objects()] == [
        media.filename for media in _store.present_objects() if media.filename != V05]
    # Present in the bucket but withdrawn: neither checked nor absent (the documents of the empty checkout are absent in both).
    assert (drift.checked, drift.absent, drift.drifted) == (unlisted.checked - 1, unlisted.absent, ())


def test_under_mount_a_listed_present_object_is_404_counted_and_logged_once(fresh_database_url, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    item_id, _sha = _item_sha(manifest, V05)
    withdrawals = tmp_path / "withdrawals.json"
    withdrawals.write_text(json.dumps({"schema_version": "1.0", "withdrawals": [_listing_entry(item_id, "e" * 64)]}), encoding="utf-8")
    result, output = _probe(fresh_database_url, tmp_path, withdrawals, manifest=manifest, media_root=root, requests=[
        ["GET", f"/source-assets/{V05}"], ["GET", f"/source-assets/by-id/{item_id}"],
        ["GET", f"/source-assets/by-id/{legacy_source_asset_id(V05)}"], ["GET", f"/source-assets/{V02}"]])
    assert [(r["status_code"], r["detail"]) for r in result["responses"]] == [
        (404, "Source asset is not approved for public service.")] * 3 + [(206, None)]
    body = result["ready"]["body"]
    # The catalogue lists the two others; the manifest still approves three (SC-11D-9: start-up continues).
    assert (body["source_assets"], body["source_assets_approved"]) == (2, 3)
    assert body["media_store"] == {"approved": 3, "present": 2, "missing": 0}
    assert body["slis"]["asset_store"] == _block("mount", "size", 3, 2, 0, withdrawn=1)
    assert body["slis"]["manifest_drift"]["drifted"] == 0 and not _log_lines(output, "media.object_missing")
    lines = _log_lines(output, "asset_store.withdrawn_approved")
    assert len(lines) == 1 and lines[0]["item_id"] == item_id and lines[0]["severity"] == "ERROR"
    assert str(root) not in json.dumps(lines[0]) and "media/sha256" not in json.dumps(lines[0])


def test_a_development_start_up_withholds_a_listed_item_and_logs_nothing(fresh_database_url, tmp_path):
    # The committed manifest approves the item; a development build with an empty checkout neither serves nor logs it (the
    # SEV-1 line is a governed start-up's alone).
    item = next(item for item in json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))["items"] if item["public_service"])
    withdrawals = tmp_path / "withdrawals.json"
    withdrawals.write_text(json.dumps({"schema_version": "1.0", "withdrawals": [_listing_entry(item["id"], "e" * 64)]}), encoding="utf-8")
    result, output = _probe(fresh_database_url, tmp_path, withdrawals, requests=[["GET", f"/source-assets/by-id/{item['id']}"]])
    assert [(r["status_code"], r["detail"]) for r in result["responses"]] == [(404, "Source asset is not approved for public service.")]
    assert not _log_lines(output, "asset_store.withdrawn_approved")


@pytest.mark.parametrize("governed", [True, False], ids=["mount", "development-checkout"])
@pytest.mark.parametrize("text", [None, '{"schema_version": "1.0"}'], ids=["missing", "malformed"])
def test_a_missing_or_malformed_list_refuses_start_up_in_every_mode(fresh_database_url, tmp_path, governed, text):
    withdrawals = tmp_path / "withdrawals.json"
    if text is not None:
        withdrawals.write_text(text, encoding="utf-8")
    manifest, root = _mount_fixture(tmp_path) if governed else (None, None)
    _result, output = _probe(fresh_database_url, tmp_path, withdrawals, manifest=manifest, media_root=root, expect_start=False)
    assert "withdrawals list: withdrawals.json" in output


VALIDATE_DRIVER = """
import json, os, sys
from pathlib import Path
sys.path[:0] = [os.environ["D11_REPO"], os.environ["D11_API"]]
import app.core.withdrawals as withdrawals
withdrawals.withdrawals_path = lambda: Path(os.environ["D11_WITHDRAWALS"])
import importlib.util
spec = importlib.util.spec_from_file_location("validate_corpus", Path(os.environ["D11_REPO"]) / "scripts" / "validate_corpus.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(module.main(["--check-public-assets", *json.loads(os.environ.get("D11_ARGS", "[]"))]))
"""


def _validate(withdrawals: Path, *args: str, **extra: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key not in {"CORPUS_MANIFEST_PATH", "ENVIRONMENT", "ENFORCE_CORPUS_GOVERNANCE"}}
    env.update({"D11_REPO": str(REPO_ROOT), "D11_API": str(API_ROOT), "D11_WITHDRAWALS": str(withdrawals), "PYTHONDONTWRITEBYTECODE": "1",
                "D11_ARGS": json.dumps(args), **extra})
    return subprocess.run([sys.executable, "-c", VALIDATE_DRIVER], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=600)


def test_validate_corpus_refuses_a_manifest_approving_a_listed_item_and_a_missing_or_malformed_list(tmp_path):
    withdrawals = tmp_path / "withdrawals.json"
    withdrawals.write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    assert _validate(withdrawals).returncode == 0
    item = next(item for item in json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))["items"] if item["public_service"])
    for entry in (_listing_entry(item["id"], "e" * 64), _listing_entry("re-ingested-video", item["sha256"])):
        withdrawals.write_text(json.dumps({"schema_version": "1.0", "withdrawals": [entry]}), encoding="utf-8")
        completed = _validate(withdrawals)
        assert completed.returncode == 1
        assert (f"{item['id']}: approved in the manifest but listed in corpus/public/withdrawals.json; withdraw the approval in "
                "the manifest and the licence register in the same pull request") in completed.stderr
    for text in (None, "[]"):
        withdrawals.unlink(missing_ok=True)
        if text is not None:
            withdrawals.write_text(text, encoding="utf-8")
        completed = _validate(withdrawals)
        assert completed.returncode == 1, completed.stderr[-500:]
        assert "Cannot check the corpus without its withdrawals list (PD-117): withdrawals list: withdrawals.json" in completed.stderr


def test_validate_corpus_refuses_a_register_row_still_approving_a_withdrawn_or_unapproved_item(tmp_path):
    # SC-11D-20: a withdrawal withdraws the manifest approval and the licence-register row in one pull request. With the
    # manifest half done and the register row still approving public service, the check fails; it passes once both are.
    import csv

    manifest = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    item = next(entry for entry in manifest["items"] if entry["public_service"])
    item["public_service"] = False
    manifest["corpus_version"] = compute_corpus_version(manifest["items"], manifest["span_scheme"])
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with (REPO_ROOT / "corpus" / "license-register.csv").open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        header, rows = reader.fieldnames, list(reader)
    assert [row["public_service"] for row in rows if row["item_id"] == item["id"]] == ["true"]

    def register(public_service: str) -> Path:
        path = tmp_path / f"register-{public_service}.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            writer.writerows({**row, "public_service": public_service} if row["item_id"] == item["id"] else row for row in rows)
        return path

    withdrawals = tmp_path / "withdrawals.json"
    listed = json.dumps({"schema_version": "1.0", "withdrawals": [_listing_entry(item["id"], "e" * 64)]})
    # A re-ingest listed by the content sha256 under another id withdraws the item, so its register row too.
    by_sha256 = json.dumps({"schema_version": "1.0", "withdrawals": [_listing_entry("re-ingested-video", item["sha256"])]})
    still = (f"{item['id']}: listed in corpus/public/withdrawals.json but its register row still approves public service; "
             "withdraw the approval in the manifest and the licence register in the same pull request")
    cases = ((listed, "true", still), (by_sha256, "true", still),
             (EMPTY_FILE_TEXT, "true", f"{item['id']} {item['version']}: the register row approves public service, but the "
                                       "manifest does not approve the item"),
             (listed, "false", None), (EMPTY_FILE_TEXT, "false", None))
    for text, public_service, problem in cases:
        withdrawals.write_text(text, encoding="utf-8")
        completed = _validate(withdrawals, "--register", str(register(public_service)), CORPUS_MANIFEST_PATH=str(manifest_path))
        assert completed.returncode == (1 if problem else 0), completed.stderr[-500:]
        assert (problem in completed.stderr) if problem else "register row" not in completed.stderr


def test_the_withdrawn_approved_event_is_registered_alerted_at_sev1_and_in_the_11d_observability_section():
    from app.core import log_events

    assert log_events.EVENTS["asset_store.withdrawn_approved"] == frozenset({"item_id"})
    keys = list(log_events.EVENTS)
    assert keys.index("asset_store.withdrawn_approved") == keys.index("transcripts.state_rejected") + 1
    metrics = json.loads((REPO_ROOT / "infra" / "monitoring" / "metrics" / "events.json").read_text(encoding="utf-8"))["metrics"]
    alerts = json.loads((REPO_ROOT / "infra" / "monitoring" / "alerts" / "events.json").read_text(encoding="utf-8"))["alerts"]
    event_filter = 'jsonPayload.event="asset_store.withdrawn_approved"'
    assert [metric["filter"] for metric in metrics if metric["id"] == "asset-store-withdrawn-approved"] == [event_filter]
    alert = next(alert for alert in alerts if alert["id"] == "asset-store-withdrawn-approved")
    assert (alert["severity"], alert["notification"]) == ("SEV-1", "sev1-page")
    assert [condition["filter"] for condition in alert["conditions"]] == [event_filter]
    assert (REPO_ROOT / alert["runbook"]).is_file()
    observability = (REPO_ROOT / "infra" / "cloudrun" / "observability.md").read_text(encoding="utf-8")
    section = observability.split("\n## Phase 11 media (slice 11-D)\n", 1)[1].split("\n## ", 1)[0]
    assert f"`{event_filter}`" in section and "`asset-store-withdrawn-approved`" in section


# --- C5: per-instance verification behind MEDIA_VERIFY (design E14c; PD-114; SC-11D-10, SC-11D-11, SC-11D-16) ---
# "size" (the default) is V-1's behaviour byte for byte (test_video_serving.py runs under it unchanged); "sha256" hashes
# each present object once per instance in one background thread. A test that drives the thread injects the hasher
# (app.core.manifest_v2.file_sha256_and_size, the one both the thread and drift_report call), so the order is
# deterministic.

import threading  # noqa: E402

from starlette.requests import Request  # noqa: E402

from app.core import manifest_v2  # noqa: E402
from app.core.media_store import get_media_store  # noqa: E402


def _mount_settings_c5(manifest: Path, root: Path, **extra) -> Settings:
    return Settings(_env_file=None, environment="production", enforce_corpus_governance=True, corpus_manifest_path=str(manifest),
                    allowed_origins=["https://qantumlearn.academy"], asset_source="mount", source_media_root=str(root), **extra)


class _Hasher:
    """The thread's hasher, counted; while gated, each call waits until the test opens the gate."""

    def __init__(self, gated: bool = False):
        self.real = manifest_v2.file_sha256_and_size
        self.calls: list[str] = []
        self.threads: list[int | None] = []
        self.gate = threading.Event()
        if not gated:
            self.gate.set()

    def __call__(self, path, **kwargs):
        self.calls.append(Path(path).name)
        self.threads.append(threading.get_ident())
        assert self.gate.wait(30), "the test never opened the gate"
        return self.real(path, **kwargs)


def _verify_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "media-verify"]


def test_media_verify_defaults_to_size_and_size_starts_no_thread_and_hashes_nothing(monkeypatch, tmp_path):
    assert Settings.model_fields["media_verify"].default == "size" and Settings(_env_file=None).media_verify == "size"
    manifest, root = _mount_fixture(tmp_path)
    hasher = _Hasher()
    monkeypatch.setattr(manifest_v2, "file_sha256_and_size", hasher)
    before = len(_verify_threads())
    store = MediaStore(_mount_settings_c5(manifest, root))
    store.open()
    assert store.verification_thread is None and len(_verify_threads()) == before and hasher.calls == []
    media, state = store.serve_state(V02)
    assert media is not None and state == "present"
    assert store.counts() == {"approved": 3, "present": 3, "missing": 0, "verified": 0, "unverified": 0, "mismatched": 0,
                              "withdrawn": 0}


def _route_settings(monkeypatch, settings: Settings):
    import app.api.routes.assets as assets

    monkeypatch.setattr(assets, "get_settings", lambda: settings)
    return assets


def test_under_sha256_an_object_is_503_with_retry_after_until_verified_then_206(monkeypatch, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    hasher = _Hasher(gated=True)
    monkeypatch.setattr(manifest_v2, "file_sha256_and_size", hasher)
    settings = _mount_settings_c5(manifest, root, media_verify="sha256")
    assets = _route_settings(monkeypatch, settings)
    store = get_media_store(settings)
    try:
        store.open()
        assert store.verification_thread is not None and store.verification_thread.name == "media-verify"
        with pytest.raises(HTTPException) as waiting:
            assets._resolve_asset_path(V02)
        assert (waiting.value.status_code, waiting.value.detail, waiting.value.headers) == (
            503, "Source asset is being verified.", {"Retry-After": "30"})
        counts = store.counts()
        assert (counts["present"], counts["verified"], counts["unverified"], counts["mismatched"]) == (3, 0, 3, 0)
        # The catalogue and the drift check still see the present objects while none is verified (lookup keeps V-1's meaning).
        assert store.lookup(V02) is not None and len(store.present_objects()) == 3
    finally:
        hasher.gate.set()
    assert store.join_verification(30)
    counts = store.counts()
    assert (counts["verified"], counts["unverified"], counts["mismatched"]) == (3, 0, 0)
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"range", b"bytes=0-3")]})
    response = assets._serve_source_asset(assets._resolve_asset_path(V02), request)
    assert response.status_code == 206
    # Each present object is hashed once, in manifest order, by one thread: the store's own, never the caller's.
    items = json.loads(manifest.read_text(encoding="utf-8"))["items"]
    in_order = [entry["sha256"] for entry in items if entry["public_service"]]
    assert len(in_order) == 3 and hasher.calls == [object_path(root, sha).name for sha in in_order]
    assert hasher.threads == [store.verification_thread.ident] * 3 and threading.get_ident() not in hasher.threads


def test_a_missing_object_stays_v1_under_sha256_and_is_never_hashed(monkeypatch, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    object_path(root, hashlib.sha256(_bytes(V14)).hexdigest()).unlink()
    hasher = _Hasher()
    monkeypatch.setattr(manifest_v2, "file_sha256_and_size", hasher)
    settings = _mount_settings_c5(manifest, root, media_verify="sha256")
    assets = _route_settings(monkeypatch, settings)
    store = get_media_store(settings)
    report = store.open()
    assert store.join_verification(30) and report.missing == (_item_sha(manifest, V14)[0],)
    assert store.serve_state(V14) == (None, "missing") and len(hasher.calls) == 2
    with pytest.raises(HTTPException) as missing:
        assets._resolve_asset_path(V14)
    assert (missing.value.status_code, missing.value.detail) == (404, "Source asset not found.")
    counts = store.counts()
    assert (counts["present"], counts["missing"], counts["verified"]) == (2, 1, 2)


def test_drift_counts_under_sha256_equal_size_and_full_reads_each_object_twice(monkeypatch, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    checkout = tmp_path / "no-checkout"
    checkout.mkdir()
    reports = {}
    for verify in ("size", "sha256"):
        hasher = _Hasher(gated=True)
        monkeypatch.setattr(manifest_v2, "file_sha256_and_size", hasher)
        settings = _mount_settings_c5(manifest, root, media_verify=verify)
        store = MediaStore(settings)
        try:
            store.open()
            # While every object is unverified, no object is absent and none drifts.
            drift = store.registry.drift_report(checkout, "fast", settings=settings, media_store=store)
            reports[verify] = (drift.checked, drift.absent, drift.drifted)
        finally:
            hasher.gate.set()
        assert store.join_verification(30)
    assert reports["sha256"] == reports["size"]
    # The documented cost: MANIFEST_DRIFT_CHECK=full hashes every approved object at start-up, and sha256 hashes it again.
    for drift_mode, expected in (("fast", 3), ("full", 6)):
        hasher = _Hasher()
        monkeypatch.setattr(manifest_v2, "file_sha256_and_size", hasher)
        settings = _mount_settings_c5(manifest, root, media_verify="sha256")
        store = MediaStore(settings)
        store.open()
        store.registry.drift_report(checkout, drift_mode, settings=settings, media_store=store)
        assert store.join_verification(30)
        assert len(hasher.calls) == expected, (drift_mode, hasher.calls)


def test_a_hasher_failure_is_a_mismatch_never_served(monkeypatch, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    real = manifest_v2.file_sha256_and_size
    unreadable = object_path(root, hashlib.sha256(_bytes(V05)).hexdigest()).name

    def failing(path, **kwargs):
        if Path(path).name == unreadable:
            raise OSError("the mount refused the read")
        return real(path, **kwargs)

    monkeypatch.setattr(manifest_v2, "file_sha256_and_size", failing)
    settings = _mount_settings_c5(manifest, root, media_verify="sha256")
    assets = _route_settings(monkeypatch, settings)
    store = get_media_store(settings)
    store.open()
    assert store.join_verification(30)
    assert store.serve_state(V05)[1] == "mismatched" and store.counts()["mismatched"] == 1
    with pytest.raises(HTTPException) as refused:
        assets._resolve_asset_path(V05)
    assert (refused.value.status_code, refused.value.detail) == (404, "Source asset not found.")


def test_under_sha256_a_same_size_substitute_is_404_logged_once_by_id_and_listed_until_restart(fresh_database_url, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    item_id, sha = _item_sha(manifest, V05)
    original = _bytes(V05)
    object_path(root, sha).write_bytes(bytes(reversed(original)))  # the same size, other bytes
    withdrawals = tmp_path / "withdrawals.json"
    withdrawals.write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    requests = [["GET", f"/source-assets/{V05}"], ["GET", f"/source-assets/{V02}"]]
    # Under size (V-1) a same-size substitute is served: the limit sha256 removes.
    result, _output = _probe(fresh_database_url, tmp_path, withdrawals, manifest=manifest, media_root=root, requests=requests)
    assert [r["status_code"] for r in result["responses"]] == [206, 206]
    result, output = _probe(fresh_database_url, tmp_path, withdrawals, manifest=manifest, media_root=root, requests=requests,
                            MEDIA_VERIFY="sha256", D11_JOIN="1")
    assert [(r["status_code"], r["detail"]) for r in result["responses"]] == [(404, "Source asset not found."), (206, None)]
    # SC-11D-11: out of service, not out of the catalogue built at start-up.
    assert (result["ready"]["body"]["source_assets"], result["ready"]["body"]["source_assets_approved"]) == (3, 3)
    assert result["ready"]["body"]["slis"]["asset_store"] == _block("mount", "sha256", 3, 3, 0, verified=2, mismatched=1)
    mismatches = _log_lines(output, "asset_store.hash_mismatch")
    assert len(mismatches) == 1 and mismatches[0]["item_id"] == item_id and mismatches[0]["severity"] == "ERROR"
    assert str(root) not in json.dumps(mismatches[0]) and sha not in json.dumps(mismatches[0])
    done = _log_lines(output, "asset_store.verification_done")
    assert len(done) == 1 and (done[0]["verified"], done[0]["mismatched"]) == (2, 1)
    assert isinstance(done[0]["seconds"], (int, float)) and done[0]["seconds"] >= 0


def test_the_verification_events_are_registered_and_hash_mismatch_is_alerted_at_sev1():
    from app.core import log_events

    assert log_events.EVENTS["asset_store.hash_mismatch"] == frozenset({"item_id"})
    assert log_events.EVENTS["asset_store.verification_done"] == frozenset({"verified", "mismatched", "seconds"})
    keys = list(log_events.EVENTS)
    assert keys[keys.index("asset_store.withdrawn_approved"):][:3] == [
        "asset_store.withdrawn_approved", "asset_store.hash_mismatch", "asset_store.verification_done"]
    metrics = json.loads((REPO_ROOT / "infra" / "monitoring" / "metrics" / "events.json").read_text(encoding="utf-8"))["metrics"]
    alerts = json.loads((REPO_ROOT / "infra" / "monitoring" / "alerts" / "events.json").read_text(encoding="utf-8"))["alerts"]
    event_filter = 'jsonPayload.event="asset_store.hash_mismatch"'
    assert [metric["filter"] for metric in metrics if metric["id"] == "asset-store-hash-mismatch"] == [event_filter]
    alert = next(alert for alert in alerts if alert["id"] == "asset-store-hash-mismatch")
    assert (alert["severity"], alert["notification"]) == ("SEV-1", "sev1-page")
    assert [condition["filter"] for condition in alert["conditions"]] == [event_filter]
    observability = (REPO_ROOT / "infra" / "cloudrun" / "observability.md").read_text(encoding="utf-8")
    section = observability.split("\n## Phase 11 media (slice 11-D)\n", 1)[1].split("\n## ", 1)[0]
    assert f"`{event_filter}`" in section and "`asset-store-hash-mismatch`" in section
    assert '`jsonPayload.event="asset_store.verification_done"`' in section


# --- C6: /ready slis.asset_store (design E15; PD-118; SC-11D-7) ---
# Two strings and seven counts, always present, never an id, a path or a hash: approved is source_assets_approved's count,
# withdrawn the approved and listed, present the approved, unlisted and servable now, missing the rest; verified, unverified
# and mismatched partition present under mount with MEDIA_VERIFY=sha256 and are 0 elsewhere.


def _empty_withdrawals(tmp_path: Path) -> Path:
    path = tmp_path / "withdrawals.json"
    path.write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    return path


def test_ready_asset_store_under_mount_for_no_approved_item_is_equal_and_vacuous(fresh_database_url, tmp_path):
    """k = 0: nothing is approved and nothing is served, so source_assets == source_assets_approved holds as 0 == 0. That is
    vacuous: it says nothing about serving an approved item (the next test does)."""
    manifest = _media_manifest(tmp_path / "corpus" / "public" / "manifest.json", {})
    root = tmp_path / "media-mount"
    root.mkdir()
    result, _output = _probe(fresh_database_url, tmp_path, _empty_withdrawals(tmp_path), manifest=manifest, media_root=root)
    body = result["ready"]["body"]
    assert (body["source_assets"], body["source_assets_approved"]) == (0, 0)
    assert body["slis"]["asset_store"] == _block("mount", "size", 0, 0, 0)


def test_ready_asset_store_under_mount_for_k_items_from_one_registry_in_the_last_place(fresh_database_url, tmp_path):
    from app.services.retrieval_metrics import snapshot as retrieval_slis
    from app.services.tutor_pipeline.metrics import snapshot as tutor_slis

    manifest, root = _mount_fixture(tmp_path)
    result, _output = _probe(fresh_database_url, tmp_path, _empty_withdrawals(tmp_path), manifest=manifest, media_root=root,
                             D11_COUNT="1")
    body = result["ready"]["body"]
    assert (body["source_assets"], body["source_assets_approved"]) == (3, 3)
    block = body["slis"]["asset_store"]
    assert block == _block("mount", "size", 3, 3, 0)
    # Integers and two strings only: no id, path or hash can hide in it.
    assert list(block) == ASSET_STORE_KEYS and all(isinstance(block[key], str) for key in ASSET_STORE_KEYS[:2])
    assert all(type(block[key]) is int for key in ASSET_STORE_KEYS[2:])
    # One registry per /ready call: source_assets_approved and slis.asset_store read the same one.
    assert result["registries"] == 1
    # Phase 12 row 9: no /ready key moves, and asset_store is the last SLI.
    assert list(body)[:6] == ["status", "database", "lessons", "source_assets", "source_assets_approved", "media_store"]
    assert list(body)[-2:] == ["ledger", "slis"]
    assert list(body["slis"]) == [*retrieval_slis(), "manifest_drift", *tutor_slis(None), "asset_store"]


def test_ready_asset_store_counts_a_missing_object_as_missing(fresh_database_url, tmp_path):
    manifest, root = _mount_fixture(tmp_path)
    object_path(root, hashlib.sha256(_bytes(V14)).hexdigest()).unlink()
    result, _output = _probe(fresh_database_url, tmp_path, _empty_withdrawals(tmp_path), manifest=manifest, media_root=root)
    body = result["ready"]["body"]
    assert (body["source_assets"], body["source_assets_approved"]) == (2, 3)
    assert body["slis"]["asset_store"] == _block("mount", "size", 3, 2, 1)


def test_ready_asset_store_under_checkout_counts_files_on_disk_and_never_the_media_store_names(monkeypatch, tmp_path):
    import app.main as main

    # V02 and V05 on disk, V05 listed; V14 lives only in the media store, so under checkout it is approved and missing.
    manifest = _media_manifest(tmp_path / "manifest.json", {name: _bytes(name) for name in (V02, V05, V14)})
    settings = _checkout_settings(tmp_path, manifest, environment="production", enforce_corpus_governance=True,
                                  allowed_origins=["https://qantumlearn.academy"])
    monkeypatch.setattr(main, "settings", settings)
    _cached(monkeypatch, _listing_entry(_item_sha(manifest, V05)[0], "e" * 64))
    registry = CorpusRegistry(settings)
    assert main._approved_source_assets(registry) == 3
    assert main._slis(registry)["asset_store"] == _block("checkout", "none", 3, 1, 1, withdrawn=1)
    _cached(monkeypatch)
    assert main._slis(CorpusRegistry(settings))["asset_store"] == _block("checkout", "none", 3, 2, 1)


def test_ready_asset_store_under_sha256_partitions_present_at_every_read(monkeypatch, tmp_path):
    import app.main as main

    manifest, root = _mount_fixture(tmp_path)
    hasher = _Hasher(gated=True)
    monkeypatch.setattr(manifest_v2, "file_sha256_and_size", hasher)
    settings = _mount_settings_c5(manifest, root, media_verify="sha256")
    monkeypatch.setattr(main, "settings", settings)
    registry = CorpusRegistry(settings)
    try:
        before = main._asset_store_sli(registry)
    finally:
        hasher.gate.set()
    assert get_media_store(settings).join_verification(30)
    after = main._asset_store_sli(registry)
    assert before == _block("mount", "sha256", 3, 3, 0, unverified=3)
    assert after == _block("mount", "sha256", 3, 3, 0, verified=3)
    for block in (before, after):
        assert block["verified"] + block["unverified"] + block["mismatched"] == block["present"]


def test_the_asset_store_block_is_in_the_11d_observability_section():
    observability = (REPO_ROOT / "infra" / "cloudrun" / "observability.md").read_text(encoding="utf-8")
    section = observability.split("\n## Phase 11 media (slice 11-D)\n", 1)[1].split("\n## ", 1)[0]
    row = next(line for line in section.splitlines() if line.startswith("| `/ready` `slis.asset_store` |"))
    assert all(f"`{key}`" in row for key in ASSET_STORE_KEYS) and "never an id, a path or a hash" in row
    eleven_a = observability.split("\n## Phase 11 log line and /ready fields (slice 11-A)\n", 1)[1].split("\n## ", 1)[0]
    assert "asset_store" not in eleven_a
