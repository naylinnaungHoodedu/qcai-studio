"""Phase 11 slice 11-B: the frozen legacy chapters (C1) and the transcript contract, state file and strict reader (C3, C4).

Design E12 (transcript-or-nothing, plan L2481; AC-11-4 "no unaligned timestamp", L1784). What these tests prove and what
they cannot: under TRANSCRIPT_POLICY=strict (the default) no chapter timestamp is served without a transcript file that
passes the contract, is named by the committed state file and whose bytes match it; today there are no such files, so
that holds vacuously. Under legacy (the rollback) the curated, unaligned outlines are served again (R-17); the tests assert
that as the expected violation. No test proves that a transcript matches its audio (Q-10): the contract records an
attestation, it cannot check one.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.near_duplicates import chapter_text
from app.services.content_assembler import CourseStore
from app.services.retrieval_legacy_p1 import build_legacy_chunks
from app.services.transcripts_legacy_curated import CURATED_VIDEO_CHAPTERS, LEGACY_STATUS, load_legacy_chapters

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SERVICES = API_ROOT / "app" / "services"


def _canonical_sha256(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


# ============================================================================================ C1: the frozen chapters

# The canonical sha256 of CURATED_VIDEO_CHAPTERS (model_dump of each chapter) as services/transcripts.py held it at
# c2643e0 and at 1ca74df4 (the file did not change between them): 12 filenames, 65 chapters.
FROZEN_CHAPTERS_SHA256 = "a71d03d691ab584afddb8df8b16b6c55165b28c40427a2cdb71c21d956d0dc69"
# The development legacy payload (every lesson's chapters, canonical JSON): 12 lessons, 11 with chapters, 60 chapters; the
# clinical lesson's primary is the unbound 2026 video, so it has none. Computed from load_legacy_chapters, which returns
# what services/transcripts.load_video_chapters returned at c2643e0 with no transcripts/<stem>.json present.
LEGACY_DEVELOPMENT_PAYLOAD_SHA256 = "fc5e3997676f2992278097ff7023891ee724701fdaa721c52ede957f0bca13b1"
# retrieval_legacy_p1.py at c2643e0 (and at 1ca74df4), LF: the frozen AC-2-5 search before SC-11B-4.
FROZEN_SEARCH_SHA256 = "d83c988921a832379001ef1dacfb433938f12ca1c4ff13bc6b3af6b0c5660ec1"
SC_11B_4_EDITS = (
    ("video stays bound here, as it was at a257dd11.\n"
     "Phase 11 SC-11B-4: one import, one call and this sentence read the frozen chapters from transcripts_legacy_curated.\n",
     "video stays bound here, as it was at a257dd11.\n"),
    ("from app.services.transcripts_legacy_curated import load_legacy_chapters\n",
     "from app.services.transcripts import load_video_chapters\n"),
    ("chapters = load_legacy_chapters(video_asset.filename) if video_asset else []",
     "chapters = load_video_chapters(settings.transcripts_dir, video_asset.filename) if video_asset else []"),
)


def test_the_frozen_chapters_equal_the_c2643e0_data():
    data = {name: [chapter.model_dump() for chapter in chapters] for name, chapters in CURATED_VIDEO_CHAPTERS.items()}
    assert len(data) == 12 and sum(len(chapters) for chapters in data.values()) == 65
    assert _canonical_sha256(data) == FROZEN_CHAPTERS_SHA256


def test_legacy_policy_payload_equals_the_frozen_data():
    for settings in (Settings(transcript_policy="legacy"), Settings(transcript_policy="legacy", enforce_corpus_governance=False)):
        store = CourseStore(settings)
        payload = {slug: [chapter.model_dump() for chapter in lesson.chapters] for slug, lesson in sorted(store.lessons.items())}
        assert _canonical_sha256(payload) == LEGACY_DEVELOPMENT_PAYLOAD_SHA256
        for lesson in store.lessons.values():
            expected = load_legacy_chapters(lesson.video_asset.filename) if lesson.video_asset else []
            assert [chapter.model_dump() for chapter in lesson.chapters] == [chapter.model_dump() for chapter in expected]
            assert all(chapter.transcript_status == LEGACY_STATUS for chapter in lesson.chapters)


def _planted_root(tmp_path: Path) -> Path:
    """A source-assets root whose transcripts/ holds a stem JSON for every curated video, each claiming alignment."""
    root = tmp_path / "root"
    (root / "transcripts").mkdir(parents=True)
    for name in CURATED_VIDEO_CHAPTERS:
        planted = {"chapters": [{"id": "planted", "title": "Planted title", "timestamp_start": 1, "timestamp_end": 2,
                                 "summary": "planted summary words", "transcript_excerpt": "planted excerpt",
                                 "transcript_status": "aligned_transcript"}]}
        (root / "transcripts" / f"{Path(name).stem}.json").write_text(json.dumps(planted), encoding="utf-8")
    return root


def test_a_stem_json_changes_neither_the_near_duplicate_inputs_nor_the_legacy_index(tmp_path, monkeypatch):
    settings = Settings()
    before_text = {name: chapter_text(settings, name) for name in CURATED_VIDEO_CHAPTERS}
    before_chunks = [(c.chunk_id, c.title, c.excerpt, c.timestamp_label) for c in build_legacy_chunks(settings, [], settings.source_videos)]
    planted = _planted_root(tmp_path)
    monkeypatch.setattr(Settings, "transcripts_dir", property(lambda self: planted / "transcripts"))
    assert Settings().transcripts_dir == planted / "transcripts"
    after = Settings()
    assert {name: chapter_text(after, name) for name in CURATED_VIDEO_CHAPTERS} == before_text
    assert [(c.chunk_id, c.title, c.excerpt, c.timestamp_label) for c in build_legacy_chunks(after, [], after.source_videos)] == before_chunks
    assert not any("planted" in text.lower() for text in before_text.values())
    legacy = CourseStore(Settings(transcript_policy="legacy"))
    assert not any(chapter.id == "planted" for lesson in legacy.lessons.values() for chapter in lesson.chapters)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(_lf(path))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_frozen_readers_import_only_the_frozen_chapters():
    readers = (SERVICES / "retrieval_legacy_p1.py", SERVICES / "content_assembler.py", API_ROOT / "app" / "core" / "near_duplicates.py")
    for path in readers:
        imports = _imports(path)
        assert "app.services.transcripts_legacy_curated.load_legacy_chapters" in imports, path.name
        assert not any(name.startswith("app.services.transcripts.") for name in imports), path.name
        assert "transcripts_dir" not in _lf(path), path.name
    frozen = _lf(SERVICES / "transcripts_legacy_curated.py")
    # The frozen module reads no file and imports only the schema.
    assert _imports(SERVICES / "transcripts_legacy_curated.py") == {"app.schemas.VideoChapter"}
    assert "open(" not in frozen and "read_text" not in frozen and "Path" not in frozen


def test_returned_chapters_are_copies():
    name = "Industry Use Cases.mp4"
    first = load_legacy_chapters(name)
    assert first and all(chapter.transcript_status == LEGACY_STATUS for chapter in first)
    first[0].title = "changed"
    first[0].timestamp_start = 999
    first.append(first[0])
    again = load_legacy_chapters(name)
    assert again[0].title != "changed" and again[0].timestamp_start != 999 and len(again) == len(CURATED_VIDEO_CHAPTERS[name])
    assert CURATED_VIDEO_CHAPTERS[name][0].title != "changed"
    assert all(a is not b for a, b in zip(load_legacy_chapters(name), CURATED_VIDEO_CHAPTERS[name], strict=True))
    assert load_legacy_chapters("no such video.mp4") == []


def test_the_frozen_search_differs_only_by_the_recorded_import_call_and_header():
    text = _lf(SERVICES / "retrieval_legacy_p1.py")
    for edited, original in SC_11B_4_EDITS:
        assert text.count(edited) == 1, edited
        text = text.replace(edited, original)
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == FROZEN_SEARCH_SHA256
    # The frozen index still equals the a257dd11 snapshot: test_phase2_acceptance.py::
    # test_ac_2_5_the_frozen_legacy_search_reproduces_the_pre_migration_snapshot runs unchanged.


# ============================================================================================ C3: the contract and the state

import copy  # noqa: E402
import importlib.util  # noqa: E402
import subprocess  # noqa: E402

from app.core.corpus_governance import CorpusRegistry  # noqa: E402
from app.services import transcript_contract as contract  # noqa: E402
from app.services.transcript_contract import (  # noqa: E402
    FORMAT,
    TranscriptRejected,
    VideoItem,
    parse_state,
    sha256_hex,
    state_file_path,
    state_problems,
    validate_transcript,
)
from app.services.transcripts import approved_videos  # noqa: E402

SENTINEL = "Zebracorn"
ITEM = VideoItem(item_id="synthetic-video", sha256="a" * 64, filename="synthetic.mp4", duration_s=30.0, approved=True, bound=True, public=True)
V06_ID, V06_NAME, V06_SHA = contract.EXCLUDED_ITEM_ID, contract.EXCLUDED_FILENAME, contract.EXCLUDED_SHA256


def _aligned() -> dict:
    return {
        "format": FORMAT, "kind": "aligned_transcript", "item_id": ITEM.item_id, "sha256": ITEM.sha256, "filename": ITEM.filename,
        "source": {"basis": "asr", "tool": "synthetic-asr", "version": "1.0"},
        "attestation": {"class": "asr_review", "role": "content_owner", "decision": "P2-12-D-00", "date": "2026-12-04",
                        "covers": ["cues", "bounds", "titles", "summaries"]},
        "cues": [{"start": 0.0, "end": 5.0, "text": f"alpha {SENTINEL} beta."}, {"start": 5.0, "end": 12.9, "text": "gamma delta."},
                 {"start": 12.9, "end": 30.0, "text": "epsilon zeta."}],
        "chapters": [{"id": "one", "title": f"Title {SENTINEL}", "start": 0.0, "end": 12.9, "summary": f"Summary {SENTINEL}",
                      "excerpt": f"{SENTINEL} beta. gamma"},
                     {"id": "two", "title": "Two", "start": 12.9, "end": 30.0, "excerpt": "epsilon"}],
    }


def _note() -> dict:
    return {"format": FORMAT, "kind": "author_note", "item_id": ITEM.item_id, "sha256": ITEM.sha256, "filename": ITEM.filename,
            "attestation": {"class": "chapter_bounds", "role": "content_owner", "decision": "Q-10", "date": "2026-12-04",
                            "covers": ["bounds", "titles"]},
            "chapters": [{"id": "one", "title": f"Title {SENTINEL}", "start": 0.0, "end": 12.9},
                         {"id": "two", "title": "Two", "start": 12.9, "end": 30.0}]}


def _bytes(document) -> bytes:
    return json.dumps(document, ensure_ascii=False).encode("utf-8")


def _set(path: str, value):
    """A mutator setting document[a][b]... (integer parts index lists); value None deletes the key."""
    def apply(document):
        parts = [int(part) if part.isdigit() else part for part in path.split(".")]
        target = document
        for part in parts[:-1]:
            target = target[part]
        if value is None:
            del target[parts[-1]]
        else:
            target[parts[-1]] = value
        return document
    return apply


def test_a_valid_aligned_transcript_and_author_note_are_served_with_floor_times():
    transcript = validate_transcript(_bytes(_aligned()), ITEM)
    assert transcript.kind == "aligned_transcript"
    assert [(c.id, c.timestamp_start, c.timestamp_end, c.transcript_status) for c in transcript.chapters] == [
        ("one", 0, 12, "aligned_transcript"), ("two", 12, 30, "aligned_transcript")]  # floor: 12.9 is served as 12
    assert transcript.chapters[1].summary == "" and transcript.chapters[0].transcript_excerpt == f"{SENTINEL} beta. gamma"
    note = validate_transcript(_bytes(_note()), ITEM)
    assert note.kind == "author_note" and all(chapter.transcript_excerpt is None for chapter in note.chapters)
    assert [(c.timestamp_start, c.timestamp_end) for c in note.chapters] == [(0, 12), (12, 30)]


def _last_cue_end(value):
    def apply(document):
        document["cues"][-1]["end"] = value
        document["chapters"][-1]["end"] = value
        return document
    return apply


def _chapter_start(value):
    def apply(document):
        document["chapters"][0]["start"] = value
        return document
    return apply


ACCEPTED = {
    "cue end at duration + 0.5 s": (_aligned, _last_cue_end(30.5)),
    "chapter bound 1.0 s from a cue bound": (_aligned, _chapter_start(1.0)),
    "a summary is optional": (_aligned, _set("chapters.0.summary", None)),
    "author note without summaries need not cover them": (_note, lambda d: d),
}


@pytest.mark.parametrize("name", sorted(ACCEPTED))
def test_the_contract_accepts_its_edge_cases(name):
    build, mutate = ACCEPTED[name]
    assert validate_transcript(_bytes(mutate(build())), ITEM).chapters


REFUSED = {
    "cue overlap": (_aligned, _set("cues.1.start", 4.0), "cue.overlap"),
    "cue unsorted": (_aligned, _set("cues.2.start", 3.0), "cue.unsorted"),
    "cue of zero length": (_aligned, _set("cues.1.end", 5.0), "cue.bounds"),
    "cue end at duration + 0.51 s": (_aligned, _last_cue_end(30.51), "cue.after_end"),
    "cue with empty text": (_aligned, _set("cues.0.text", "  "), "text.empty"),
    "chapter bound 1.01 s from every cue bound": (_aligned, _chapter_start(1.01), "chapter.start_off_cue"),
    "chapter end off every cue end": (_aligned, _set("chapters.0.end", 14.0), "chapter.end_off_cue"),
    "foreign excerpt": (_aligned, _set("chapters.0.excerpt", "not in any cue"), "chapter.excerpt_not_in_window"),
    "excerpt across the window": (_aligned, _set("chapters.0.excerpt", "gamma delta. epsilon"), "chapter.excerpt_not_in_window"),
    "duplicate chapter id": (_aligned, _set("chapters.1.id", "one"), "chapter.duplicate_id"),
    "chapters out of order": (_note, _set("chapters.1.start", 5.0), "chapter.order"),
    "wrong sha256": (_aligned, _set("sha256", "b" * 64), "item.identity"),
    "wrong item id": (_aligned, _set("item_id", "another-video"), "item.identity"),
    "wrong filename": (_aligned, _set("filename", "another.mp4"), "item.identity"),
    "V06 by item id": (_aligned, _set("item_id", V06_ID), "item.excluded"),
    "V06 by filename": (_aligned, _set("filename", V06_NAME), "item.excluded"),
    "V06 by sha256": (_aligned, _set("sha256", V06_SHA), "item.excluded"),
    "aligned_transcript without cues": (_aligned, _set("cues", []), "cues.missing"),
    "aligned_transcript without the cues key": (_aligned, _set("cues", None), "file.keys"),
    "author note with an excerpt": (_note, _set("chapters.0.excerpt", "x"), "chapter.keys"),
    "author note with cues": (_note, _set("cues", [{"start": 0, "end": 1, "text": "x"}]), "file.keys"),
    "narration-script basis": (_aligned, _set("source", {"basis": "narration_script"}), "source.basis_not_accepted"),
    "author cues with an unlisted decision": (
        _aligned, lambda d: _set("attestation.class", "audio_comparison")(_set("source", {"basis": "author"})(d)), "attestation.decision_not_listed"),
    "author cues with an asr attestation class": (_aligned, _set("source", {"basis": "author"}), "attestation.class_for_source"),
    "titles not covered": (_aligned, _set("attestation.covers", ["cues", "bounds", "summaries"]), "attestation.covers_missing"),
    "summaries not covered": (_aligned, _set("attestation.covers", ["cues", "bounds", "titles"]), "attestation.covers_missing"),
    "cues not covered": (_aligned, _set("attestation.covers", ["bounds", "titles", "summaries"]), "attestation.covers_missing"),
    "a person instead of a role": (_aligned, _set("attestation.role", "A. Person"), "attestation.role"),
    "a malformed decision id": (_aligned, _set("attestation.decision", "decided"), "attestation.decision"),
    "an impossible date": (_aligned, _set("attestation.date", "2026-02-30"), "attestation.date"),
    "floor-equal bounds": (_note, lambda d: _set("chapters.1.end", 29.9)(_set("chapters.1.start", 29.2)(_set("chapters.0.end", 29.2)(d))),
                           "chapter.floor_equal"),
    "boolean as a number": (_aligned, _set("cues.0.start", True), "cue.start.not_number"),
    "unknown kind": (_aligned, _set("kind", "outline_unaligned"), "file.kind"),
    "unknown format": (_aligned, _set("format", "qcai-transcript-v1"), "file.format"),
    "non-NFC text": (_aligned, _set("chapters.0.title", "Cafe\u0301"), "text.not_nfc"),
    "a control character": (_aligned, _set("chapters.0.title", "Title\u0007"), "text.control_character"),
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_the_contract_refuses_each_rule(name):
    build, mutate, rule = REFUSED[name]
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(_bytes(mutate(copy.deepcopy(build()))), ITEM)
    assert refused.value.rule == rule
    # test_no_message_carries_transcript_text, per rule: a message is a rule id and an index.
    assert SENTINEL not in str(refused.value) and "alpha" not in str(refused.value)


RAW_REFUSED = {
    "NaN": (b'{"format": "qcai-transcript-v2", "cues": [{"start": NaN}]}', "number.not_finite"),
    "Infinity": (b'{"format": "qcai-transcript-v2", "x": Infinity}', "number.not_finite"),
    "duplicate key": (b'{"format": "qcai-transcript-v2", "kind": "author_note", "kind": "author_note"}', "json.duplicate_key"),
    "byte-order mark": (b"\xef\xbb\xbf" + _bytes(_aligned()), "file.bom"),
    "invalid UTF-8": (b'{"format": "\xff"}', "file.not_utf8"),
    "oversize": (_bytes(_aligned())[:-1] + b',"pad":"' + b"x" * (2 * 1024 * 1024) + b'"}', "file.too_large"),
    "not an object": (b"[]", "file.not_object"),
}


@pytest.mark.parametrize("name", sorted(RAW_REFUSED))
def test_the_reader_refuses_malformed_bytes(name):
    data, rule = RAW_REFUSED[name]
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(data, ITEM)
    assert refused.value.rule == rule and SENTINEL not in str(refused.value)


def test_the_item_must_be_an_approved_bound_public_video_never_v06():
    import dataclasses

    for changes, rule in (({"bound": False}, "item.unbound"), ({"approved": False}, "item.unapproved"), ({"public": False}, "item.unapproved"),
                          ({"kind": "document"}, "item.not_video"), ({"duration_s": None}, "item.no_duration")):
        with pytest.raises(TranscriptRejected) as refused:
            validate_transcript(_bytes(_aligned()), dataclasses.replace(ITEM, **changes))
        assert refused.value.rule == rule, changes
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(_bytes(_aligned()), None)
    assert refused.value.rule == "item.unknown"
    # A fixture manifest approving the 2026 video changes nothing: it is refused by each identifier.
    for changes in ({"item_id": V06_ID}, {"filename": V06_NAME}, {"sha256": V06_SHA}):
        item = dataclasses.replace(ITEM, **changes)
        document = {**_aligned(), **{key: getattr(item, key) for key in ("item_id", "filename", "sha256")}}
        with pytest.raises(TranscriptRejected) as refused:
            validate_transcript(_bytes(document), item)
        assert refused.value.rule == "item.excluded", changes


def _validate_corpus():
    spec = importlib.util.spec_from_file_location("validate_corpus_transcripts", REPO_ROOT / "scripts" / "validate_corpus.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_state_file_covers_exactly_the_approved_videos():
    rows = parse_state(state_file_path().read_bytes())
    registry = CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                                       allowed_origins=["https://qantumlearn.academy"]))
    approved = approved_videos(registry)
    assert state_problems(rows, approved) == []
    assert len(rows) == 14  # the 14 owner-approved videos (P2-12-D-14); the code derives the set from the manifest
    assert all(row.transcript == "none" and row.transcript_sha256 is None for row in rows.values())
    assert V06_SHA not in rows and V06_ID not in {row.item_id for row in rows.values()}
    # Set equality, both ways: a missing and an extra row are each a problem.
    first = next(iter(rows))
    assert state_problems({sha: row for sha, row in rows.items() if sha != first}, approved) == [f"state.missing_row: {rows[first].item_id}"]
    extra = {**rows, "c" * 64: contract.StateRow("extra-video", "none", None)}
    assert state_problems(extra, approved) == ["state.extra_row: extra-video"]


def test_the_state_file_matches_the_code_pin():
    data = state_file_path().read_bytes()
    assert sha256_hex(data) == contract.MEDIA_TEXT_STATE_SHA256
    assert state_file_path() == REPO_ROOT / "corpus" / "public" / "media_text_state.json"
    with pytest.raises(TranscriptRejected) as refused:
        parse_state(data.replace(b'"none"', b'"author_note"', 1))
    assert refused.value.rule == "state.off_pin"


@pytest.mark.parametrize(("edit", "rule"), [
    (lambda s: s["videos"].update({V06_SHA: {"item_id": "x", "transcript": "none"}}), "state.excluded"),
    (lambda s: next(iter(s["videos"].values())).update(item_id=V06_ID), "state.excluded"),
    (lambda s: next(iter(s["videos"].values())).update(transcript="aligned_transcript"), "state.row.keys"),
    (lambda s: next(iter(s["videos"].values())).update(transcript_sha256="d" * 64), "state.row.keys"),
    (lambda s: next(iter(s["videos"].values())).update(transcript="outline"), "state.transcript"),
    (lambda s: s.update(format="v0"), "state.format"),
    (lambda s: s["videos"].update({"NOTHEX": {"item_id": "y", "transcript": "none"}}), "state.sha256"),
])
def test_the_state_file_refuses_malformed_rows(edit, rule):
    state = json.loads(state_file_path().read_text(encoding="utf-8"))
    edit(state)
    with pytest.raises(TranscriptRejected) as refused:
        parse_state(_bytes(state), pinned=None)
    assert refused.value.rule == rule


def test_zero_files_says_alignment_is_not_evidenced(tmp_path):
    module = _validate_corpus()
    registry = CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                                       allowed_origins=["https://qantumlearn.academy"]))
    problems, lines = module.check_transcripts(registry, REPO_ROOT / "transcripts")
    assert problems == [] and "0 transcript files; alignment is not evidenced" in lines
    empty = tmp_path / "transcripts"
    empty.mkdir()
    assert module.check_transcripts(registry, empty) == ([], lines)


def test_an_old_stem_file_is_refused(tmp_path):
    module = _validate_corpus()
    registry = CorpusRegistry(Settings(_env_file=None))
    directory = tmp_path / "transcripts"
    (directory / "v2").mkdir(parents=True)
    (directory / "Industry Use Cases.json").write_text(json.dumps({"chapters": []}), encoding="utf-8")
    (directory / "v2" / ("e" * 64 + ".json")).write_text("{}", encoding="utf-8")
    (directory / "_example.chapter-transcript.json").write_text("{}", encoding="utf-8")
    problems, _ = module.check_transcripts(registry, directory)
    assert problems == ["transcripts: Industry Use Cases.json is not a v2 transcript (refused)",
                        f"transcripts: v2/{'e' * 64}.json is named by no state row"]


def test_ci_runs_check_transcripts():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    hashes = ci.index("      - run: python scripts/validate_corpus.py --check-hashes --check-near-duplicates\n")
    step = ci.index("      - run: python scripts/validate_corpus.py --check-transcripts\n")
    between = ci[hashes:step].splitlines()[1:]
    assert hashes < step and all(line.strip().startswith("#") for line in between) and between[0].startswith("      # Phase 11 (content):")


def test_the_example_is_a_valid_shape_for_a_synthetic_item_and_never_read():
    example = (REPO_ROOT / "transcripts" / "_example.chapter-transcript.json").read_bytes()
    document = json.loads(example)
    item = VideoItem(item_id=document["item_id"], sha256=document["sha256"], filename=document["filename"], duration_s=14.0,
                     approved=True, bound=True, public=True)
    assert validate_transcript(example, item).kind == "aligned_transcript"
    assert "Placeholder" in example.decode("utf-8")
    assert "_example.chapter-transcript.json" not in _lf(SERVICES / "transcripts.py")


def test_hashed_files_are_lf_by_check_attr():
    paths = ["transcripts/v2/" + "a" * 64 + ".json", "transcripts/_example.chapter-transcript.json",
             "corpus/public/media_text_state.json", "docs/evaluation/phase11/media_text_facts_v1.json"]
    out = subprocess.run(["git", "check-attr", "eol", "--", *paths], cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=True).stdout
    assert out.splitlines() == [f"{path}: eol: lf" for path in paths]
    assert b"\r\n" not in state_file_path().read_bytes()


def test_the_facts_record_says_reported_and_not_verified():
    facts = json.loads((REPO_ROOT / "docs" / "evaluation" / "phase11" / "media_text_facts_v1.json").read_text(encoding="utf-8"))
    assert next(iter(facts)) == "status" and facts["status"] == "reported, not checked by CI"
    rows = parse_state(state_file_path().read_bytes())
    assert {row["sha256"] for row in facts["videos"]} == set(rows)
    assert all(row["burned_in"] == "not_verified" for row in facts["videos"])
    text = json.dumps(facts)
    assert not any(marker in text for marker in (":/", ":\\", "Users", "Downloads")) and V06_SHA not in text
    assert facts["source"]["sha256"] == "e90f89bd6729c41c5662897db020f67545e4b394df58d23b2c5d49876f8ffda1"
