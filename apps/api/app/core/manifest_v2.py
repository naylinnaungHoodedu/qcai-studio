"""Manifest v2, generated from disk (plan Phase 2 task 2.1; section 11.1; Phase 2 spec 2.1, 3.4, 3.11, 3.12).

One item per source asset the application knows (config SOURCE_DOCUMENT_NAMES and SOURCE_VIDEO_NAMES, in the
root or update_data/) plus one "authored-curriculum" item for the lesson text in MODULE_BLUEPRINTS. Each item
carries the sha256 of its content (for a Git LFS pointer, the pointer's oid, which is the content hash), its
size, a content-derived version, its plane, whether it is bound to lessons, and the licence fields carried over
from the existing manifest. corpus_version (plan 11.1) hashes the sorted (item_id, item_version, sha256) of the
built items plus the span scheme, so a content or membership change, partial approval included, yields a new
version and a membership-neutral licence edit does not. The manifest records the governed value.

V-1 (owner decisions P2-12-D-14, P2-12-D-15): corpus/public/media_provenance.json, keyed by sha256, is the single
source of (a) the AI-generation fields of every approved video, copied into the item's media.generation, and (b) the
size and duration of the media-store videos (MEDIA_STORE_VIDEO_NAMES), which are never on disk in the repository: they
become items with storage "media-store" and no asset_paths. A run with or without LFS content gives the same manifest.
"""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import json
from pathlib import Path
import re
import struct
from typing import Any

from app.core.config import MEDIA_STORE_VIDEO_NAMES, SOURCE_DOCUMENT_NAMES, SOURCE_VIDEO_NAMES
from app.core.config_package import ConfigPackage, canonical_json
from app.core.source_assets import source_asset_id

SCHEMA_VERSION = "2.0"
GENERATOR = "manifest-gen-v1"
MANIFEST_STATUS = "generated_pending_rights_review"
CORPUS_VERSION_SCHEME = "corpus-version-v3"
LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1\n"
LFS_POINTER_MAX_BYTES = 1024
HASH_BLOCK = 1024 * 1024
AUTHORED_SOURCE_MODULE = "apps/api/app/services/content_assembler.py:MODULE_BLUEPRINTS"
Q10_UNBOUND_REASON = "Q-10 unresolved: 2025 asset only (plan Action 25); re-encode of the 2025 lecture [Evidence E-21]"
DEFAULT_LICENCE = {
    "source": "QC+AI Studio repository asset (rights review pending, Decision D-02)",
    "license": "UNDETERMINED",
    "permitted_use": "none until rights review (Decision D-31)",
    "public_service": False,
}
AUTHORED_LICENCE = {
    "source": "QC+AI Studio authored curriculum",
    "license": "UNDETERMINED",
    "permitted_use": "platform curriculum text; indexed by kind, not a D-31 source asset",
    "public_service": False,
}
LICENCE_FIELDS = ("source", "license", "permitted_use", "public_service")
# Phase 7 (plan Phase 7 D task 3; spec 5.4): optional source metadata the Content Owner supplies per item for conflict
# precedence (precedence-v1). Carried over from the existing manifest like the licence fields, never created or inferred;
# all three present or none; never hashed into corpus_version.
SOURCE_METADATA_FIELDS = ("source_year", "peer_reviewed", "source_role")


def source_metadata_problems(manifest: dict[str, Any]) -> list[str]:
    """What in the manifest's source metadata breaks spec 5.4: a year outside 1900..2100, a non-boolean peer_reviewed, a
    role other than primary or secondary, or a partial set."""
    problems = []
    for item in manifest.get("items", []) or []:
        if not isinstance(item, dict):
            continue
        present = [field for field in SOURCE_METADATA_FIELDS if field in item]
        name = item.get("id", "?")
        if present and len(present) != len(SOURCE_METADATA_FIELDS):
            problems.append(f"{name}: source metadata is all of source_year, peer_reviewed and source_role, or none")
            continue
        if not present:
            continue
        year = item["source_year"]
        if not isinstance(year, int) or isinstance(year, bool) or not 1900 <= year <= 2100:
            problems.append(f"{name}: source_year must be an integer in 1900..2100")
        if not isinstance(item["peer_reviewed"], bool):
            problems.append(f"{name}: peer_reviewed must be a boolean")
        if item["source_role"] not in ("primary", "secondary"):
            problems.append(f"{name}: source_role must be primary or secondary")
    return problems


def _existing_source_metadata(existing: dict[str, Any] | None, item_id: str) -> dict[str, Any]:
    raw = _existing_item(existing, item_id)
    if raw is None:
        return {}
    return {field: raw[field] for field in SOURCE_METADATA_FIELDS if field in raw}


class ManifestError(RuntimeError):
    """The manifest cannot be generated or checked from what is on disk."""


MEDIA_PROVENANCE_PATH = Path("corpus") / "public" / "media_provenance.json"
MEDIA_PROVENANCE_SCHEMA = "1.2"
MEDIA_STORAGES = ("git-lfs", "media-store")
# Schema 1.1 (post-release review of V-1): visuals_tool, the visuals tool the label names; narration synthesized_inferred,
# a synthesized narration that is inferred and not declared, which the label does not assert (G5).
# Schema 1.2 (V1-R2-01): visuals_scope, "all" when the record declares the video's visuals AI-generated, "some" when it
# declares AI-generated inserts or plates only beside authored graphics; the label states no more than the record (G5).
GENERATION_FIELDS = ("ai_generated", "tool", "visuals_tool", "visuals_scope", "narration", "summarises", "disclosure_basis")
NARRATION_VALUES = ("synthesized", "synthesized_inferred", "not_stated")
VISUALS_SCOPES = ("all", "some")


def load_media_provenance(root: Path) -> dict[str, dict[str, Any]]:
    """corpus/public/media_provenance.json under root, keyed by sha256; {} when the file does not exist.

    Each entry: sha256, filename, storage ("git-lfs" or "media-store") and generation {ai_generated, tool, visuals_tool,
    visuals_scope, narration, summarises, disclosure_basis}; a media-store entry also carries size_bytes and duration_s (V-1)."""
    path = Path(root) / MEDIA_PROVENANCE_PATH
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{MEDIA_PROVENANCE_PATH.as_posix()}: unreadable ({type(exc).__name__})") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != MEDIA_PROVENANCE_SCHEMA or not isinstance(payload.get("videos"), list):
        raise ManifestError(f"{MEDIA_PROVENANCE_PATH.as_posix()}: needs schema_version {MEDIA_PROVENANCE_SCHEMA} and a videos array")
    entries: dict[str, dict[str, Any]] = {}
    filenames: set[str] = set()
    for index, entry in enumerate(payload["videos"]):
        where = f"{MEDIA_PROVENANCE_PATH.as_posix()} entry {index}"
        if not isinstance(entry, dict):
            raise ManifestError(f"{where}: is not an object")
        sha, name, storage = entry.get("sha256"), entry.get("filename"), entry.get("storage")
        if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
            raise ManifestError(f"{where}: needs a sha256 of 64 lowercase hex characters")
        if not isinstance(name, str) or not name or storage not in MEDIA_STORAGES:
            raise ManifestError(f"{where}: needs a filename and a storage of git-lfs or media-store")
        if sha in entries or name in filenames:
            raise ManifestError(f"{where}: repeats a sha256 or a filename")
        generation = entry.get("generation")
        if not isinstance(generation, dict) or set(generation) != set(GENERATION_FIELDS):
            raise ManifestError(f"{where}: generation needs exactly {', '.join(GENERATION_FIELDS)}")
        if generation["ai_generated"] is not True or generation["narration"] not in NARRATION_VALUES:
            raise ManifestError(f"{where}: generation needs ai_generated true and narration {', '.join(NARRATION_VALUES)}")
        if generation["visuals_scope"] not in VISUALS_SCOPES:
            raise ManifestError(f"{where}: generation needs a visuals_scope of {' or '.join(VISUALS_SCOPES)}")
        for field in ("tool", "visuals_tool", "disclosure_basis"):
            if not isinstance(generation[field], str) or not generation[field].strip():
                raise ManifestError(f"{where}: generation needs a non-empty {field}")
        summarises = generation["summarises"]
        if summarises is not None and not (isinstance(summarises, str) and summarises.strip()):
            raise ManifestError(f"{where}: generation summarises is a non-empty string or null")
        if storage == "media-store":
            if name not in MEDIA_STORE_VIDEO_NAMES:
                raise ManifestError(f"{where}: {name} is not a media-store video (MEDIA_STORE_VIDEO_NAMES)")
            size, duration = entry.get("size_bytes"), entry.get("duration_s")
            if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
                raise ManifestError(f"{where}: a media-store entry needs size_bytes, a positive integer")
            if not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration <= 0:
                raise ManifestError(f"{where}: a media-store entry needs duration_s, a positive number")
        elif name not in SOURCE_VIDEO_NAMES:
            raise ManifestError(f"{where}: {name} is not a repository video (SOURCE_VIDEO_NAMES)")
        entries[sha] = entry
        filenames.add(name)
    stored = {entry["filename"] for entry in entries.values() if entry["storage"] == "media-store"}
    if entries and stored != set(MEDIA_STORE_VIDEO_NAMES):
        raise ManifestError(f"{MEDIA_PROVENANCE_PATH.as_posix()}: the media-store entries must be exactly MEDIA_STORE_VIDEO_NAMES")
    return entries


def read_lfs_pointer(path: Path) -> dict[str, Any] | None:
    """{"oid", "size"} when the file is a Git LFS pointer, else None (spec 3.11)."""
    try:
        if path.stat().st_size >= LFS_POINTER_MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if not data.startswith(LFS_POINTER_PREFIX):
        return None
    text = data.decode("utf-8", errors="replace")
    oid = re.search(r"^oid sha256:([0-9a-f]{64})$", text, re.MULTILINE)
    size = re.search(r"^size (\d+)$", text, re.MULTILINE)
    if not oid or not size:
        return None
    return {"oid": oid.group(1), "size": int(size.group(1))}


def is_lfs_pointer(path: Path) -> bool:
    return read_lfs_pointer(path) is not None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(HASH_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def file_sha256_and_size(path: Path, *, video_hash: str = "full") -> tuple[str | None, int, str]:
    """(sha256, size, basis). basis is "lfs-pointer", "content" or "size-only" (sha256 None: not hashed)."""
    pointer = read_lfs_pointer(path)
    if pointer is not None:
        return pointer["oid"], pointer["size"], "lfs-pointer"
    size = path.stat().st_size
    if video_hash == "size":
        return None, size, "size-only"
    return sha256_file(path), size, "content"


def _boxes(stream, start: int, end: int):
    position = start
    while position + 8 <= end:
        stream.seek(position)
        header = stream.read(8)
        if len(header) < 8:
            return
        size, box_type = struct.unpack(">I4s", header)
        header_length = 8
        if size == 1:
            large = stream.read(8)
            if len(large) < 8:
                return
            size = struct.unpack(">Q", large)[0]
            header_length = 16
        elif size == 0:
            size = end - position
        if size < header_length:
            return
        yield box_type, position, header_length, size
        position += size


def mp4_duration_seconds(path: Path) -> float | None:
    """Movie duration from the moov/mvhd box (mp4-mvhd-v1); None for a pointer, a missing box or a bad file."""
    if is_lfs_pointer(path):
        return None
    try:
        end = path.stat().st_size
        with path.open("rb") as stream:
            for box_type, position, header_length, size in _boxes(stream, 0, end):
                if box_type != b"moov":
                    continue
                for inner_type, inner_position, inner_header, _ in _boxes(stream, position + header_length, position + size):
                    if inner_type != b"mvhd":
                        continue
                    stream.seek(inner_position + inner_header)
                    version = stream.read(1)[0]
                    stream.read(3)
                    if version == 1:
                        stream.read(16)
                        timescale, duration = struct.unpack(">IQ", stream.read(12))
                    else:
                        stream.read(8)
                        timescale, duration = struct.unpack(">II", stream.read(8))
                    return round(duration / timescale, 3) if timescale else None
    except (OSError, struct.error, IndexError):
        return None
    return None


def lfs_patterns(root: Path) -> list[str]:
    attributes = root / ".gitattributes"
    if not attributes.exists():
        return []
    patterns = []
    for line in attributes.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) >= 2 and not fields[0].startswith("#") and "filter=lfs" in fields[1:]:
            patterns.append(fields[0])
    return patterns


def lfs_tracked(rel_path: str, root: Path) -> bool:
    name = rel_path.rsplit("/", 1)[-1]
    for pattern in lfs_patterns(root):
        target = rel_path if "/" in pattern.strip("/") else name
        if fnmatch.fnmatchcase(target, pattern.lstrip("/")):
            return True
    return False


def is_built_item(item: dict[str, Any], *, governed: bool = True) -> bool:
    """Plan 11.1 "built items": a public-plane, bound item the build admits. A governed build admits the authored
    item and the approved items (Decision D-31); development admits every public-plane, bound item."""
    if item.get("plane") != "public" or not item.get("bound", True):
        return False
    return item.get("kind") == "authored" or item.get("public_service") is True or not governed


def corpus_version_of(rows: list[list[str]], span_scheme: str) -> str:
    """corpus-version-v3 over (item_id, item_version, sha256) rows of the built items (plan 11.1; spec 3.4)."""
    payload = {"scheme": CORPUS_VERSION_SCHEME, "span_scheme": span_scheme, "items": sorted(rows)}
    return "corpus-" + hashlib.sha256(canonical_json(payload)).hexdigest()[:16]


def compute_corpus_version(items: list[dict[str, Any]], span_scheme: str = "span-v2", *, governed: bool = True) -> str:
    """The corpus_version of the items a build admits (governed by default, the value the manifest records).

    Licence fields never enter it; approval does, because it changes membership ("including partial approval").
    """
    return corpus_version_of([[item["id"], item["version"], item["sha256"]] for item in items if is_built_item(item, governed=governed)], span_scheme)


def _existing_licence(existing: dict[str, Any] | None, item_id: str, filenames: list[str], defaults: dict[str, Any]) -> dict[str, Any]:
    if not existing:
        return dict(defaults)
    for raw in existing.get("items", []) or []:
        if not isinstance(raw, dict):
            continue
        same = raw.get("id") == item_id if existing.get("schema_version") == SCHEMA_VERSION else bool(
            filenames and set(filenames) & set(raw.get("asset_filenames", []))
        )
        if same:
            return {field: raw.get(field, defaults[field]) for field in LICENCE_FIELDS}
    return dict(defaults)


def _existing_item(existing: dict[str, Any] | None, item_id: str) -> dict[str, Any] | None:
    if not existing or existing.get("schema_version") != SCHEMA_VERSION:
        return None
    return next((raw for raw in existing.get("items", []) if isinstance(raw, dict) and raw.get("id") == item_id), None)


def _resolve(root: Path, name: str) -> Path | None:
    for candidate_root in (root, root / "update_data"):
        candidate = candidate_root / name
        if candidate.exists():
            return candidate
    return None


def build_manifest(root: Path, existing: dict[str, Any] | None, package: ConfigPackage, *, video_hash: str = "full",
                   warnings: list[str] | None = None) -> dict[str, Any]:
    """The manifest for the assets under root (files resolved as Settings._resolve_source_assets does)."""
    from app.services.content_assembler import MODULE_BLUEPRINTS
    from app.services.spans import (
        AUTHORED_ITEM_ID,
        CANONICAL_TEXT_VERSION,
        SPAN_SCHEME,
        authored_canonical_bytes,
        authored_sha256,
        build_spans,
        canonical_authored,
        canonical_document,
        check_library_versions,
        make_splitter,
        span_set_digest,
    )
    from app.services.content_assembler import DOCUMENT_TITLE_MAP

    warnings = warnings if warnings is not None else []
    check_library_versions(package)
    splitter = make_splitter(package)
    root = Path(root).resolve()
    provenance = load_media_provenance(root)
    provenance_by_name = {entry["filename"]: entry for entry in provenance.values()}
    items: list[dict[str, Any]] = []
    for kind, names in (("document", SOURCE_DOCUMENT_NAMES), ("video", SOURCE_VIDEO_NAMES)):
        for name in names:
            path = _resolve(root, name)
            if path is None:
                raise ManifestError(f"{name}: not found under {root} or its update_data/")
            item_id = source_asset_id(name, kind)
            previous = _existing_item(existing, item_id)
            rel = path.relative_to(root).as_posix()
            sha, size, basis = file_sha256_and_size(path, video_hash=video_hash if kind == "video" else "full")
            if sha is None:
                if previous and previous.get("size_bytes") == size and previous.get("sha256"):
                    sha = previous["sha256"]
                else:
                    raise ManifestError(f"{name}: size changed and --video-hash size cannot hash it; use --video-hash full")
            bound = item_id not in package.q10_unbound_item_ids and name not in package.q10_unbound_filenames
            spans = None
            media = None
            if kind == "document":
                version = "sha256:" + sha[:16]
                canonical = canonical_document(path, item_id=item_id, item_version=version, source_title=DOCUMENT_TITLE_MAP.get(name, path.stem))
                span_ids = [record.span_id for record in build_spans(canonical, splitter)]
                spans = {"scheme": SPAN_SCHEME, "canonical_text": CANONICAL_TEXT_VERSION, "count": len(span_ids), "set_sha256": span_set_digest(span_ids)}
            else:
                duration = mp4_duration_seconds(path) if basis == "content" or basis == "size-only" else None
                if duration is not None:
                    media = {"duration_s": duration, "basis": "mp4-mvhd-v1"}
                elif previous and previous.get("sha256") == sha and previous.get("media"):
                    media = previous["media"]
                else:
                    warnings.append(f"{name}: duration unknown (LFS pointer with no earlier manifest entry)")
                # V-1: the AI-generation fields come from the committed sidecar only, never from an earlier manifest.
                if media is not None:
                    media = {key: value for key, value in media.items() if key != "generation"}
                entry = provenance_by_name.get(name)
                if entry is not None and entry["sha256"] != sha:
                    raise ManifestError(f"{name}: media_provenance sha256 differs from the asset")
                if entry is not None:
                    media = {**(media or {}), "generation": dict(entry["generation"])}
            item = {
                "id": item_id,
                "kind": kind,
                "plane": "public",
                "asset_filenames": [name],
                "asset_paths": [rel],
                "storage": "git-lfs" if lfs_tracked(rel, root) else "git",
                "sha256": sha,
                "hash_basis": "content-sha256",
                "size_bytes": size,
                "version": "sha256:" + sha[:16],
                "bound": bound,
                "unbound_reason": None if bound else Q10_UNBOUND_REASON,
                "spans": spans,
                "media": media,
            }
            item.update(_existing_licence(existing, item_id, [name], DEFAULT_LICENCE))
            item.update(_existing_source_metadata(existing, item_id))
            items.append(item)
    for entry in provenance.values():
        if entry["storage"] != "media-store":
            continue
        # V-1: a media-store video is never on disk in the repository; its item comes from the sidecar alone.
        name, sha = entry["filename"], entry["sha256"]
        item_id = source_asset_id(name, "video")
        item = {
            "id": item_id,
            "kind": "video",
            "plane": "public",
            "asset_filenames": [name],
            "asset_paths": [],
            "storage": "media-store",
            "sha256": sha,
            "hash_basis": "content-sha256",
            "size_bytes": entry["size_bytes"],
            "version": "sha256:" + sha[:16],
            "bound": True,
            "unbound_reason": None,
            "spans": None,
            "media": {"duration_s": float(entry["duration_s"]), "basis": "mp4-mvhd-v1", "generation": dict(entry["generation"])},
        }
        item.update(_existing_licence(existing, item_id, [name], DEFAULT_LICENCE))
        item.update(_existing_source_metadata(existing, item_id))
        items.append(item)
    authored_hash = authored_sha256(MODULE_BLUEPRINTS)
    authored_version = "sha256:" + authored_hash[:16]
    authored_spans = [record.span_id for record in build_spans(canonical_authored(MODULE_BLUEPRINTS, item_version=authored_version), splitter)]
    authored = {
        "id": AUTHORED_ITEM_ID,
        "kind": "authored",
        "plane": "public",
        "asset_filenames": [],
        "asset_paths": [],
        "storage": "code",
        "source_module": AUTHORED_SOURCE_MODULE,
        "sha256": authored_hash,
        "hash_basis": "canonical-json-authored-v1",
        "size_bytes": len(authored_canonical_bytes(MODULE_BLUEPRINTS)),
        "version": authored_version,
        "bound": True,
        "unbound_reason": None,
        "spans": {"scheme": SPAN_SCHEME, "canonical_text": CANONICAL_TEXT_VERSION, "count": len(authored_spans), "set_sha256": span_set_digest(authored_spans)},
        "media": None,
    }
    authored.update(_existing_licence(existing, AUTHORED_ITEM_ID, [], AUTHORED_LICENCE))
    authored.update(_existing_source_metadata(existing, AUTHORED_ITEM_ID))
    items.append(authored)
    items.sort(key=lambda item: item["id"])
    return {
        "schema_version": SCHEMA_VERSION,
        "manifest_status": MANIFEST_STATUS,
        "generator": GENERATOR,
        "span_scheme": SPAN_SCHEME,
        "corpus_version": compute_corpus_version(items, SPAN_SCHEME),
        "items": items,
    }


def _recomputed(manifest: dict[str, Any]) -> dict[str, Any]:
    manifest["corpus_version"] = compute_corpus_version(manifest.get("items", []), str(manifest.get("span_scheme") or "span-v2"))
    return manifest


def repository_view(manifest: dict[str, Any]) -> dict[str, Any]:
    """The manifest without its media-store items (V-1), corpus_version recomputed.

    A media-store video is never in a repository checkout, carries no spans and is served only under ASSET_SOURCE=mount,
    so the fixture and calibration runs over a checkout (with_all_public_approved, span_corpus_view) build without it:
    their measured bodies, recalls and versions stay those of the repository corpus they run on."""
    view = copy.deepcopy(manifest)
    view["items"] = [item for item in view.get("items", []) if item.get("storage") != "media-store"]
    return _recomputed(view)


def span_corpus_view(manifest: dict[str, Any]) -> dict[str, Any]:
    """The repository view with every video's approval withdrawn, corpus_version recomputed (calibration only).

    Videos carry no spans (task 2.7), so approving one for playback (V-1, P2-12-D-14) changes no retrieval result over
    the span index; the Phase 2 calibration of the span-index gate and its frozen Phase 1 baseline measure the
    span-bearing items (documents and the authored curriculum) the manifest approves."""
    view = repository_view(manifest)
    for item in view["items"]:
        if item.get("kind") == "video":
            item["public_service"] = False
    return _recomputed(view)


def with_all_public_approved(manifest: dict[str, Any]) -> dict[str, Any]:
    """A temporary manifest approving every public-plane, bound item (tests and calibration only, never committed).

    It is built over the repository view: the media-store videos (V-1), never in a checkout, are left out."""
    approved = repository_view(manifest)
    for item in approved.get("items", []):
        if item.get("plane") == "public" and item.get("bound", True):
            item["public_service"] = True
    approved["manifest_status"] = "temporary_all_public_approved_never_commit"
    # Approval changes the built membership, so the recorded corpus_version changes with it (plan 11.1).
    approved["corpus_version"] = compute_corpus_version(approved.get("items", []), str(approved.get("span_scheme") or "span-v2"))
    return approved


def dumps_manifest(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def repository_root() -> Path:
    """The repository checkout this module runs from (scripts only; the image has no repository)."""
    parents = Path(__file__).resolve().parents
    return parents[4] if len(parents) > 4 else parents[-1]
