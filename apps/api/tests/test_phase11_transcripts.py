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
