"""Phase 11 slice 11-B, C2: an unbound item is unservable in every mode, and no catalogue holds two near-duplicate videos
or an unbound one (design E13; AC-11-4 "no duplicate lecture asset", first half; PD-105, PD-106).

What this proves: the 2026 video (Q-10, unbound) is the same 404 by name and by its one id (canonical and legacy coincide) under ASSET_SOURCE checkout
with enforcement on and off and under mount; governance is decided before any file is looked at; no development, governed
checkout or governed mount build lists, serves or binds two videos the shipped near-duplicate rule flags, or an unbound
one. What it cannot prove: that two videos are not the same lecture re-exported with another duration (the rule sees hash,
size, duration and the frozen chapters only; a decoded fingerprint is deferred), nor anything about the repository's own
LFS copies (DI-20). Removing the 2026 file or rebinding the clinical lesson is the Content Owner's (Q-10, D-16; DI-178).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

import app.api.routes.assets as assets
from app.core.config import ALL_VIDEO_NAMES, MEDIA_STORE_VIDEO_NAMES, SOURCE_DOCUMENT_NAMES, SOURCE_VIDEO_NAMES, Settings
from app.core.config_package import get_config_package
from app.core.corpus_governance import CorpusRegistry
from app.core.manifest_v2 import compute_corpus_version
from app.core.media_store import object_path
from app.core.near_duplicates import (
    Candidate,
    catalogue_candidates,
    catalogue_duplicates,
    catalogue_video_names,
    check_catalogue,
    unbound_item_ids,
)
from app.core.source_assets import legacy_source_asset_id, source_asset_id, source_asset_lookup_ids
from app.services.content_assembler import CourseStore

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
REPO_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
V05 = "Quantum Computing and Artificial Intelligence 2025.mp4"
V06 = "Quantum Computing and Artificial Intelligence 2026.mp4"
V13, V14, V15 = MEDIA_STORE_VIDEO_NAMES
NOT_APPROVED = (404, "Source asset is not approved for public service.")
NOT_FOUND = (404, "Source asset not found.")
ORIGINS = ["https://qantumlearn.academy"]
# The eight legacy ids an approved video shares with its same-stem (never approved) document.
SHARED = [name for name in SOURCE_VIDEO_NAMES
          if any(legacy_source_asset_id(name) == legacy_source_asset_id(document) for document in SOURCE_DOCUMENT_NAMES)]
# D1-01: the 2026 video has one id, its canonical id equal to its legacy id; each by-id case below loops over the lookup ids,
# pinned here, so a second id the resolver would accept is tested the day it appears.
V06_IDS = source_asset_lookup_ids(V06)


def _governed(**extra) -> Settings:
    return Settings(_env_file=None, environment="production", enforce_corpus_governance=True, allowed_origins=ORIGINS, **extra)


def _manifest(tmp_path: Path, edit) -> Path:
    payload = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    edit(payload)
    payload["corpus_version"] = compute_corpus_version(payload["items"], payload["span_scheme"])
    path = tmp_path / f"manifest-{hashlib.sha256(json.dumps(payload).encode()).hexdigest()[:8]}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _approve_v06(payload):
    for item in payload["items"]:
        if V06 in item["asset_filenames"]:
            item["public_service"] = True


def _refusal(resolver, value) -> tuple[int, str]:
    with pytest.raises(HTTPException) as refused:
        resolver(value)
    return refused.value.status_code, refused.value.detail


def _use(monkeypatch, settings: Settings) -> None:
    monkeypatch.setattr(assets, "get_settings", lambda: settings)


# ============================================================================================ unbound is unservable


def test_the_unbound_video_is_404_by_name_and_by_both_ids_with_enforcement_on_and_off(tmp_path, monkeypatch):
    """The 2026 video is the same 404 by name and by its one id (canonical and legacy coincide; the name keeps its
    earlier wording), with enforcement on and off, and with its item approved in a fixture manifest."""
    assert len(SHARED) == 8
    approved_2026 = _manifest(tmp_path, _approve_v06)
    for settings in (Settings(_env_file=None), Settings(_env_file=None, enforce_corpus_governance=False),
                     _governed(), _governed(corpus_manifest_path=str(approved_2026))):
        _use(monkeypatch, settings)
        registry = CorpusRegistry(settings)
        assert registry.is_servable_asset(V06) is False and registry.is_bound(V06) is False
        assert _refusal(assets._resolve_asset_path, V06) == NOT_APPROVED
        assert V06_IDS == [legacy_source_asset_id(V06)] == [source_asset_id(V06, "video")]
        for asset_id in V06_IDS:
            assert _refusal(assets._resolve_asset_path_by_id, asset_id) == NOT_APPROVED
        # The approved 2025 video next to it is still served where it is on disk (the repository's LFS copy).
        path, logical, size = assets._resolve_asset_path(V05)
        assert (logical, size) == (V05, None) and path.name == V05


def test_the_unbound_video_is_404_under_mount_even_when_approved(tmp_path, monkeypatch):
    names = [name for name in ALL_VIDEO_NAMES]
    objects = {name: f"synthetic object {index} {name}\n".encode() * (index + 1) for index, name in enumerate(names)}
    root = tmp_path / "media"
    for data in objects.values():
        path = object_path(root, hashlib.sha256(data).hexdigest())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def approve_all(payload):
        for item in payload["items"]:
            name = (item["asset_filenames"] or [None])[0]
            item["public_service"] = name in objects
            if name in objects:
                sha = hashlib.sha256(objects[name]).hexdigest()
                item.update(sha256=sha, size_bytes=len(objects[name]), version=f"sha256:{sha[:16]}")

    settings = _governed(corpus_manifest_path=str(_manifest(tmp_path, approve_all)), asset_source="mount", source_media_root=str(root))
    _use(monkeypatch, settings)
    assert _refusal(assets._resolve_asset_path, V06) == NOT_APPROVED
    assert V06_IDS == [legacy_source_asset_id(V06)] == [source_asset_id(V06, "video")]
    for asset_id in V06_IDS:
        assert _refusal(assets._resolve_asset_path_by_id, asset_id) == NOT_APPROVED
    assert assets._resolve_asset_path(V14)[1:] == (V14, len(objects[V14]))


def test_by_id_reads_no_file_before_governance(tmp_path, monkeypatch):
    checked: list[str] = []
    real_exists = Path.exists

    def recording_exists(self, *args, **kwargs):
        checked.append(self.name)
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", recording_exists)
    # Development: the unbound video's file is never looked at, by name or by its one id. (Settings may look at its own
    # marker files to find the project root; the requested asset is what must not be looked at.)
    _use(monkeypatch, Settings(_env_file=None))
    assert V06_IDS == [legacy_source_asset_id(V06)] == [source_asset_id(V06, "video")]
    for call, value in ((assets._resolve_asset_path, V06), *((assets._resolve_asset_path_by_id, asset_id) for asset_id in V06_IDS)):
        checked.clear()
        _refusal(call, value)
        assert V06 not in checked, checked
    # Governed: a shared legacy id never looks at its unapproved document, only at the approved video it serves.
    _use(monkeypatch, _governed())
    for video in SHARED:
        checked.clear()
        path, logical, _ = assets._resolve_asset_path_by_id(legacy_source_asset_id(video))
        assert logical == video
        document = next(name for name in SOURCE_DOCUMENT_NAMES if legacy_source_asset_id(name) == legacy_source_asset_id(video))
        assert document not in checked and video in checked, checked


@pytest.mark.parametrize("enforced", [False, True])
@pytest.mark.parametrize("document_on_disk", [True, False])
def test_a_colliding_legacy_id_resolves_in_all_four_cases(tmp_path, monkeypatch, enforced, document_on_disk):
    video = SHARED[0]
    document = next(name for name in SOURCE_DOCUMENT_NAMES if legacy_source_asset_id(name) == legacy_source_asset_id(video))
    root = tmp_path / "assets"
    root.mkdir()
    (root / video).write_bytes(b"synthetic video bytes")
    if document_on_disk:
        (root / document).write_bytes(b"synthetic document bytes")
    settings = (_governed(source_assets_root=str(root), corpus_manifest_path=str(REPO_MANIFEST)) if enforced
                else Settings(_env_file=None, source_assets_root=str(root), corpus_manifest_path=str(REPO_MANIFEST)))
    _use(monkeypatch, settings)
    _, logical, _ = assets._resolve_asset_path_by_id(legacy_source_asset_id(video))
    # PD-105's table: only enforcement on with the document on disk changes (it was 404: the unapproved document was found
    # first); the approved video is served, as under mount.
    assert logical == (document if document_on_disk and not enforced else video)
    # Neither file on disk: 404 in every case.
    (root / video).unlink()
    if document_on_disk:
        (root / document).unlink()
    assert _refusal(assets._resolve_asset_path_by_id, legacy_source_asset_id(video))[0] == 404


# ============================================================================================ the catalogue invariant


def _distinct_objects(names: list[str]) -> dict[str, bytes]:
    # Sizes differ by more than the rule's 1% size ratio, so synthetic bytes are not a near-duplicate by construction.
    return {name: f"synthetic media object for {name}\n".encode() + b"." * (5000 * (index + 1)) for index, name in enumerate(names)}


def _mount_store(tmp_path: Path, names: list[str]) -> CourseStore:
    objects = _distinct_objects(names)
    root = tmp_path / "media"
    for data in objects.values():
        path = object_path(root, hashlib.sha256(data).hexdigest())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def approve(payload):
        for item in payload["items"]:
            name = (item["asset_filenames"] or [None])[0]
            item["public_service"] = name in objects
            if name in objects:
                sha = hashlib.sha256(objects[name]).hexdigest()
                item.update(sha256=sha, size_bytes=len(objects[name]), version=f"sha256:{sha[:16]}")

    return CourseStore(_governed(corpus_manifest_path=str(_manifest(tmp_path, approve)), asset_source="mount", source_media_root=str(root)))


def test_no_build_lists_serves_or_binds_two_near_duplicate_videos(tmp_path):
    approved = [name for name in ALL_VIDEO_NAMES if name != V06]
    builds = {
        "development": CourseStore(Settings(_env_file=None)),
        "governed checkout": CourseStore(_governed()),
        "governed mount": _mount_store(tmp_path, approved),
    }
    for label, store in builds.items():
        names = catalogue_video_names(store)
        assert names and V06 not in names, label
        assert check_catalogue(store) == [], label
    # The mount build binds all three documentaries as companions; the invariant sees them.
    assert {V13, V14, V15} <= set(catalogue_video_names(builds["governed mount"]))


def test_a_planted_duplicate_companion_is_found():
    store = CourseStore(Settings(_env_file=None))
    registry = CorpusRegistry(store.settings)
    names = catalogue_video_names(store)
    candidates = catalogue_candidates(names, registry, store.settings)
    v05 = next(candidate for candidate, name in zip(candidates, names, strict=True) if name == V05)
    planted = dataclasses.replace(v05, item_id="planted-companion", chapter_text=None)
    problems = catalogue_duplicates([*candidates, planted], store.package.near_duplicate, frozenset())
    assert len(problems) == 1 and problems[0].startswith(f"{v05.item_id} ~ planted-companion: equal sha256; equal size")
    # catalogue_video_names reads companions: a companion that is the primary of another lesson is still listed once.
    lesson = next(iter(store.lessons.values()))
    stub = SimpleNamespace(overview=SimpleNamespace(source_assets=[]), lessons={
        "a": SimpleNamespace(video_asset=lesson.video_asset, companion_videos=[SimpleNamespace(filename=V14)]),
        "b": SimpleNamespace(video_asset=None, companion_videos=[SimpleNamespace(filename=V14), SimpleNamespace(filename=V15)])})
    assert catalogue_video_names(stub) == [lesson.video_asset.filename, V14, V15]


def test_a_bound_v06_fixture_is_a_duplicate_of_v05():
    registry = CorpusRegistry(Settings(_env_file=None))
    package = get_config_package(registry.settings)
    candidates = catalogue_candidates([V05, V06], registry, registry.settings)
    # As if bound: the shipped rule alone flags the pair (575.176 s each, size ratio 0.0007 below 0.01).
    problems = catalogue_duplicates(candidates, package.near_duplicate, frozenset())
    assert len(problems) == 1 and "mp4-mvhd-v1" in problems[0]
    # As it is: unbound, so it is a problem even before the pair.
    assert unbound_item_ids(registry, [V05, V06]) == frozenset({candidates[1].item_id})
    assert catalogue_duplicates(candidates, package.near_duplicate, unbound_item_ids(registry, [V05, V06]))[0] == (
        f"{candidates[1].item_id}: unbound (Q-10) but in the catalogue")


def test_the_three_documentaries_are_distinct_under_the_shipped_rule():
    registry = CorpusRegistry(Settings(_env_file=None))
    package = get_config_package(registry.settings)
    documentaries = catalogue_candidates([V13, V14, V15], registry, registry.settings)
    assert {candidate.duration_s for candidate in documentaries} == {900.0}
    ratios = sorted(round(abs(a.size_bytes - b.size_bytes) / max(a.size_bytes, b.size_bytes), 4)
                    for index, a in enumerate(documentaries) for b in documentaries[index + 1:])
    assert ratios == [0.0222, 0.0314, 0.0529] and min(ratios) > package.near_duplicate.video_size_ratio_tolerance
    assert catalogue_duplicates(documentaries, package.near_duplicate, frozenset()) == []


def test_the_legacy_baseline_inputs_still_hold_the_2026_video():
    # served() and is_public_asset are the AC-2-5 baseline's and the calibration's inputs: E13 changes neither.
    settings = Settings(_env_file=None)
    registry = CorpusRegistry(settings)
    assert V06 in [path.name for path in registry.served(settings.source_videos)]
    assert registry.is_public_asset(V06) is True and registry.is_servable_asset(V06) is False


def test_a_lesson_without_a_video_is_accepted():
    stub = SimpleNamespace(overview=SimpleNamespace(source_assets=[]), lessons={
        "foundations": SimpleNamespace(video_asset=None, companion_videos=None),
        "other": SimpleNamespace(video_asset=None, companion_videos=[])})
    assert catalogue_video_names(stub) == []
    assert catalogue_duplicates([], get_config_package(Settings(_env_file=None)).near_duplicate, frozenset()) == []
    # Every real lesson is read whatever its count, a video-less one included.
    store = CourseStore(Settings(_env_file=None))
    assert all(lesson.video_asset is None or lesson.video_asset.filename in catalogue_video_names(store) for lesson in store.lessons.values())


def test_validate_corpus_runs_the_catalogue_invariant(capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("validate_corpus_catalogue", REPO_ROOT / "scripts" / "validate_corpus.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main(["--check-near-duplicates"]) == 0
    out = capsys.readouterr().out
    assert "catalogue invariant (governed, design E13): 14 servable or lesson-bound video(s), 0 problem(s)" in out
    assert "catalogue invariant (development, design E13): 14 servable or lesson-bound video(s), 0 problem(s)" in out
    registry = CorpusRegistry(Settings(_env_file=None, enforce_corpus_governance=False))
    assert V06 not in module.catalogue_names(registry)
    assert all(isinstance(candidate, Candidate) for candidate in catalogue_candidates(module.catalogue_names(registry), registry, registry.settings))
