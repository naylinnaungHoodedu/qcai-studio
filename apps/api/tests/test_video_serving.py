"""V-1: the approved videos are served from the read-only media mount, with an AI-generated label (owner decisions
P2-12-D-14 and P2-12-D-15; Phase 11 design E14a; slice 11-D built ahead).

Under ASSET_SOURCE=mount every approved video is read from SOURCE_MEDIA_ROOT/media/sha256/<sha256> (content-addressed),
never from SOURCE_ASSETS_ROOT. Start-up needs an absolute SOURCE_MEDIA_ROOT that is a directory, a governed build, a
schema 2.0 manifest and no approved document, and refuses an object whose size differs from the manifest whatever
MANIFEST_DRIFT_CHECK says; a missing object is logged, not served, and lowers /ready's source_assets only. Each served
video carries its AI-generation label (manifest media.generation, from corpus/public/media_provenance.json); authored
chapter outlines are served only under TRANSCRIPT_POLICY=legacy. The committed manifest and licence register approve
exactly the 14 owner-approved videos V01-V05 and V07-V15 by sha256, never V06. Videos are learning resources, never
ground truth.

The objects in these tests are a few synthetic bytes under tmp_path: no MP4 enters the repository or the image.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
import pytest
from starlette.requests import Request

from app.core.config import ALL_VIDEO_NAMES, MEDIA_STORE_VIDEO_NAMES, SOURCE_DOCUMENT_NAMES, SOURCE_VIDEO_NAMES, Settings
from app.core.corpus_governance import CorpusGovernanceError, CorpusRegistry, load_license_register, review_problems
from app.core.manifest_v2 import ManifestError, build_manifest, compute_corpus_version, load_media_provenance, repository_view
from app.core.media_store import MediaStore, object_path
from app.core.source_assets import legacy_source_asset_id, source_asset_id
from app.services.content_assembler import (
    COURSE_PRIMARY_SOURCES,
    DISCLOSURE_NOT_STATED,
    MODULE_BLUEPRINTS,
    CourseStore,
    media_disclosure,
    media_primary_sources,
)
from app.services.spans import authored_sha256

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
REPO_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
PROVENANCE = REPO_ROOT / "corpus" / "public" / "media_provenance.json"
SECRET = "video-serving-test-secret-0123456789abcdef"
MARKER = "V1-JSON "
V05 = "Quantum Computing and Artificial Intelligence 2025.mp4"
V06 = "Quantum Computing and Artificial Intelligence 2026.mp4"
V02 = "Industry Use Cases.mp4"
V13, V14, V15 = MEDIA_STORE_VIDEO_NAMES
V06_SHA = "569fa7f26924e094fc1b911359399f5e23131dae0502cd0d225f2fb058c529cd"
# The 14 owner-approved videos (P2-12-D-14), by sha256 (BEP-2-12 verifier_release inventory/media_inventory.json).
APPROVED_SHA256 = {
    "7202ffc000e552f9f2ef616f9c4c17dc59f8ed9704d7aa7c6facff9a2a262acd",  # V01
    "2c969076258b7e8890d663b9367ed2fac99a9f186a693b4f1d6f820e09411c71",  # V02
    "a4bcc7bbcc7d479eaf484c8e8e403750b3bfe7846708805ece4e9acbb85a5355",  # V03
    "c7f7b6fad085f584b7339f444c22ca398a380f5c313cad8e8bd677c33da50c59",  # V04
    "31310664d882084d20fa5c92c8aea5ffc801d3b4f2fc7511c66b2e524c3e9310",  # V05
    "644e7a9507b0c83180d64a0ec916a746ae8a92edea8bb26125d24ad301595dd4",  # V07
    "8c6c5e060d243be71010f09801530d4588aa2c9913df58cb929b4fc0640ab9d3",  # V08
    "26e93bd8eda0091ff657acc1683fa0326ba5687a5ebcea88be84eacf91a91fe6",  # V09
    "0b1692931bff0df4c2e87f587e9c775540ff32cd27ebaf72787f3611f8624738",  # V10
    "8f571fbc2d43adf6ba9e792596411b8396076b09766de2d746a17ac70a6f00da",  # V11
    "2e1beba533733267c0e7b9dd3eafdaf41f115bd13b29956df9ffd985db189be7",  # V12
    "7fc4f38f4b9afd2bde1e592783b06a062f078f2a2fa4b9828d2ab650bcae5ce1",  # V13
    "ca2967923dc9b756346aa4f45e611bbbab50c590b4436f2aef841b4cd9728ba3",  # V14
    "554554712fc8f076623bcdc3d3c702f408acf3b20a11c63d27ec413ceab67fd0",  # V15
}
PERMITTED_USE = "public course delivery as AI-generated learning resource"
COMPANIONS = {V13: "clinical-and-kernel-qcai-systems", V14: "nisq-reality-overview", V15: "industry-use-cases"}


# --- fixtures: a schema 2.0 manifest whose approved videos are a few synthetic bytes in a media store under tmp_path ---


def _payload(name: str) -> bytes:
    return f"synthetic media object for {name}\n".encode("utf-8")


def _manifest(tmp_path: Path, approved: dict[str, bytes], *, also_approve: tuple[str, ...] = (), drop_generation: str | None = None) -> Path:
    """The committed manifest with every approval withdrawn, then the given videos approved with synthetic content (sha256,
    size and version of the bytes) and corpus_version recomputed. also_approve approves more files as they are."""
    manifest = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    for entry in manifest["items"]:
        entry["public_service"] = False
        name = (entry["asset_filenames"] or [None])[0]
        if name in approved:
            data = approved[name]
            sha = hashlib.sha256(data).hexdigest()
            entry.update(sha256=sha, size_bytes=len(data), version=f"sha256:{sha[:16]}", public_service=True)
        if name in also_approve:
            entry["public_service"] = True
        if name is not None and name == drop_generation:
            entry["media"] = {key: value for key, value in (entry.get("media") or {}).items() if key != "generation"}
    manifest["corpus_version"] = compute_corpus_version(manifest["items"], manifest["span_scheme"])
    path = tmp_path / "corpus" / "public" / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def _media_root(tmp_path: Path, objects: dict[str, bytes]) -> Path:
    root = tmp_path / "media-mount"
    for data in objects.values():
        path = object_path(root, hashlib.sha256(data).hexdigest())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _mount_settings(manifest: Path, root: Path, **extra) -> Settings:
    return Settings(_env_file=None, environment="production", enforce_corpus_governance=True, corpus_manifest_path=str(manifest),
                    allowed_origins=["https://qantumlearn.academy"], asset_source="mount", source_media_root=str(root), **extra)


# --- settings: ASSET_SOURCE=mount is accepted with an absolute SOURCE_MEDIA_ROOT in a governed build ---


def test_mount_needs_an_absolute_source_media_root(tmp_path):
    for root in (None, "", "relative/media"):
        with pytest.raises(ValidationError, match="ASSET_SOURCE=mount needs SOURCE_MEDIA_ROOT, an absolute path"):
            Settings(_env_file=None, environment="production", enforce_corpus_governance=True, asset_source="mount", source_media_root=root)


def test_mount_needs_a_governed_build(tmp_path):
    with pytest.raises(ValidationError, match=r"ASSET_SOURCE=mount needs a governed build \(ENFORCE_CORPUS_GOVERNANCE true\)"):
        Settings(_env_file=None, environment="development", asset_source="mount", source_media_root=str(tmp_path))
    with pytest.raises(ValidationError, match="needs a governed build"):
        Settings(_env_file=None, environment="production", enforce_corpus_governance=False, asset_source="mount", source_media_root=str(tmp_path))


def test_mount_with_root_and_governance_is_accepted(tmp_path):
    settings = Settings(_env_file=None, environment="production", enforce_corpus_governance=True, asset_source="mount",
                        source_media_root=str(tmp_path))
    assert (settings.asset_source, settings.media_root) == ("mount", tmp_path.resolve())
    # Checkout (the default) never has a media root, even with SOURCE_MEDIA_ROOT set.
    assert Settings(_env_file=None, source_media_root=str(tmp_path)).media_root is None


# --- start-up and /ready in a fresh governed production process ---

PROBE = """
import json, os, sys
from fastapi.testclient import TestClient
from app.main import app
requests = json.loads(os.environ["V1_REQUESTS"])
out = {"responses": []}
with TestClient(app, base_url="https://qantumlearn.academy") as client:
    ready = client.get("/ready")
    out["ready"] = {"status_code": ready.status_code, "body": ready.json()}
    for method, path, headers in requests:
        response = client.request(method, path, headers=headers, cookies={"qcai_guest_token": os.environ["V1_GUEST"]})
        body = response.content
        out["responses"].append({"status_code": response.status_code, "headers": {k.lower(): v for k, v in response.headers.items()},
                                 "body_hex": body.hex() if len(body) < 4096 else None,
                                 "json": response.json() if response.headers.get("content-type", "").startswith("application/json") else None})
print("V1-JSON " + json.dumps(out), flush=True)
"""


def _run(database_url: str, tmp_path: Path, manifest: Path, media_root: Path | str, *, requests=(), assets_root: Path | None = None,
         expect_start: bool = True, **env: str) -> tuple[dict | None, str]:
    from app.core.guest_tokens import GUEST_TOKEN_COOKIE, issue_guest_token

    assert GUEST_TOKEN_COOKIE == "qcai_guest_token"
    base = {key: value for key, value in os.environ.items()
            if key not in {"TEST_DATABASE_URL", "ENFORCE_CORPUS_GOVERNANCE", "ENABLE_DEMO_AUTH", "ENVIRONMENT", "K_REVISION", "CONFIG_PACKAGE_PATH",
                           "SOURCE_ASSETS_ROOT", "CORPUS_MANIFEST_PATH", "ASSET_SOURCE", "SOURCE_MEDIA_ROOT", "MANIFEST_DRIFT_CHECK",
                           "TRANSCRIPT_POLICY"}}
    assets = assets_root or (tmp_path / "empty-assets")
    assets.mkdir(parents=True, exist_ok=True)
    base.update({
        "ENVIRONMENT": "production",
        "ENFORCE_CORPUS_GOVERNANCE": "true",
        "DATABASE_URL": database_url,
        "CORPUS_MANIFEST_PATH": str(manifest),
        "SOURCE_ASSETS_ROOT": str(assets),
        "ASSET_SOURCE": "mount",
        "SOURCE_MEDIA_ROOT": str(media_root),
        "GUEST_TOKEN_SECRET": SECRET,
        "ALLOWED_ORIGINS": "https://qantumlearn.academy",
        "PYTHONUNBUFFERED": "1",
        "V1_REQUESTS": json.dumps(list(requests)),
        "V1_GUEST": issue_guest_token(SECRET, f"guest-{uuid4()}", int(time.time())),
        **env,
    })
    completed = subprocess.run([sys.executable, "-c", PROBE], cwd=API_ROOT, env=base, capture_output=True, text=True, timeout=300)
    output = completed.stdout + completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line.startswith(MARKER)]
    if not expect_start:
        assert completed.returncode != 0 and not lines, output[-2000:]
        return None, output
    assert completed.returncode == 0 and len(lines) == 1, output[-3000:]
    return json.loads(lines[0][len(MARKER):]), output


def _events(output: str, event: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{") and f'"event": "{event}"' in line]


THREE = {V02: _payload(V02), V05: _payload(V05), V14: _payload(V14)}


def test_mount_refuses_start_when_the_root_is_not_a_directory(fresh_database_url, tmp_path):
    manifest = _manifest(tmp_path, THREE)
    _, output = _run(fresh_database_url, tmp_path, manifest, tmp_path / "no-such-mount", expect_start=False)
    assert "is not a directory" in output
    not_a_dir = tmp_path / "a-file"
    not_a_dir.write_text("x", encoding="utf-8")
    _, output = _run(fresh_database_url, tmp_path, manifest, not_a_dir, expect_start=False)
    assert "is not a directory" in output


def test_mount_serves_present_approved_videos_with_range(fresh_database_url, tmp_path):
    manifest = _manifest(tmp_path, THREE)
    root = _media_root(tmp_path, THREE)
    v14 = source_asset_id(V14, "video")
    v02 = source_asset_id(V02, "video")
    result, output = _run(fresh_database_url, tmp_path, manifest, root, requests=[
        ["GET", f"/source-assets/by-id/{v14}", {"Range": "bytes=0-3"}],
        ["HEAD", f"/source-assets/by-id/{v02}", {}],
        ["GET", f"/source-assets/{V05}", {}],
    ])
    body = result["ready"]["body"]
    assert result["ready"]["status_code"] == 200
    assert (body["source_assets"], body["source_assets_approved"], body["asset_source"]) == (3, 3, "mount")
    assert body["media_store"] == {"approved": 3, "present": 3, "missing": 0}
    ranged, head, full = result["responses"]
    assert ranged["status_code"] == 206 and ranged["headers"]["content-type"] == "video/mp4"
    assert bytes.fromhex(ranged["body_hex"]) == THREE[V14][:4]
    assert ranged["headers"]["content-range"] == f"bytes 0-3/{len(THREE[V14])}"
    assert head["status_code"] == 200 and head["headers"]["content-length"] == str(len(THREE[V02]))
    assert full["status_code"] == 200 and bytes.fromhex(full["body_hex"]) == THREE[V05]
    checked = _events(output, "media.store_checked")
    assert len(checked) == 1 and (checked[0]["approved"], checked[0]["present"], checked[0]["missing"]) == (3, 3, 0)
    startup = _events(output, "startup")
    assert len(startup) == 1 and startup[0]["asset_source"] == "mount"


def test_a_missing_object_lowers_source_assets_only_and_is_logged(fresh_database_url, tmp_path):
    manifest = _manifest(tmp_path, THREE)
    root = _media_root(tmp_path, {V02: THREE[V02], V05: THREE[V05]})
    result, output = _run(fresh_database_url, tmp_path, manifest, root, requests=[["GET", f"/source-assets/by-id/{source_asset_id(V14, 'video')}", {}]])
    body = result["ready"]["body"]
    assert (body["source_assets"], body["source_assets_approved"]) == (2, 3)
    assert body["media_store"] == {"approved": 3, "present": 2, "missing": 1}
    assert [event["item_id"] for event in _events(output, "media.object_missing")] == [source_asset_id(V14, "video")]
    assert result["responses"][0]["status_code"] == 404
    assert result["responses"][0]["json"]["detail"] == "Source asset not found."


@pytest.mark.parametrize("drift_check", ["fast", "off"])
def test_an_object_of_the_wrong_size_refuses_start(fresh_database_url, tmp_path, drift_check):
    manifest = _manifest(tmp_path, THREE)
    root = _media_root(tmp_path, THREE)
    object_path(root, hashlib.sha256(THREE[V05]).hexdigest()).write_bytes(THREE[V05] + b"tampered")
    _, output = _run(fresh_database_url, tmp_path, manifest, root, expect_start=False, MANIFEST_DRIFT_CHECK=drift_check)
    assert f"media object size differs: {source_asset_id(V05, 'video')}" in output


def test_mount_never_serves_from_source_assets_root(fresh_database_url, tmp_path):
    manifest = _manifest(tmp_path, {V02: _payload(V02)})
    root = _media_root(tmp_path, {})
    assets = tmp_path / "checkout-assets"
    assets.mkdir()
    (assets / V02).write_bytes(_payload(V02))  # the right bytes, in the checkout only
    result, _ = _run(fresh_database_url, tmp_path, manifest, root, assets_root=assets,
                     requests=[["GET", f"/source-assets/by-id/{source_asset_id(V02, 'video')}", {}], ["GET", f"/source-assets/{V02}", {}]])
    assert (result["ready"]["body"]["source_assets"], result["ready"]["body"]["source_assets_approved"]) == (0, 1)
    assert [response["status_code"] for response in result["responses"]] == [404, 404]
    assert {response["json"]["detail"] for response in result["responses"]} == {"Source asset not found."}


def test_mount_refuses_a_schema_1_manifest_and_an_approved_document(fresh_database_url, tmp_path):
    root = _media_root(tmp_path, {})
    schema_1 = tmp_path / "v1" / "manifest.json"
    schema_1.parent.mkdir(parents=True)
    schema_1.write_text(json.dumps({"schema_version": "1.0", "items": [
        {"id": "v02", "version": "v1", "source": "s", "license": "l", "permitted_use": "p", "public_service": True, "asset_filenames": [V02]}]}),
        encoding="utf-8")
    _, output = _run(fresh_database_url, tmp_path, schema_1, root, expect_start=False)
    assert "ASSET_SOURCE=mount needs a schema 2.0 corpus manifest" in output
    document = SOURCE_DOCUMENT_NAMES[3]
    manifest = _manifest(tmp_path / "doc", THREE, also_approve=(document,))
    _, output = _run(fresh_database_url, tmp_path, manifest, root, expect_start=False, ALLOW_P1_FLOOR_WITH_DOCUMENTS="1")
    assert "ASSET_SOURCE=mount serves approved videos only; an approved document cannot be served from the media store" in output


def test_unapproved_and_unbound_objects_are_never_served_under_mount(fresh_database_url, tmp_path):
    objects = {**THREE, V06: _payload(V06), V15: _payload(V15)}
    # V06 is approved here as well: it stays unbound (Q-10), so it is never served; V15 is present but not approved.
    manifest = _manifest(tmp_path, {**THREE, V06: objects[V06]})
    root = _media_root(tmp_path, objects)
    result, _ = _run(fresh_database_url, tmp_path, manifest, root, requests=[
        ["GET", f"/source-assets/by-id/{source_asset_id(V06, 'video')}", {}],
        ["GET", f"/source-assets/by-id/{source_asset_id(V15, 'video')}", {}],
        ["GET", f"/source-assets/{V15}", {}],
        ["GET", "/source-assets/by-id/no-such-asset", {}],
    ])
    statuses = [(response["status_code"], response["json"]["detail"]) for response in result["responses"]]
    assert statuses == [(404, "Source asset is not approved for public service.")] * 3 + [(404, "Source asset not found.")]
    assert (result["ready"]["body"]["source_assets"], result["ready"]["body"]["source_assets_approved"]) == (3, 3)


# --- in process ---


def test_content_addressed_object_is_served_as_video_mp4(tmp_path):
    from app.api.routes.assets import _serve_source_asset

    data = _payload(V14)
    path = tmp_path / hashlib.sha256(data).hexdigest()  # no extension, as in the media store
    path.write_bytes(data)
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"range", b"bytes=0-3")]})
    response = _serve_source_asset((path, V14, len(data)), request)
    assert (response.status_code, response.media_type) == (206, "video/mp4")
    # A media object whose size changed after start-up is not the approved bytes: 503, never served.
    with pytest.raises(HTTPException) as refused:
        _serve_source_asset((path, V14, len(data) + 1), request)
    assert refused.value.status_code == 503


def _collect(response) -> bytes:
    import asyncio

    async def drain() -> bytes:
        return b"".join([chunk async for chunk in response.body_iterator])

    return asyncio.run(drain())


def _object(tmp_path: Path) -> tuple[Path, bytes]:
    data = _payload(V14)
    path = tmp_path / hashlib.sha256(data).hexdigest()  # a media-store object, as served under mount
    path.write_bytes(data)
    return path, data


def _ranged(method: str, header: str) -> Request:
    return Request({"type": "http", "method": method, "path": "/", "headers": [(b"range", header.encode())]})


@pytest.mark.parametrize("header", ["items=0-1", "bytes=0-1,2-3", "bytes=0-1, 4-5"])
def test_an_unknown_unit_or_several_ranges_are_ignored_and_the_full_video_is_served(tmp_path, header):
    """RFC 9110 14.2 (V1-R1-02): an unknown range unit MUST be ignored, and a multi-range request this server does not serve
    as multipart is ignored too; never a 416 (which says no range is satisfiable)."""
    from app.api.routes.assets import _serve_source_asset

    path, data = _object(tmp_path)
    response = _serve_source_asset((path, V14, len(data)), _ranged("GET", header))
    assert (response.status_code, response.media_type) == (200, "video/mp4")
    assert "content-range" not in response.headers
    assert _collect(response) == data
    head = _serve_source_asset((path, V14, len(data)), _ranged("HEAD", header))
    assert (head.status_code, head.headers["content-length"]) == (200, str(len(data)))


@pytest.mark.parametrize("header", ["bytes=99999-", "bytes=-0", "bytes=5-2", "bytes=x-y", "bytes=-"])
def test_an_unsatisfiable_range_is_416_with_the_representation_length(tmp_path, header):
    """RFC 9110 15.5.17 (V1-R1-02): a 416 carries Content-Range: bytes */<size>."""
    from app.api.routes.assets import _serve_source_asset

    path, data = _object(tmp_path)
    with pytest.raises(HTTPException) as refused:
        _serve_source_asset((path, V14, len(data)), _ranged("GET", header))
    assert refused.value.status_code == 416
    assert refused.value.headers == {"Content-Range": f"bytes */{len(data)}"}


def test_a_satisfiable_single_range_is_still_206(tmp_path):
    from app.api.routes.assets import _serve_source_asset

    path, data = _object(tmp_path)
    for header, expected in (("bytes=2-5", data[2:6]), ("Bytes=-3", data[-3:]), ("bytes=4-", data[4:])):
        response = _serve_source_asset((path, V14, len(data)), _ranged("GET", header))
        assert response.status_code == 206 and _collect(response) == expected, header
        assert response.headers["content-range"].endswith(f"/{len(data)}")


def test_mount_reaches_every_approved_video_by_its_legacy_id(tmp_path, monkeypatch):
    """V1-R1-01: a legacy id is built from the stem, so eight approved videos share it with their unapproved companion
    document; under mount it still reaches the approved video, and V06 (never approved) stays 404."""
    import app.api.routes.assets as assets

    approved = [name for name in ALL_VIDEO_NAMES if name != V06]
    objects = {name: _payload(name) for name in approved}
    settings = _mount_settings(_manifest(tmp_path, objects), _media_root(tmp_path, {**objects, V06: _payload(V06)}))
    monkeypatch.setattr(assets, "get_settings", lambda: settings)
    shared = [name for name in approved
              if any(legacy_source_asset_id(name) == legacy_source_asset_id(document) for document in SOURCE_DOCUMENT_NAMES)]
    assert len(shared) == 8
    for name in approved:
        for asset_id in {legacy_source_asset_id(name), source_asset_id(name, "video")}:
            path, logical, size = assets._resolve_asset_path_by_id(asset_id)
            assert (logical, size, path.read_bytes()) == (name, len(objects[name]), objects[name]), asset_id
    for asset_id in (legacy_source_asset_id(V06), source_asset_id(V06, "video")):
        with pytest.raises(HTTPException) as refused:
            assets._resolve_asset_path_by_id(asset_id)
        assert (refused.value.status_code, refused.value.detail) == (404, "Source asset is not approved for public service.")
    # A document's filename stays the "not approved" 404 under mount, as under checkout.
    with pytest.raises(HTTPException) as refused:
        assets._resolve_asset_path(SOURCE_DOCUMENT_NAMES[3])
    assert (refused.value.status_code, refused.value.detail) == (404, "Source asset is not approved for public service.")


def _mount_store(tmp_path: Path, names: list[str], **extra) -> CourseStore:
    objects = {name: _payload(name) for name in names}
    return CourseStore(_mount_settings(_manifest(tmp_path, objects), _media_root(tmp_path, objects), **extra))


def test_governed_strict_lesson_video_has_label_and_no_curated_chapters(tmp_path):
    store = _mount_store(tmp_path, [V05, V14])
    lesson = store.lessons["nisq-reality-overview"]
    video = lesson.video_asset
    assert video is not None and video.filename == V05
    assert video.ai_generated is True
    assert video.disclosure == DISCLOSURE_NOT_STATED.format(visuals_tool="LTX 2.5, as reported by the course owner")
    assert (video.primary_sources, video.primary_sources_basis) == (list(COURSE_PRIMARY_SOURCES), "course")
    assert video.disclosure.startswith("AI-generated video.") and video.generation_tool == "LTX 2.5 (owner-reported)"
    assert video.sha256 == hashlib.sha256(_payload(V05)).hexdigest()
    assert lesson.chapters == []  # TRANSCRIPT_POLICY=strict (the default): no validated transcript, no chapter
    documentary = lesson.companion_videos[0]
    assert documentary.disclosure == ("AI-generated video. Narration and some visuals were produced with AI tools and reviewed by "
                                      "people. It summarises Ali, Chicano, and Moraglio (Eds.), QC+AI 2025 Proceedings; it is not "
                                      "the source itself. Check facts against the source.")
    assert (documentary.primary_sources, documentary.primary_sources_basis) == (
        ["Ali, Chicano, and Moraglio (Eds.), QC+AI 2025 Proceedings"], "named")
    # A document's body keeps exactly its keys: none of the new fields appears.
    from app.schemas import SourceAsset

    document = SourceAsset(id="d", title="t", kind="document", filename="d.docx", size_bytes=1, download_url="/x", description="y")
    assert set(document.model_dump()) == {"id", "title", "kind", "filename", "size_bytes", "download_url", "description"}
    assert set(json.loads(document.model_dump_json())) == set(document.model_dump())
    # A lesson without a companion keeps its keys too.
    assert "companion_videos" not in store.lessons["industry-use-cases"].model_dump()


def test_legacy_policy_keeps_curated_chapters(tmp_path):
    store = _mount_store(tmp_path, [V05], transcript_policy="legacy")
    chapters = store.lessons["nisq-reality-overview"].chapters
    assert chapters and {chapter.transcript_status for chapter in chapters} == {"curated_chapter_summary"}


def test_documentaries_bind_as_companions(tmp_path):
    store = _mount_store(tmp_path, [V13, V14, V15])
    for name, slug in COMPANIONS.items():
        lesson = store.lessons[slug]
        assert [asset.filename for asset in lesson.companion_videos] == [name], slug
        assert name in {asset.filename for asset in lesson.source_assets}, slug
    assert all(lesson.companion_videos == [] for slug, lesson in store.lessons.items() if slug not in COMPANIONS.values())
    # The bindings are no authored text: the authored item's sha256 is the committed one.
    authored = next(entry for entry in json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))["items"] if entry["kind"] == "authored")
    assert authored_sha256(MODULE_BLUEPRINTS) == authored["sha256"]
    # The documentary is the only player on the lesson whose lecture (V06) is excluded.
    assert store.lessons["clinical-and-kernel-qcai-systems"].video_asset is None


def test_ready_counts_media_store_names_as_approved(monkeypatch):
    import app.main as main

    monkeypatch.setattr(main, "settings", Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                                                   allowed_origins=["https://qantumlearn.academy"]))
    assert main._approved_source_assets() == 14


def _generation(narration: str, summarises: str | None, visuals_tool: str = "LTX 2.5", visuals_scope: str | None = None) -> dict:
    generation = {"ai_generated": True, "tool": "t", "visuals_tool": visuals_tool, "narration": narration,
                  "summarises": summarises, "disclosure_basis": "b"}
    if visuals_scope is not None:
        generation["visuals_scope"] = visuals_scope
    return generation


def test_media_disclosure_wording():
    synthesized = media_disclosure(_generation("synthesized", "Raj et al. (Eds.), X"))
    assert synthesized == ("AI-generated video. Narration and some visuals were produced with AI tools and reviewed by people. It "
                           "summarises Raj et al. (Eds.), X; it is not the source itself. Check facts against the source.")
    not_stated = media_disclosure(_generation("not_stated", None, "LTX 2.5, as reported by the course owner"))
    assert not_stated == ("AI-generated video. Its visuals were produced with AI tools (LTX 2.5, as reported by the course owner) and "
                          "reviewed by people. The narration method is not stated. It summarises course material; it is not a source "
                          "itself, and which primary source it draws on is not stated. Check facts against the course's primary sources.")
    inferred = media_disclosure(_generation("synthesized_inferred", "Raj et al. (Eds.), X", "LTX 2.5 Fast"))
    assert inferred == ("AI-generated video. Its visuals were produced with AI tools (LTX 2.5 Fast) and reviewed by people. It "
                        "summarises Raj et al. (Eds.), X; it is not the source itself. Check facts against the source.")
    assert media_disclosure(None) is None and media_disclosure({"ai_generated": False}) is None
    assert "@" not in synthesized + not_stated + inferred


def test_media_disclosure_states_the_declared_visuals_scope():
    """V1-R2-01 (G5): a record that declares AI-generated inserts or plates only (visuals_scope "some") gets "Some
    visuals"; only "all" says that the video's visuals were produced with AI tools."""
    some = media_disclosure(_generation("synthesized_inferred", "Raj et al. (Eds.), X", "LTX 2.5 Fast", "some"))
    assert some == ("AI-generated video. Some visuals were produced with AI tools (LTX 2.5 Fast) and reviewed by people. It "
                    "summarises Raj et al. (Eds.), X; it is not the source itself. Check facts against the source.")
    every = media_disclosure(_generation("not_stated", None, "LTX 2.5", "all"))
    assert every.startswith("AI-generated video. Its visuals were produced with AI tools (LTX 2.5) and reviewed by people.")
    assert media_disclosure(_generation("synthesized", "S", visuals_scope="some")).startswith(
        "AI-generated video. Narration and some visuals were produced with AI tools")
    assert media_disclosure(_generation("synthesized", "S", visuals_scope="all")).startswith(
        "AI-generated video. Narration and visuals were produced with AI tools")
    assert media_disclosure(_generation("not_stated", None, "", "some")).startswith(
        "AI-generated video. Some visuals were produced with AI tools and reviewed by people.")


def test_the_documentaries_declare_some_visuals_and_v01_to_v12_all():
    """V1-R2-01: V13, V14 (LTX inserts) and V15 (one LTX plate per scene beside authored graphics) record visuals_scope
    "some"; V01-V12 (visuals by LTX 2.5 as the owner reported) record "all"."""
    entries = load_media_provenance(REPO_ROOT).values()
    assert {entry["generation"]["visuals_scope"] for entry in entries if entry["storage"] == "media-store"} == {"some"}
    assert {entry["generation"]["visuals_scope"] for entry in entries if entry["storage"] == "git-lfs"} == {"all"}
    registry = CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True))
    for item in registry.approved_items:
        label = media_disclosure(item.media_generation)
        if item.storage == "media-store":
            assert "Its visuals" not in label and "some visuals" in label.lower(), item.item_id
        else:
            assert "Its visuals were produced" in label, item.item_id


def test_media_provenance_refuses_a_missing_or_unknown_visuals_scope(tmp_path):
    committed = json.loads(PROVENANCE.read_text(encoding="utf-8"))
    target = tmp_path / "corpus" / "public" / "media_provenance.json"
    target.parent.mkdir(parents=True)
    for change in ("missing", "most"):
        payload = json.loads(json.dumps(committed))
        generation = payload["videos"][0]["generation"]
        if change == "missing":
            del generation["visuals_scope"]
        else:
            generation["visuals_scope"] = change
        target.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ManifestError, match="visuals_scope"):
            load_media_provenance(tmp_path)


def test_only_a_declared_synthesized_narration_gets_the_narration_clause():
    """G5 (V1-R1-03): the narration clause is used only once the method is stated; an inferred narration is not asserted."""
    for narration in ("synthesized_inferred", "not_stated"):
        for summarises in ("Raj et al. (Eds.), X", None):
            label = media_disclosure(_generation(narration, summarises))
            assert "Narration and some visuals" not in label, (narration, summarises)
    assert "Narration and some visuals" in media_disclosure(_generation("synthesized", "Raj et al. (Eds.), X"))
    v15 = next(entry for entry in load_media_provenance(REPO_ROOT).values() if entry["filename"] == V15)
    assert v15["generation"]["narration"] == "synthesized_inferred"
    assert "inferred" in v15["generation"]["disclosure_basis"]
    label = media_disclosure(v15["generation"])
    # V1-R2-01: V15's record declares one LTX plate per scene beside authored graphics, so "Some visuals", not "Its".
    assert label.startswith("AI-generated video. Some visuals were produced with AI tools (LTX 2.5 Fast)")
    assert "Narration" not in label and "narration" not in label


def test_every_committed_label_names_the_visuals_method_and_a_primary_source():
    """G5.1/G5.2 (V1R1-02, V1-R1-01): each approved video's label names its visuals tool or a declared narration, and its
    panel entry carries named primary-source references; V01-V12 name the owner-reported LTX 2.5 method."""
    registry = CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True))
    assert len(registry.approved_items) == 14
    for item in registry.approved_items:
        generation = item.media_generation
        label = media_disclosure(generation)
        assert label.startswith("AI-generated video."), item.item_id
        assert "not the source itself" in label or "not a source itself" in label, item.item_id
        sources, basis = media_primary_sources(generation)
        assert sources and all(source.strip() for source in sources), item.item_id
        if item.storage == "git-lfs":
            assert "LTX 2.5, as reported by the course owner" in label and "narration method is not stated" in label, item.item_id
            assert basis == "course" and sources == list(COURSE_PRIMARY_SOURCES)
        else:
            assert basis == "named" and sources == [generation["summarises"]] and generation["summarises"] in label


def test_every_served_video_in_a_lesson_carries_primary_sources(tmp_path):
    """G5.2 (V1-R1-01): under mount, every video a lesson shows (player, companion, source panel) carries a named
    primary-source reference, though no document is served."""
    approved = [name for name in ALL_VIDEO_NAMES if name != V06]
    store = _mount_store(tmp_path, approved)
    seen = set()
    for slug, lesson in store.lessons.items():
        videos = [lesson.video_asset, *lesson.companion_videos, *(asset for asset in lesson.source_assets if asset.kind == "video")]
        for asset in filter(None, videos):
            seen.add(asset.filename)
            assert asset.primary_sources and asset.primary_sources_basis in {"named", "course"}, (slug, asset.filename)
            body = json.loads(asset.model_dump_json())
            assert body["primary_sources"] == asset.primary_sources
    assert seen and V06 not in seen
    assert all(asset.primary_sources for asset in store.overview.source_assets)


# --- data and records ---


def test_committed_manifest_approves_exactly_the_14_owner_approved_videos():
    registry = CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True))
    assert registry.schema_version == "2.0" and len(registry.items) == 28
    approved = registry.approved_items
    assert {item.sha256 for item in approved} == APPROVED_SHA256 and all(item.kind == "video" for item in approved)
    v06 = next(item for item in registry.items if item.sha256 == V06_SHA)
    assert (v06.public_service, v06.bound) == (False, False)
    assert not any(item.kind == "document" and item.public_service for item in registry.items)
    stored = [item for item in registry.items if item.storage == "media-store"]
    assert sorted(item.asset_filenames[0] for item in stored) == sorted(MEDIA_STORE_VIDEO_NAMES)
    assert all(item.asset_paths == () for item in stored)


def test_media_provenance_covers_every_approved_video_and_never_v06():
    entries = load_media_provenance(REPO_ROOT)
    assert set(entries) == APPROVED_SHA256 and V06_SHA not in entries
    assert all(entry["generation"]["ai_generated"] is True for entry in entries.values())
    assert sorted(entry["filename"] for entry in entries.values() if entry["storage"] == "media-store") == sorted(MEDIA_STORE_VIDEO_NAMES)
    assert all(entry["generation"]["tool"] == "LTX 2.5 (owner-reported)" for entry in entries.values() if entry["storage"] == "git-lfs")
    assert all(entry["generation"]["visuals_tool"] == "LTX 2.5, as reported by the course owner"
               for entry in entries.values() if entry["storage"] == "git-lfs")
    raw = PROVENANCE.read_text(encoding="utf-8")
    assert "@" not in raw


def test_generate_manifest_builds_media_store_items_without_files():
    from app.core.config_package import get_config_package

    committed = json.loads(REPO_MANIFEST.read_text(encoding="utf-8"))
    built = build_manifest(REPO_ROOT, committed, get_config_package(Settings(_env_file=None)), video_hash="size")
    assert built == committed
    stored = [entry for entry in built["items"] if entry["storage"] == "media-store"]
    assert len(stored) == 3 and all(entry["asset_paths"] == [] and entry["media"]["generation"]["ai_generated"] for entry in stored)
    assert all(entry["media"]["duration_s"] == 900.0 for entry in stored)
    # The fixture and calibration runs over a checkout leave the media-store items out (they are never in one).
    assert len(repository_view(committed)["items"]) == 25


def _validate_corpus(*args: str, register: Path | None = None) -> subprocess.CompletedProcess:
    command = [sys.executable, str(REPO_ROOT / "scripts" / "validate_corpus.py"), *args]
    if register is not None:
        command += ["--register", str(register)]
    env = {key: value for key, value in os.environ.items() if key not in {"CORPUS_MANIFEST_PATH"}}
    return subprocess.run(command, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=600)


def test_check_hashes_accepts_media_store_items():
    completed = _validate_corpus("--check-hashes", "--video-hash", "size")
    assert completed.returncode == 0, completed.stderr
    for name in MEDIA_STORE_VIDEO_NAMES:
        assert f"{source_asset_id(name, 'video')}: ok (media-provenance)" in completed.stdout


def test_license_register_records_owner_approval_without_names():
    register = REPO_ROOT / "corpus" / "license-register.csv"
    rows = load_license_register(register)
    assert len(rows) == 14
    assert {row["reviewed_by"] for row in rows} == {"Project owner"} and {row["reviewed_at"] for row in rows} == {"2026-12-01"}
    assert {row["permitted_use"] for row in rows} == {PERMITTED_USE} and {row["public_service"] for row in rows} == {"true"}
    assert all("P2-12-D-14" in row["license"] and "owner-asserted" in row["source"] for row in rows)
    assert "@" not in register.read_text(encoding="utf-8")
    completed = _validate_corpus("--check-public-assets", "--check-recall-stop")
    assert completed.returncode == 0, completed.stderr
    assert "Approved for public service: 14 asset(s); withheld: 13" in completed.stdout


def test_media_store_videos_are_not_in_the_repository():
    tracked = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True, encoding="utf-8").stdout.splitlines()
    assert not any(path.endswith(name) for path in tracked for name in MEDIA_STORE_VIDEO_NAMES)
    assert set(ALL_VIDEO_NAMES) - set(SOURCE_VIDEO_NAMES) == set(MEDIA_STORE_VIDEO_NAMES) and len(SOURCE_VIDEO_NAMES) == 12
    assert (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()[0] == "*.mp4 filter=lfs diff=lfs merge=lfs -text"
    assert "Expected 12 Git LFS MP4 entries" in (REPO_ROOT / "hydrate-assets.sh").read_text(encoding="utf-8")
    # Slice 11-D (PD-120): releases are code only; the packager keeps no media list and its allow-list holds no video.
    spec = importlib.util.spec_from_file_location("package_release", REPO_ROOT / "tools" / "package_release.py")
    package_release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(package_release)
    assert not hasattr(package_release, "CURATED_VIDEOS")
    videos = [path for path in tracked if path.lower().endswith(".mp4")]
    assert len(videos) == len(SOURCE_VIDEO_NAMES) and not any(package_release.is_allowed(path) for path in videos)


def test_approved_video_without_generation_fails_review(tmp_path):
    manifest = _manifest(tmp_path, {V02: _payload(V02)}, drop_generation=V02)
    registry = CorpusRegistry(Settings(_env_file=None, environment="production", enforce_corpus_governance=True, corpus_manifest_path=str(manifest)))
    item = registry.approved_items[0]
    row = {"item_id": item.item_id, "version": item.version, "license": item.license, "permitted_use": item.permitted_use,
           "public_service": "true", "library_confirmation": "x", "reviewed_by": "Project owner", "reviewed_at": "2026-12-01",
           "asset_filenames": V02}
    assert review_problems(registry, [row], ALL_VIDEO_NAMES) == [f"{item.item_id}: approved video needs media.generation (W-1 label)"]


def test_media_store_open_refuses_and_reports_in_process(tmp_path):
    """The start-up rules of MediaStore.open(), without a process: a missing root, then counts and lookups."""
    manifest = _manifest(tmp_path, THREE)
    with pytest.raises(CorpusGovernanceError, match="is not a directory"):
        MediaStore(_mount_settings(manifest, tmp_path / "missing")).open()
    root = _media_root(tmp_path, {V02: THREE[V02]})
    store = MediaStore(_mount_settings(manifest, root))
    report = store.open()
    assert (report.approved, report.present, sorted(report.missing)) == (3, 1, sorted([source_asset_id(V05, "video"), source_asset_id(V14, "video")]))
    assert store.lookup(V02) is not None and store.lookup(V05) is None and store.lookup(V06) is None
    with open(REPO_ROOT / "corpus" / "license-register.csv", encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 14


def _stage_media_module():
    spec = importlib.util.spec_from_file_location("stage_media", REPO_ROOT / "scripts" / "stage_media.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage_media_stages_approved_videos_only_and_checks_by_full_hash(tmp_path):
    stage_media = _stage_media_module()
    manifest = _manifest(tmp_path, THREE)
    source = tmp_path / "hydrated"
    (source / "update_data").mkdir(parents=True)
    for name, data in THREE.items():
        (source / name).write_bytes(data)
    (source / V06).write_bytes(_payload(V06))  # present, never staged
    out = tmp_path / "staged"
    assert stage_media.stage([source], out, manifest) == []
    staged = {path.name for path in (out / "media" / "sha256").iterdir()}
    assert staged == {hashlib.sha256(data).hexdigest() for data in THREE.values()}
    assert stage_media.check(out, manifest) == []
    # An object that is not approved is reported; a damaged object is a sha256 mismatch.
    stray = object_path(out, hashlib.sha256(_payload(V06)).hexdigest())
    stray.write_bytes(_payload(V06))
    target = object_path(out, hashlib.sha256(THREE[V05]).hexdigest())
    target.write_bytes(bytes(len(THREE[V05])))
    problems = stage_media.check(out, manifest)
    assert any("unexpected object" in problem for problem in problems)
    assert f"{source_asset_id(V05, 'video')}: sha256 differs from the manifest" in problems
    # A source file of the wrong size is refused, and nothing is ever staged inside the repository.
    (source / V14).write_bytes(THREE[V14] + b"x")
    assert stage_media.stage([source], tmp_path / "again", manifest) == [f"{source_asset_id(V14, 'video')}: size {len(THREE[V14]) + 1} differs from the manifest {len(THREE[V14])}"]
    assert "inside the repository" in stage_media.stage([source], REPO_ROOT / "staged-media", manifest)[0]


def _doc_text(relative: str) -> str:
    return " ".join((REPO_ROOT / relative).read_text(encoding="utf-8").split())


def test_runbooks_reset_asset_source_before_a_digest_rollback_to_a_pre_v1_image():
    # V1-R3-01: a pre-V-1 image refuses ASSET_SOURCE=mount at start-up and a digest deploy keeps the service's environment,
    # so the runbooks never offer "by digest" as an alternative to the reset: the reset and its /ready check come first.
    deployment = _doc_text("infra/cloudrun/deployment.md")
    video = _doc_text("docs/operations/video-serving.md")
    for text in (deployment, video):
        assert "or roll back by digest." not in text and "(or roll the API back by digest to a pre-V-1 image)" not in text
        assert "refuses `ASSET_SOURCE=mount` at start-up in every environment" in text
        assert "rollback revision never starts" in text
        assert "`qcai-api-00047-lor`" in text and "needs no environment change" in text
    order = deployment.index("**A digest rollback of qcai-api to a pre-V-1 image resets `ASSET_SOURCE` first**")
    section = deployment[order:]
    reset = section.index("`gcloud run services update qcai-api --update-env-vars ASSET_SOURCE=checkout`")
    ready = section.index("`/ready` shows `asset_source` `checkout` and 0 served videos against 14")
    plan = section.index("only then run the plan of `scripts/rollback_by_digest.py`")
    assert reset < ready < plan
    assert "step 0" in deployment[deployment.index("**Rollback by digest (plan G, 13.6).**"):]
