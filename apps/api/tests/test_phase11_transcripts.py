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
# P2-12-D-46: the splitter is the vendored copy of langchain-text-splitters 1.1.2 (tests/test_text_splitter.py proves its
# chunks equal the package's): one import and one header sentence, undone before the SC-11B-4 edits.
P2_12_D_46_EDITS = (
    ("Phase 11 SC-11B-4: one import, one call and this sentence read the frozen chapters from transcripts_legacy_curated.\n"
     "P2-12-D-46: one import and this sentence take RecursiveCharacterTextSplitter from the vendored text_splitter.\n",
     "Phase 11 SC-11B-4: one import, one call and this sentence read the frozen chapters from transcripts_legacy_curated.\n"),
    ("from app.services.text_splitter import RecursiveCharacterTextSplitter\n",
     "from langchain_text_splitters import RecursiveCharacterTextSplitter\n"),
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
    # The two gate inputs read the frozen chapters only, and no transcripts directory.
    for path in (SERVICES / "retrieval_legacy_p1.py", API_ROOT / "app" / "core" / "near_duplicates.py"):
        imports = _imports(path)
        assert "app.services.transcripts_legacy_curated.load_legacy_chapters" in imports, path.name
        assert not any(name.startswith("app.services.transcripts.") for name in imports), path.name
        assert "transcripts_dir" not in _lf(path), path.name
    # The assembler: the frozen loader for legacy, the strict reader (C4) for strict; never the curated data itself.
    imports = _imports(SERVICES / "content_assembler.py")
    assert {name for name in imports if "transcripts" in name} == {
        "app.services.transcripts_legacy_curated.load_legacy_chapters", "app.services.transcripts.load_media_text_state",
        "app.services.transcripts.strict_chapters"}
    assert "CURATED_VIDEO_CHAPTERS" not in _lf(SERVICES / "content_assembler.py")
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
    for edited, original in (*P2_12_D_46_EDITS, *SC_11B_4_EDITS):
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
    text = json.dumps(document, ensure_ascii=False)
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:  # D2-01: a lone surrogate is written as the JSON escape a file can carry ("\ud83d")
        return json.dumps(document).encode("ascii")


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
    # D2-01: an escaped lone surrogate (each _bytes writes as "\ud83d") and a bidirectional control, in each served string.
    "a lone surrogate in a title": (_aligned, _set("chapters.0.title", "Title \ud83d"), "text.surrogate"),
    "a lone surrogate in an excerpt": (_aligned, _set("chapters.0.excerpt", f"{SENTINEL} beta.\udfff"), "text.surrogate"),
    "a lone surrogate in a cue's text": (_aligned, _set("cues.1.text", "gamma \ud800 delta."), "text.surrogate"),
    "a lone surrogate in a key": (_aligned, _set("source.tool\udc00", "x"), "key.surrogate"),
    "a bidi override in a title": (_aligned, _set("chapters.0.title", "Title \u202e"), "text.bidi_control"),
    "a bidi isolate in an excerpt": (_aligned, _set("chapters.0.excerpt", f"\u2066{SENTINEL}\u2069 beta. gamma"), "text.bidi_control"),
    "a bidi embedding in a cue's text": (_aligned, _set("cues.1.text", "gamma \u202a delta."), "text.bidi_control"),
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
    # D2-01: the escape written in the file's bytes, in a title, an excerpt and a cue's text; a bidi control as an escape and
    # as UTF-8; a surrogate encoded as UTF-8 bytes is invalid UTF-8.
    "an escaped lone surrogate in a title": (_bytes(_aligned()).replace(f"Title {SENTINEL}".encode(), b"Title \\ud83d"), "text.surrogate"),
    "an escaped lone surrogate in an excerpt": (_bytes(_aligned()).replace(f'"{SENTINEL} beta. gamma"'.encode(), b'"\\udc00 beta. gamma"'),
                                                "text.surrogate"),
    "an escaped lone surrogate in a cue's text": (_bytes(_aligned()).replace(f"alpha {SENTINEL} beta.".encode(), b"alpha \\udbff beta."),
                                                  "text.surrogate"),
    "an escaped bidi override in a title": (_bytes(_aligned()).replace(f"Title {SENTINEL}".encode(), b"Title \\u202e"), "text.bidi_control"),
    "a bidi isolate in a cue's text as UTF-8": (_bytes(_aligned()).replace(f"alpha {SENTINEL} beta.".encode(), "alpha \u2067 beta.".encode()),
                                                "text.bidi_control"),
    "a surrogate encoded as UTF-8 bytes": (_bytes(_aligned()).replace(f"Title {SENTINEL}".encode(), b"Title \xed\xa0\xbd"), "file.not_utf8"),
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


# ============================================================================================ C4: the strict reader and the API

import logging  # noqa: E402

from app.core.config import ALL_VIDEO_NAMES, MEDIA_STORE_VIDEO_NAMES  # noqa: E402
from app.core.manifest_v2 import compute_corpus_version  # noqa: E402
from app.core.media_store import object_path  # noqa: E402
from app.core.source_assets import source_asset_id  # noqa: E402
import app.services.content_assembler as content_assembler  # noqa: E402
import app.services.transcripts as transcripts_module  # noqa: E402
from app.services.tutor_passages import LessonPassageIndex  # noqa: E402

REPO_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
ORIGINS = ["https://qantumlearn.academy"]
V02 = "Industry Use Cases.mp4"
V05_NAME = "Quantum Computing and Artificial Intelligence 2025.mp4"
V13, V14, V15 = MEDIA_STORE_VIDEO_NAMES
CUE_WORD = "Quokkaplanet"


def _governed(**extra) -> Settings:
    return Settings(_env_file=None, environment="production", enforce_corpus_governance=True, allowed_origins=ORIGINS, **extra)


def _mount_settings(tmp_path: Path, names: list[str], *, edit=None, **extra) -> Settings:
    """A governed mount build approving the named videos with synthetic objects of distinct sizes (real durations); its
    SOURCE_ASSETS_ROOT is tmp_path/assets, so its transcripts directory is tmp_path/assets/transcripts."""
    objects = {name: f"synthetic media object for {name}\n".encode() + b"." * (5000 * (index + 1)) for index, name in enumerate(names)}
    root = tmp_path / "media"
    for data in objects.values():
        path = object_path(root, hashlib.sha256(data).hexdigest())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    payload = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    for item in payload["items"]:
        name = (item["asset_filenames"] or [None])[0]
        item["public_service"] = name in objects
        if name in objects:
            sha = hashlib.sha256(objects[name]).hexdigest()
            item.update(sha256=sha, size_bytes=len(objects[name]), version=f"sha256:{sha[:16]}")
    if edit:
        edit(payload)
    payload["corpus_version"] = compute_corpus_version(payload["items"], payload["span_scheme"])
    manifest = tmp_path / "manifest" / "manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    assets = tmp_path / "assets"
    (assets / "transcripts" / "v2").mkdir(parents=True, exist_ok=True)
    return _governed(corpus_manifest_path=str(manifest), asset_source="mount", source_media_root=str(root),
                     source_assets_root=str(assets), **extra)


def _transcript_bytes(item, kind: str = "aligned_transcript") -> bytes:
    duration = item.media_duration_s
    if kind == "author_note":
        document = {"format": FORMAT, "kind": "author_note", "item_id": item.item_id, "sha256": item.sha256,
                    "filename": item.asset_filenames[0],
                    "attestation": {"class": "chapter_bounds", "role": "content_owner", "decision": "Q-10", "date": "2026-12-04",
                                    "covers": ["bounds", "titles"]},
                    "chapters": [{"id": "part-one", "title": "Part one", "start": 0.0, "end": 20.0},
                                 {"id": "part-two", "title": "Part two", "start": 20.0, "end": duration}]}
    else:
        document = {"format": FORMAT, "kind": "aligned_transcript", "item_id": item.item_id, "sha256": item.sha256,
                    "filename": item.asset_filenames[0], "source": {"basis": "asr", "tool": "synthetic-asr", "version": "1"},
                    "attestation": {"class": "asr_review", "role": "content_owner", "decision": "P2-12-D-00", "date": "2026-12-04",
                                    "covers": ["cues", "bounds", "titles"]},
                    "cues": [{"start": 0.0, "end": 10.0, "text": f"first {CUE_WORD} words."},
                             {"start": 10.0, "end": 20.5, "text": "second cue words."},
                             {"start": 20.5, "end": duration, "text": "third cue words."}],
                    "chapters": [{"id": "part-one", "title": f"Part {CUE_WORD}", "start": 0.0, "end": 20.5,
                                  "excerpt": f"{CUE_WORD} words. second"},
                                 {"id": "part-two", "title": "Part two", "start": 20.5, "end": duration, "excerpt": "third cue"}]}
    return _bytes(document)


def _install(tmp_path: Path, monkeypatch, settings: Settings, rows: dict[str, tuple[str, bytes | None]], *, files=None) -> Path:
    """A fixture state naming rows {filename: (kind, transcript bytes)} for the build's registry items, pinned by the
    monkeypatched code pin; the transcript bytes go to the build's transcripts/v2 (files overrides what is written)."""
    registry = CorpusRegistry(settings)
    videos = {}
    for name, (kind, data) in rows.items():
        item = registry.item_for_filename(name)
        row = {"item_id": item.item_id, "transcript": kind}
        if kind != "none":
            row["transcript_sha256"] = sha256_hex(data)
            written = (files or {}).get(name, data)
            if written is not None:
                (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(written)
        videos[item.sha256] = row
    state = _bytes({"format": contract.STATE_FORMAT, "note": "fixture", "videos": videos})
    path = tmp_path / "pinned-state.json"
    path.write_bytes(state)
    monkeypatch.setattr(contract, "state_file_path", lambda: path)
    monkeypatch.setattr(contract, "MEDIA_TEXT_STATE_SHA256", sha256_hex(state))
    return path


def _timestamped(store) -> list[tuple[str, str, int]]:
    """Every chapter timestamp a store serves, primary and companion, with its status."""
    found = []
    for slug, lesson in sorted(store.lessons.items()):
        found.extend((slug, chapter.transcript_status, chapter.timestamp_start) for chapter in lesson.chapters)
        for chapters in lesson.companion_chapters.values():
            found.extend((slug, chapter.transcript_status, chapter.timestamp_start) for chapter in chapters)
    return found


@pytest.mark.parametrize("policy", ["strict", "legacy"])
@pytest.mark.parametrize("build", ["development", "governed checkout", "governed mount"])
def test_timestamps_by_policy(tmp_path, policy, build):
    approved = [name for name in ALL_VIDEO_NAMES if name != contract.EXCLUDED_FILENAME]
    settings = {"development": lambda: Settings(_env_file=None, transcript_policy=policy),
                "governed checkout": lambda: _governed(transcript_policy=policy),
                "governed mount": lambda: _mount_settings(tmp_path, approved, transcript_policy=policy)}[build]()
    store = CourseStore(settings)
    found = _timestamped(store)
    videos = [asset for asset in store.overview.source_assets if asset.kind == "video"]
    if policy == "strict":
        # AC-11-4 (vacuously: no transcript file exists): no unvalidated timestamp, primary or companion, in any build.
        assert found == [] and all(lesson.chapters == [] and lesson.companion_chapters == {} for lesson in store.lessons.values())
        assert videos and {asset.transcript_state for asset in videos} == {"none"}
    else:
        # The expected violation (R-17): legacy serves the frozen curated, unaligned timestamps of the primary videos.
        assert found and {status for _, status, _ in found} == {"curated_chapter_summary"}
        assert len(found) == 60  # every bound primary video's curated chapters; the 2026 video is never bound
        for lesson in store.lessons.values():
            expected = load_legacy_chapters(lesson.video_asset.filename) if lesson.video_asset else []
            assert [c.model_dump() for c in lesson.chapters] == [c.model_dump() for c in expected]
            assert lesson.companion_chapters == {}
        assert all(asset.transcript_state is None for asset in videos)  # legacy bodies keep their keys


def test_a_valid_fixture_transcript_is_served_for_a_primary_and_a_companion(tmp_path, monkeypatch):
    settings = _mount_settings(tmp_path, [V02, V15])
    registry = CorpusRegistry(settings)
    primary, companion = registry.item_for_filename(V02), registry.item_for_filename(V15)
    _install(tmp_path, monkeypatch, settings, {V02: ("aligned_transcript", _transcript_bytes(primary)),
                                               V15: ("author_note", _transcript_bytes(companion, "author_note"))})
    store = CourseStore(settings)
    lesson = store.lessons["industry-use-cases"]
    assert lesson.video_asset.filename == V02 and lesson.video_asset.transcript_state == "aligned_transcript"
    assert [(c.id, c.timestamp_start, c.timestamp_end, c.transcript_status) for c in lesson.chapters] == [
        ("part-one", 0, 20, "aligned_transcript"), ("part-two", 20, int(primary.media_duration_s), "aligned_transcript")]
    documentary = lesson.companion_videos[0]
    assert documentary.filename == V15 and documentary.transcript_state == "author_note"
    assert list(lesson.companion_chapters) == [source_asset_id(V15, "video")]
    assert [(c.id, c.transcript_excerpt, c.transcript_status) for c in lesson.companion_chapters[documentary.id]] == [
        ("part-one", None, "author_note"), ("part-two", None, "author_note")]
    body = lesson.model_dump(mode="json")
    assert body["companion_chapters"][documentary.id][0]["timestamp_start"] == 0
    # Legacy ignores every v2 file: the curated primary chapters, no companion chapters, no transcript_state.
    legacy = CourseStore(settings.model_copy(update={"transcript_policy": "legacy"}))
    lesson = legacy.lessons["industry-use-cases"]
    assert {c.transcript_status for c in lesson.chapters} == {"curated_chapter_summary"} and lesson.companion_chapters == {}


def _rejections(caplog) -> list[dict]:
    from app.core.structured_logging import FIELDS

    out = []
    for record in caplog.records:
        fields = getattr(record, FIELDS, None) if isinstance(FIELDS, str) else None
        if fields and fields.get("event", "").startswith("transcripts."):
            out.append(fields)
    return out


@pytest.mark.parametrize(("case", "rule"), [
    ("bytes differ from the state row", "file.state_mismatch"),
    ("malformed file named by its row", "json.malformed"),
    ("a file of the other kind", "file.kind_mismatch"),
    ("missing file", "file.missing"),
    ("a file for another item", "item.identity"),
])
def test_a_mismatched_malformed_or_planted_file_serves_nothing_and_is_logged(tmp_path, monkeypatch, caplog, case, rule):
    settings = _mount_settings(tmp_path, [V02, V15])
    registry = CorpusRegistry(settings)
    item, other = registry.item_for_filename(V02), registry.item_for_filename(V15)
    good = _transcript_bytes(item)
    rows = {"bytes differ from the state row": ({V02: ("aligned_transcript", good)}, {V02: good.replace(b"second", b"Second")}),
            "malformed file named by its row": ({V02: ("aligned_transcript", b"{not json")}, None),
            "a file of the other kind": ({V02: ("author_note", good)}, None),
            "missing file": ({V02: ("aligned_transcript", good)}, {V02: None}),
            "a file for another item": ({V02: ("aligned_transcript", _transcript_bytes(other))}, None)}[case]
    _install(tmp_path, monkeypatch, settings, rows[0], files=rows[1])
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        store = CourseStore(settings)
    lesson = store.lessons["industry-use-cases"]
    assert lesson.chapters == [] and lesson.video_asset.transcript_state == "none" and lesson.companion_chapters == {}
    events = _rejections(caplog)
    assert events == [{"event": "transcripts.rejected", "item_id": item.item_id, "rule": rule}]
    assert CUE_WORD not in caplog.text and "second cue" not in caplog.text


def test_a_planted_state_and_transcript_pair_under_both_settings_serves_nothing(tmp_path, caplog):
    # The committed state file and its code pin, unpatched: a state file planted under SOURCE_ASSETS_ROOT or beside
    # CORPUS_MANIFEST_PATH, with a valid transcript for it, is never read.
    settings = _mount_settings(tmp_path, [V02, V15])
    item = CorpusRegistry(settings).item_for_filename(V02)
    data = _transcript_bytes(item)
    (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(data)
    planted = _bytes({"format": contract.STATE_FORMAT, "note": "planted",
                      "videos": {item.sha256: {"item_id": item.item_id, "transcript": "aligned_transcript", "transcript_sha256": sha256_hex(data)}}})
    for directory in (Path(settings.source_assets_root) / "corpus" / "public", Path(settings.corpus_manifest_path).parent):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "media_text_state.json").write_bytes(planted)
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        store = CourseStore(settings)
    assert _timestamped(store) == [] and store.lessons["industry-use-cases"].video_asset.transcript_state == "none"
    assert _rejections(caplog) == []  # the committed state was read, passed its pin and names no synthetic video


def test_a_missing_or_altered_state_file_serves_none_and_logs_once(tmp_path, monkeypatch, caplog):
    settings = _mount_settings(tmp_path, [V02, V15])
    item = CorpusRegistry(settings).item_for_filename(V02)
    data = _transcript_bytes(item)
    (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(data)
    altered = _bytes({"format": contract.STATE_FORMAT, "note": "altered",
                      "videos": {item.sha256: {"item_id": item.item_id, "transcript": "aligned_transcript", "transcript_sha256": sha256_hex(data)}}})
    (tmp_path / "altered.json").write_bytes(altered)
    for path, pin, rule in ((tmp_path / "missing.json", contract.MEDIA_TEXT_STATE_SHA256, "state.unreadable"),
                            (tmp_path / "altered.json", contract.MEDIA_TEXT_STATE_SHA256, "state.off_pin"),
                            (tmp_path / "malformed.json", None, "json.malformed")):
        if path.name == "malformed.json":
            path.write_bytes(b"{")
            pin = sha256_hex(b"{")
        monkeypatch.setattr(contract, "state_file_path", lambda path=path: path)
        monkeypatch.setattr(contract, "MEDIA_TEXT_STATE_SHA256", pin)
        monkeypatch.setattr(transcripts_module, "_STATE_REJECTION_LOGGED", False)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
            stores = [CourseStore(settings), CourseStore(settings)]  # start-up continues; two builds, one event
        for store in stores:
            assert _timestamped(store) == []
            assert {asset.transcript_state for asset in store.overview.source_assets if asset.kind == "video"} == {"none"}
        assert _rejections(caplog) == [{"event": "transcripts.state_rejected", "rule": rule}], path.name


def test_strict_never_reads_curated_text(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("strict read the curated chapters")

    monkeypatch.setattr(content_assembler, "load_legacy_chapters", refuse)
    for settings in (Settings(_env_file=None), _governed(), _mount_settings(tmp_path, [V02, V05_NAME, V15])):
        assert _timestamped(CourseStore(settings)) == []
    with pytest.raises(AssertionError, match="strict read the curated"):
        CourseStore(Settings(_env_file=None, transcript_policy="legacy"))



def test_chapters_and_cues_are_never_evidence(tmp_path, monkeypatch):
    settings = _mount_settings(tmp_path, [V02, V15])
    item = CorpusRegistry(settings).item_for_filename(V02)
    _install(tmp_path, monkeypatch, settings, {V02: ("aligned_transcript", _transcript_bytes(item))})
    store = CourseStore(settings)
    assert any(CUE_WORD in chapter.title for chapter in store.lessons["industry-use-cases"].chapters)  # served as presentation
    assert not any(CUE_WORD in entry.excerpt or CUE_WORD in entry.title for entry in store.entry_by_span_id.values())
    assert not any(CUE_WORD in record.text for record in store.span_registry.records)
    assert all(entry.source_kind in {"document", "lesson"} for entry in store.chunks)
    passages = LessonPassageIndex(store)
    assert not any(CUE_WORD in lesson.text for lesson in passages.lessons)
    for query in (CUE_WORD, f"{CUE_WORD} words second"):
        assert all(CUE_WORD not in result.excerpt for result in store.search(query, top_k=20))


def test_v06_has_no_state_and_no_chapters_even_when_approved_in_a_fixture(tmp_path, monkeypatch):
    def approve_2026(payload):
        for entry in payload["items"]:
            if contract.EXCLUDED_FILENAME in entry["asset_filenames"]:
                entry["public_service"] = True

    for policy in ("strict", "legacy"):
        settings = _mount_settings(tmp_path / policy, [V02, contract.EXCLUDED_FILENAME], edit=approve_2026, transcript_policy=policy)
        store = CourseStore(settings)
        assert contract.EXCLUDED_FILENAME not in {asset.filename for asset in store.overview.source_assets}
        clinical = next(lesson for lesson in store.lessons.values() if lesson.slug == "clinical-and-kernel-qcai-systems")
        assert clinical.video_asset is None and clinical.chapters == [] and clinical.companion_chapters == {}
    # The state file can never hold it, whatever a manifest says.
    rows = parse_state(state_file_path().read_bytes())
    assert contract.EXCLUDED_SHA256 not in rows


def test_documents_and_companionless_lessons_keep_their_body_keys():
    store = CourseStore(Settings(_env_file=None))
    document = next(asset for asset in store.overview.source_assets if asset.kind == "document")
    assert set(document.model_dump()) == {"id", "title", "kind", "filename", "size_bytes", "download_url", "description"}
    lesson = store.lessons["industry-use-cases"].model_dump(mode="json")
    assert "companion_chapters" not in lesson and "companion_videos" not in lesson
    assert lesson["video_asset"]["transcript_state"] == "none"


def test_a_row_that_is_none_reads_no_file(tmp_path, monkeypatch, caplog):
    settings = _mount_settings(tmp_path, [V02, V15])
    item = CorpusRegistry(settings).item_for_filename(V02)
    planted = settings.transcripts_dir / "v2" / f"{item.sha256}.json"
    _install(tmp_path, monkeypatch, settings, {V02: ("none", None)})
    planted.write_bytes(_transcript_bytes(item))  # a valid file its row does not name
    read: list[str] = []
    real_read_bytes = Path.read_bytes

    def recording_read_bytes(self):
        read.append(self.name)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", recording_read_bytes)
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        store = CourseStore(settings)
    assert store.lessons["industry-use-cases"].chapters == [] and store.lessons["industry-use-cases"].video_asset.transcript_state == "none"
    assert planted.name not in read and _rejections(caplog) == []


# ======================================================= R75-02: a malformed pinned file refuses its one item, never the load
# Codex review of b4ed56e: a list or an object in attestation.class or role raised TypeError, and a 400-digit cue start
# OverflowError, past the TranscriptRejected handling, so one pinned file could abort the course load. Each is now refused by
# its own rule; any other exception while one file is parsed or validated refuses that item as file.unexpected_input (the
# state file as state.unexpected_input); the log carries the item id and the rule id only. The rule ids are the numbered
# table "Transcript contract rules" of the Phase 11 spec's section 4.

import ast  # noqa: E402
import functools  # noqa: E402
import re  # noqa: E402
from types import SimpleNamespace  # noqa: E402

SPEC = REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md"
DEEP = 1000
# Each wrong value as the raw JSON text written in place of a field (NaN, Infinity and -0.0 as Python's json writes and reads
# them; the nesting is written directly, not through a recursive encoder).
WRONG_VALUES = {
    "list": '["x"]',
    "dict": '{"x": 1}',
    "null": "null",
    "bool": "true",
    "400-digit int": "9" * 400,
    "NaN": "NaN",
    "Infinity": "Infinity",
    "-0.0": "-0.0",
    "empty string": '""',
    "1 MB string": '"' + "a" * (1 << 20) + '"',
    "nesting 1,000 deep": "[" * DEEP + "]" * DEEP,
    # D2-01: an escaped lone surrogate and an escaped bidirectional override (NaN is above).
    "lone surrogate": '"\\ud83d"',
    "bidi control": '"\\u202e"',
}
# The synthetic fixture whose every field the matrix replaces (_transcript_bytes for V02 and V15 of a _mount_settings
# build): its bytes are pinned, so a changed fixture changes this test knowingly.
FIXTURE_SHA256 = {"aligned_transcript": "edc345496f3c222c98d7df5cea112806823a14789da97637a94bfcaca3839522", "author_note": "feebb5d115b04ba3fb8a678c4cc4a7f23ce7df0bb882db58e728b7c25063e978"}


def _paths(value, prefix: tuple = ()) -> list[tuple]:
    """Every field of a parsed document as a path of keys and indices, the document itself first."""
    found = [prefix]
    if isinstance(value, dict):
        for key, item in value.items():
            found.extend(_paths(item, prefix + (key,)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_paths(item, prefix + (index,)))
    return found


_SHAPE = SimpleNamespace(media_duration_s=60.0, item_id="shape", sha256="0" * 64, asset_filenames=["shape.mp4"])
FIELDS_BY_KIND = {kind: _paths(json.loads(_transcript_bytes(_SHAPE, kind))) for kind in ("aligned_transcript", "author_note")}
MATRIX = [(kind, path, value) for kind, paths in FIELDS_BY_KIND.items() for path in paths for value in WRONG_VALUES]
PLACEHOLDER = "wrong value"


def _with_raw(data: bytes, path: tuple, raw: str) -> bytes:
    """The file with the field at path written as the raw JSON text raw (the whole file when path is empty)."""
    if not path:
        return raw.encode("utf-8")
    document = json.loads(data)
    target = document
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = PLACEHOLDER
    text = json.dumps(document, ensure_ascii=False)
    assert text.count(json.dumps(PLACEHOLDER, ensure_ascii=False)) == 1
    return text.replace(json.dumps(PLACEHOLDER, ensure_ascii=False), raw).encode("utf-8")


@functools.lru_cache(maxsize=1)
def _spec_rules() -> dict[int, str]:
    """The numbered rule ids of the spec's "Transcript contract rules" table."""
    section = _lf(SPEC).split("**Transcript contract rules", 1)[1].split("\n\n", 2)[1]
    rules = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split(" | ")]
        if len(cells) == 3 and cells[0].isdigit():
            assert re.fullmatch(r"`[a-z0-9_.]+`", cells[1]), cells
            rules[int(cells[0])] = cells[1].strip("`")
    return rules


def _code_rules() -> set[str]:
    """Every rule id the contract and its readers can raise or log, read from the code: each literal rule, and each
    f-string template of _text, _number and _keys filled with the fields their callers pass (too_long for MAX_TEXT fields
    only, empty for calls that do not allow it)."""
    literal: set[str] = set()
    templates: dict[str, set[str]] = {}
    fields: dict[str, set[str]] = {"_text": set(), "_number": set(), "_keys": set()}
    may_be_empty: set[str] = set()
    position = {"_text": 1, "_number": 1, "_keys": 3}
    for module in (SERVICES / "transcript_contract.py", SERVICES / "transcripts.py"):
        tree = ast.parse(_lf(module))
        for function in [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]:
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in ("TranscriptRejected", "refused"):
                    first = node.args[0]
                    if isinstance(first, ast.Constant):
                        literal.add(first.value)
                    elif isinstance(first, ast.JoinedStr):
                        suffix = "".join(part.value for part in first.values if isinstance(part, ast.Constant))
                        templates.setdefault(function.name, set()).add(suffix)
                    elif isinstance(first, ast.Attribute) and first.attr.isupper():
                        literal.add(getattr(contract, first.attr))
                    elif not (isinstance(first, ast.Attribute) and first.attr == "rule") and not (isinstance(first, ast.Name) and first.id == "rule"):
                        raise AssertionError(ast.unparse(first))
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) in position:
                    argument = node.args[position[node.func.id]] if len(node.args) > position[node.func.id] else None
                    if isinstance(argument, ast.Constant):
                        fields[node.func.id].add(argument.value)
                        if node.func.id == "_text" and not any(keyword.arg == "allow_empty" for keyword in node.keywords):
                            may_be_empty.add(argument.value)
                if isinstance(node, ast.Assign) and any(getattr(target, "id", None) == "rule" for target in node.targets):
                    if isinstance(node.value, ast.Constant):
                        literal.add(node.value.value)
    literal |= {contract.UNEXPECTED_INPUT, contract.STATE_UNEXPECTED_INPUT}
    assert set(templates) == {"_text", "_number", "_keys"}, templates
    for function, suffixes in templates.items():
        for suffix in suffixes:
            for field in fields[function]:
                if (suffix != ".too_long" or field in contract.MAX_TEXT) and (suffix != ".empty" or field in may_be_empty):
                    literal.add(field + suffix)
    return literal


def test_the_spec_numbers_every_contract_rule_once_and_the_code_raises_no_other():
    rules = _spec_rules()
    assert sorted(rules) == list(range(1, len(rules) + 1)), "numbered 1..n in order"
    assert len(set(rules.values())) == len(rules), "each rule once"
    assert set(rules.values()) == _code_rules(), sorted(set(rules.values()) ^ _code_rules())
    # The two fail-closed rules are numbered rules of the contract, named once in the code.
    assert {contract.UNEXPECTED_INPUT, contract.STATE_UNEXPECTED_INPUT} <= set(rules.values())


@pytest.fixture(scope="module")
def matrix_build(tmp_path_factory):
    """One governed mount build approving V02 and V15 for the whole matrix: V02 carries the file under test, V15 a valid
    author note (the control in the same load)."""
    settings = _mount_settings(tmp_path_factory.mktemp("matrix"), [V02, V15])
    registry = CorpusRegistry(settings)
    return settings, registry.item_for_filename(V02), registry.item_for_filename(V15)


def _load(tmp_path, monkeypatch, caplog, settings, primary_kind: str, primary: bytes, companion):
    _install(tmp_path, monkeypatch, settings, {V02: (primary_kind, primary), V15: ("author_note", _transcript_bytes(companion, "author_note"))})
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        store = CourseStore(settings)
    lesson = store.lessons["industry-use-cases"]
    documentary = lesson.companion_videos[0]
    # The control in the same load: V15's valid author note is still served.
    assert documentary.filename == V15 and documentary.transcript_state == "author_note"
    assert [chapter.id for chapter in lesson.companion_chapters[documentary.id]] == ["part-one", "part-two"]
    return lesson


def test_the_matrix_fixture_is_the_pinned_one_and_serves_its_chapters(matrix_build, tmp_path, monkeypatch, caplog):
    settings, item, companion = matrix_build
    for kind, pinned in FIXTURE_SHA256.items():
        data = _transcript_bytes(item, kind)
        assert sha256_hex(data) == pinned, kind
        assert _paths(json.loads(data)) == FIELDS_BY_KIND[kind], kind
        caplog.clear()
        lesson = _load(tmp_path, monkeypatch, caplog, settings, kind, data, companion)
        assert lesson.video_asset.transcript_state == kind and [chapter.id for chapter in lesson.chapters] == ["part-one", "part-two"]
        assert _rejections(caplog) == []
    assert len(MATRIX) == sum(len(paths) for paths in FIELDS_BY_KIND.values()) * len(WRONG_VALUES)


@pytest.mark.parametrize(("kind", "path", "value"), MATRIX, ids=[f"{kind}:{'.'.join(map(str, path)) or 'file'}:{value}" for kind, path, value in MATRIX])
def test_every_field_with_every_wrong_value_refuses_that_one_item_by_a_contract_rule(matrix_build, tmp_path, monkeypatch, caplog, kind, path, value):
    settings, item, companion = matrix_build
    data = _with_raw(_transcript_bytes(item, kind), path, WRONG_VALUES[value])
    lesson = _load(tmp_path, monkeypatch, caplog, settings, kind, data, companion)
    assert lesson.chapters == [] and lesson.video_asset.transcript_state == "none"
    events = _rejections(caplog)
    assert len(events) == 1 and set(events[0]) == {"event", "item_id", "rule"}, events
    assert events[0]["event"] == "transcripts.rejected" and events[0]["item_id"] == item.item_id
    # A precise rule of the contract, never the fail-closed one: every wrong type is a refusal the contract names.
    assert events[0]["rule"] in set(_spec_rules().values()) and events[0]["rule"] != contract.UNEXPECTED_INPUT, events
    assert CUE_WORD not in caplog.text


@pytest.mark.parametrize(("field", "value", "rule"), [
    ("class", ["asr_review"], "attestation.class"),
    ("class", {"asr_review": 1}, "attestation.class"),
    ("role", ["content_owner"], "attestation.role"),
    ("role", {"content_owner": 1}, "attestation.role"),
])
def test_an_unhashable_attestation_class_or_role_is_refused_by_its_rule(matrix_build, tmp_path, monkeypatch, caplog, field, value, rule):
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(_bytes(_set(f"attestation.{field}", value)(_aligned())), ITEM)
    assert refused.value.rule == rule
    settings, item, companion = matrix_build
    document = json.loads(_transcript_bytes(item))
    document["attestation"][field] = value
    lesson = _load(tmp_path, monkeypatch, caplog, settings, "aligned_transcript", _bytes(document), companion)
    assert lesson.chapters == [] and _rejections(caplog) == [{"event": "transcripts.rejected", "item_id": item.item_id, "rule": rule}]


@pytest.mark.parametrize(("raw", "rule"), [
    ("9" * 400, "number.too_large"),
    ("-" + "9" * 400, "number.too_large"),
    ("NaN", "number.not_finite"),
    ("Infinity", "number.not_finite"),
    ("-Infinity", "number.not_finite"),
    ("1e400", "number.not_finite"),
    ("-0.0", "number.negative_zero"),
    ("true", "cue.start.not_number"),
    ("false", "cue.start.not_number"),
])
def test_a_number_out_of_float_range_non_finite_negative_zero_or_boolean_is_refused_by_its_rule(raw, rule):
    data = _with_raw(_bytes(_aligned()), ("cues", 0, "start"), raw)
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(data, ITEM)
    assert refused.value.rule == rule and SENTINEL not in str(refused.value)


@pytest.mark.parametrize(("depth", "rule"), [(contract.MAX_DEPTH, "text.not_text"), (contract.MAX_DEPTH + 1, "json.too_deep"),
                                             (DEEP, "json.too_deep"), (100_000, "json.malformed")])
def test_nesting_past_the_bound_is_refused_before_any_recursive_check(depth, rule):
    # 1,000 levels parse and then overflowed the recursive NFC walk (RecursionError); 100,000 overflow the parser itself,
    # which is json.malformed (D2-02).
    # A cue's text sits at depth 3 (file, cues, cue), so a list nested n deep there makes the file depth 3 + n.
    data = _with_raw(_bytes(_aligned()), ("cues", 0, "text"), "[" * (depth - 3) + "]" * (depth - 3))
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(data, ITEM)
    assert refused.value.rule == rule


def _attestation_as_at_b4ed56e(document, kind, has_summary):
    # b4ed56e's membership test, without the str check: a list or an object raises TypeError.
    if document["attestation"]["class"] not in contract.ATTESTATION_CLASSES:
        raise TranscriptRejected("attestation.class", "attestation")
    return document["attestation"]


@pytest.mark.parametrize("fault", ["a TypeError of b4ed56e's attestation check", "TypeError", "OverflowError", "RecursionError",
                                   "KeyError", "AttributeError", "MemoryError"])
def test_any_other_exception_refuses_that_one_item_and_logs_only_its_rule(matrix_build, tmp_path, monkeypatch, caplog, fault):
    settings, item, companion = matrix_build
    document = json.loads(_transcript_bytes(item))
    if fault.startswith("a TypeError"):
        # An unexpected-type case: b4ed56e's check put back, and a list in attestation.class. V15's valid note is the control.
        document["attestation"]["class"] = ["asr_review", CUE_WORD]
        monkeypatch.setattr(contract, "_attestation", _attestation_as_at_b4ed56e)
        lesson = _load(tmp_path, monkeypatch, caplog, settings, "aligned_transcript", _bytes(document), companion)
    else:
        def raising(*args, **kwargs):
            raise {"TypeError": TypeError, "OverflowError": OverflowError, "RecursionError": RecursionError, "KeyError": KeyError,
                   "AttributeError": AttributeError, "MemoryError": MemoryError}[fault](f"{CUE_WORD} quoted from the file")

        # Any fault inside the contract; it would refuse the control too, so only V02 is named here.
        monkeypatch.setattr(contract, "_chapters", raising)
        _install(tmp_path, monkeypatch, settings, {V02: ("aligned_transcript", _bytes(document))})
        with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
            store = CourseStore(settings)
        lesson = store.lessons["industry-use-cases"]
    assert lesson.chapters == [] and lesson.video_asset.transcript_state == "none"
    assert _rejections(caplog) == [{"event": "transcripts.rejected", "item_id": item.item_id, "rule": contract.UNEXPECTED_INPUT}]
    assert CUE_WORD not in caplog.text and "quoted" not in caplog.text and "Traceback" not in caplog.text


STATE_FIELDS = ["file", "format", "note", "videos", "videos.<sha>", "videos.<sha>.item_id", "videos.<sha>.transcript",
                "videos.<sha>.transcript_sha256"]


def _state_with_raw(item, data: bytes, field: str, raw: str) -> bytes:
    state = {"format": contract.STATE_FORMAT, "note": "fixture",
             "videos": {item.sha256: {"item_id": item.item_id, "transcript": "aligned_transcript", "transcript_sha256": sha256_hex(data)}}}
    path = tuple() if field == "file" else tuple(item.sha256 if part == "<sha>" else part for part in field.split("."))
    return _with_raw(_bytes(state), path, raw)


@pytest.mark.parametrize(("field", "value"), [(field, value) for field in STATE_FIELDS for value in WRONG_VALUES],
                         ids=[f"{field}:{value}" for field in STATE_FIELDS for value in WRONG_VALUES])
def test_every_state_field_with_every_wrong_value_serves_none_and_logs_its_rule_once(matrix_build, tmp_path, monkeypatch, caplog, field, value):
    settings, item, _ = matrix_build
    data = _transcript_bytes(item)
    (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(data)
    state = _state_with_raw(item, data, field, WRONG_VALUES[value])
    path = tmp_path / "state.json"
    path.write_bytes(state)
    monkeypatch.setattr(contract, "state_file_path", lambda: path)
    monkeypatch.setattr(contract, "MEDIA_TEXT_STATE_SHA256", sha256_hex(state))  # the matching pin: the contract decides
    monkeypatch.setattr(transcripts_module, "_STATE_REJECTION_LOGGED", False)
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        stores = [CourseStore(settings), CourseStore(settings)]
    for store in stores:
        assert _timestamped(store) == []
        assert {asset.transcript_state for asset in store.overview.source_assets if asset.kind == "video"} == {"none"}
    events = _rejections(caplog)
    assert len(events) == 1 and set(events[0]) == {"event", "rule"} and events[0]["event"] == "transcripts.state_rejected", events
    assert events[0]["rule"] in set(_spec_rules().values()) and events[0]["rule"] != contract.STATE_UNEXPECTED_INPUT, events


@pytest.mark.parametrize("fault", [TypeError, OverflowError, RecursionError, KeyError, MemoryError])
def test_any_other_exception_in_the_state_reader_serves_none_and_logs_only_its_rule(tmp_path, monkeypatch, caplog, fault):
    settings = _mount_settings(tmp_path, [V02, V15])

    def raising(*args, **kwargs):
        raise fault(f"{CUE_WORD} quoted from the state file")

    monkeypatch.setattr(contract, "parse_state", raising)
    monkeypatch.setattr(transcripts_module, "_STATE_REJECTION_LOGGED", False)
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        stores = [CourseStore(settings), CourseStore(settings)]
    for store in stores:
        assert {asset.transcript_state for asset in store.overview.source_assets if asset.kind == "video"} == {"none"}
    assert _rejections(caplog) == [{"event": "transcripts.state_rejected", "rule": contract.STATE_UNEXPECTED_INPUT}]
    assert CUE_WORD not in caplog.text and "quoted" not in caplog.text


def test_check_transcripts_reports_any_other_exception_by_rule_never_its_text(tmp_path, monkeypatch, matrix_build):
    module = _validate_corpus()
    settings, item, _ = matrix_build
    registry = CorpusRegistry(settings)
    data = _transcript_bytes(item)
    _install(tmp_path, monkeypatch, settings, {V02: ("aligned_transcript", data)})

    def raising(*args, **kwargs):
        raise TypeError(f"{CUE_WORD} quoted from the file")

    monkeypatch.setattr(contract, "validate_transcript", raising)
    problems, _ = module.check_transcripts(registry, settings.transcripts_dir)
    assert f"{item.item_id}: {contract.UNEXPECTED_INPUT}" in problems and not any(CUE_WORD in problem for problem in problems)
    monkeypatch.setattr(contract, "parse_state", raising)
    assert module.check_transcripts(registry, settings.transcripts_dir)[0] == [f"state file: {contract.STATE_UNEXPECTED_INPUT}"]


def test_a_state_row_naming_another_item_serves_nothing_for_that_video(matrix_build, tmp_path, monkeypatch, caplog):
    # Found by the state matrix: a row keyed by V02's sha256 but naming V15's item id served V02's chapters. The strict reader
    # now refuses it, and the event names the manifest item, never the row's text.
    settings, item, companion = matrix_build
    data = _transcript_bytes(item)
    (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(data)
    state = _bytes({"format": contract.STATE_FORMAT, "note": "fixture", "videos": {
        item.sha256: {"item_id": companion.item_id, "transcript": "aligned_transcript", "transcript_sha256": sha256_hex(data)}}})
    path = tmp_path / "state.json"
    path.write_bytes(state)
    monkeypatch.setattr(contract, "state_file_path", lambda: path)
    monkeypatch.setattr(contract, "MEDIA_TEXT_STATE_SHA256", sha256_hex(state))
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        store = CourseStore(settings)
    lesson = store.lessons["industry-use-cases"]
    assert lesson.chapters == [] and lesson.video_asset.transcript_state == "none"
    assert _rejections(caplog) == [{"event": "transcripts.rejected", "item_id": item.item_id, "rule": "file.state_item_mismatch"}]


@pytest.mark.parametrize("key", ["note", "item_id"])
@pytest.mark.parametrize(("value", "rule"), [("fixture\u0007", "text.control_character"), ("Cafe\u0301", "text.not_nfc"),
                                             ("x" * 1001, "text.too_long")])
def test_every_string_of_the_state_file_is_checked_as_a_transcript_s_are(key, value, rule):
    # Found by the state matrix: a row's item id was checked only as a non-empty string, so a megabyte passed.
    state = json.loads(state_file_path().read_text(encoding="utf-8"))
    (state if key == "note" else next(iter(state["videos"].values())))[key] = value
    with pytest.raises(TranscriptRejected) as refused:
        parse_state(_bytes(state), pinned=None)
    assert refused.value.rule == rule


# Addendum E4 (the lead's addendum to 4631b39): a state-file key that is not a sha256 was raised as its own index, so
# --check-transcripts printed it verbatim and at any length (a probe printed 1,048,604 characters), and the comment above
# the state reader said every state string was capped when keys were not. A row's key is now named by its position, and
# every object key is held to 100 characters (rule key.too_long).
STATE_KEYS = {"sentence": ("a sentence quoted from the state file", "state.sha256"), "upper_case_hex": ("A" * 64, "state.sha256"),
              "long": ("k" * 101, "key.too_long"), "a_megabyte": ("k" * 1_048_576, "key.too_long")}


@pytest.mark.parametrize("name", list(STATE_KEYS))
def test_a_state_key_is_never_echoed_and_is_held_to_100_characters(matrix_build, tmp_path, monkeypatch, caplog, name):
    key, rule = STATE_KEYS[name]
    settings, item, _ = matrix_build
    data = _transcript_bytes(item)
    (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(data)
    row = {"item_id": item.item_id, "transcript": "aligned_transcript", "transcript_sha256": sha256_hex(data)}
    state = _bytes({"format": contract.STATE_FORMAT, "note": "fixture",
                    "videos": {item.sha256: row, key: {**row, "item_id": "another-item"}}})
    with pytest.raises(TranscriptRejected) as refused:
        parse_state(state, pinned=None)
    # The second row is named by its position; a key over the cap by the file, before any row is read.
    assert (refused.value.rule, refused.value.index) == (rule, 1 if rule == "state.sha256" else "state")
    assert str(refused.value) == f"{rule} at {refused.value.index}"
    path = tmp_path / "state.json"
    path.write_bytes(state)
    monkeypatch.setattr(contract, "state_file_path", lambda: path)
    monkeypatch.setattr(contract, "MEDIA_TEXT_STATE_SHA256", sha256_hex(state))
    # validate_corpus.py --check-transcripts prints the rule and the place, never the key.
    problems, _ = _validate_corpus().check_transcripts(CorpusRegistry(settings), settings.transcripts_dir)
    assert problems == [f"state file: {rule} at {refused.value.index}"], [problem[:80] for problem in problems]
    # The API's event stays the rule alone.
    monkeypatch.setattr(transcripts_module, "_STATE_REJECTION_LOGGED", False)
    with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
        CourseStore(settings)
    assert _rejections(caplog) == [{"event": "transcripts.state_rejected", "rule": rule}]
    assert key[:40] not in caplog.text
    # Control: the same state without the second row is read, and a sha256 key of 64 characters is within the cap.
    assert list(parse_state(_bytes({"format": contract.STATE_FORMAT, "note": "fixture", "videos": {item.sha256: row}}),
                            pinned=None)) == [item.sha256]


# ------------------------------------------------------------------------------------------------ D2-01, D2-03 (lead's review of b4ed56e)

LONE_SURROGATES = ("\ud800", "\udbff", "\udc00", "\udfff", "\ud83d")
SERVED_STRINGS = ("chapters.0.title", "chapters.0.summary", "chapters.0.excerpt", "cues.0.text")


def test_the_bidi_controls_are_exactly_the_embeddings_overrides_and_isolates():
    assert contract.BIDI_CONTROLS == frozenset(map(chr, [*range(0x202A, 0x202F), *range(0x2066, 0x206A)]))
    assert len(contract.BIDI_CONTROLS) == 9
    # The source spells them as escapes: no raw control in the contract, its loader or this module (a reviewer reads
    # what the code holds).
    for path in (Path(contract.__file__), Path(contract.__file__).with_name("transcripts.py"), Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert contract.BIDI_CONTROLS.isdisjoint(text), path.name


@pytest.mark.parametrize("char", [*LONE_SURROGATES, *sorted(contract.BIDI_CONTROLS)], ids=lambda char: f"U+{ord(char):04X}")
def test_every_string_leaf_with_a_lone_surrogate_or_bidi_control_is_refused_by_its_rule(char):
    # D2-01: json.loads accepts an escaped lone surrogate ("\ud83d"), which b4ed56e served; the lesson's JSON response
    # could then not be encoded as UTF-8 (a 500). Every string of the file, at every position, is refused by its rule.
    rule = "text.surrogate" if 0xD800 <= ord(char) <= 0xDFFF else "text.bidi_control"
    document = _aligned()
    leaves = [path for path in _paths(document) if isinstance(functools.reduce(lambda value, part: value[part], path, document), str)]
    assert len(leaves) == 26 and set(leaves) >= {tuple(int(part) if part.isdigit() else part for part in served.split("."))
                                                 for served in SERVED_STRINGS}
    for path in leaves:
        # format and kind are compared with their one accepted string first, so they keep their own precise rule.
        expected = {("format",): "file.format", ("kind",): "file.kind"}.get(path, rule)
        for written in (char, f"x{char}", f"{char}x"):
            changed = copy.deepcopy(document)
            target = functools.reduce(lambda value, part: value[part], path[:-1], changed)
            target[path[-1]] = target[path[-1]] + written
            with pytest.raises(TranscriptRejected) as refused:
                validate_transcript(_bytes(changed), ITEM)
            assert refused.value.rule == expected, (path, written)
    # A key: checked as every key is, after the file's own keys.
    changed = copy.deepcopy(document)
    changed["source"][f"tool{char}"] = "x"
    with pytest.raises(TranscriptRejected) as refused:
        validate_transcript(_bytes(changed), ITEM)
    assert refused.value.rule == ("key.surrogate" if rule == "text.surrogate" else "key.bidi_control")


def test_an_escaped_surrogate_pair_is_one_character_and_is_served():
    data = _bytes(_aligned()).replace(f"Title {SENTINEL}".encode(), b"Title \\ud83d\\ude00")
    assert validate_transcript(data, ITEM).chapters[0].title == "Title \U0001F600"


def test_the_utf8_backstop_refuses_any_string_the_surrogate_check_misses(monkeypatch):
    # The backstop: a string that cannot be encoded as UTF-8 is refused whatever the character check before it says.
    monkeypatch.setattr(contract, "_has_surrogate", lambda value: False)
    for path in SERVED_STRINGS:
        with pytest.raises(TranscriptRejected) as refused:
            validate_transcript(_bytes(_set(path, "\ud83d")(_aligned())), ITEM)
        assert refused.value.rule == "text.not_utf8", path


def test_a_lone_surrogate_or_bidi_control_never_reaches_a_served_response(matrix_build, tmp_path, monkeypatch, caplog):
    from fastapi.testclient import TestClient
    from starlette.responses import JSONResponse

    from app.api.routes import content
    from app.main import app

    # The failure b4ed56e had: a served string holding a lone surrogate cannot be rendered (the 500).
    with pytest.raises(UnicodeEncodeError):
        JSONResponse(content={"title": "Part \ud83d"})
    settings, item, companion = matrix_build
    client = TestClient(app, raise_server_exceptions=False)
    for raw, rule in ((b"\\ud83d", "text.surrogate"), (b"\\udfff", "text.surrogate"), (b"\\u202e", "text.bidi_control"),
                      ("\u2067".encode(), "text.bidi_control")):
        # In the title, the excerpt and the first cue's text at once (the excerpt still a substring of its cues).
        data = _transcript_bytes(item).replace(CUE_WORD.encode(), raw)
        assert data.count(raw) == 3
        _install(tmp_path, monkeypatch, settings, {V02: ("aligned_transcript", data),
                                                   V15: ("author_note", _transcript_bytes(companion, "author_note"))})
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
            store = CourseStore(settings)
        monkeypatch.setattr(content, "get_course_store", lambda store=store: store)
        # The response first: with the surrogate served, this is the 500 b4ed56e gave.
        response = client.get("/content/lessons/industry-use-cases")
        assert response.status_code == 200, (raw, response.status_code)
        assert client.get("/content/course").status_code == 200
        body = response.json()
        assert body["chapters"] == [] and body["video_asset"]["transcript_state"] == "none"
        assert [chapter["id"] for chapters in body["companion_chapters"].values() for chapter in chapters] == ["part-one", "part-two"]
        assert _rejections(caplog) == [{"event": "transcripts.rejected", "item_id": item.item_id, "rule": rule}], raw


def test_the_state_path_never_follows_the_working_directory(tmp_path, monkeypatch, caplog):
    # D2-03: a state file and its matching transcript planted under the working directory are never read, also when the
    # code pin in force is the planted file's own.
    settings = _mount_settings(tmp_path, [V02, V15])
    item = CorpusRegistry(settings).item_for_filename(V02)
    data = _transcript_bytes(item)
    (settings.transcripts_dir / "v2" / f"{item.sha256}.json").write_bytes(data)
    planted = _bytes({"format": contract.STATE_FORMAT, "note": "planted", "videos": {
        item.sha256: {"item_id": item.item_id, "transcript": "aligned_transcript", "transcript_sha256": sha256_hex(data)}}})
    (tmp_path / "corpus" / "public").mkdir(parents=True)
    (tmp_path / "corpus" / "public" / "media_text_state.json").write_bytes(planted)
    before = contract.state_file_path()
    monkeypatch.chdir(tmp_path)
    assert contract.state_file_path() == before and before.is_absolute() and tmp_path not in before.parents
    for pin, events in ((contract.MEDIA_TEXT_STATE_SHA256, []),
                        (sha256_hex(planted), [{"event": "transcripts.state_rejected", "rule": "state.off_pin"}])):
        monkeypatch.setattr(contract, "MEDIA_TEXT_STATE_SHA256", pin)
        monkeypatch.setattr(transcripts_module, "_STATE_REJECTION_LOGGED", False)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="qcai.api.transcripts"):
            store = CourseStore(settings)
        assert _timestamped(store) == [] and store.lessons["industry-use-cases"].video_asset.transcript_state == "none"
        # The committed state file was read: with its own pin it names no synthetic video; with the planted file's pin it
        # is refused off the pin, and the planted file is still not read.
        assert _rejections(caplog) == events
