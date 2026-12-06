"""The read-only media store behind ASSET_SOURCE=mount (V-1, owner decisions P2-12-D-14 and P2-12-D-15; design E14a).

The approved videos live in a private Cloud Storage bucket mounted read-only into the API container. SOURCE_MEDIA_ROOT
is the mount root, and each approved video is stored content-addressed at

    <SOURCE_MEDIA_ROOT>/media/sha256/<lowercase sha256 hex>

Only approved video items are served from it; SOURCE_ASSETS_ROOT is never consulted under mount. Start-up (open())
refuses a root that is not a directory, a manifest that is not schema 2.0 (a 1.0 item has no sha256), any approved
document (the document pipeline is keyed on filenames, which a content-addressed object does not have; slice 11-D
generalises this) and an object whose size differs from the manifest (drift: the bytes are not the approved bytes;
this check runs whatever MANIFEST_DRIFT_CHECK says). A missing object is logged and not served, and /ready shows it as
a count mismatch. Nothing is hashed at start-up: a network mount cannot hash about 3.9 GB at every instance start, so a
same-size substituted object is not caught here (a recorded deviation from E14; the objects are named by hash, write
access is meant to be limited to the staging identity, which is not verified for the deployed bucket, and the owner's
full-download sha256 probe covers it).

Slice 11-D (PD-117): an approved video that corpus/public/withdrawals.json lists, by its item id or its sha256, is given
the state "withdrawn" before any stat: it is never served or listed and is counted apart, never as missing.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from threading import Lock

from app.core.config import Settings
from app.core.structured_logging import FIELDS

LOGGER = logging.getLogger("qcai.api.media_store")
PRESENT = "present"
MISSING = "missing"
WITHDRAWN = "withdrawn"


@dataclass(frozen=True)
class MediaObject:
    """One approved video item in the media store."""

    item_id: str
    filename: str
    sha256: str
    size_bytes: int
    path: Path
    state: str  # "present" | "missing" | "withdrawn"


@dataclass(frozen=True)
class MediaStoreReport:
    approved: int
    present: int
    missing: tuple[str, ...]  # item ids
    withdrawn: tuple[str, ...] = ()  # item ids the withdrawals list names (PD-117)


def object_path(root: Path, sha256: str) -> Path:
    """Where an object with this content hash is stored under the media root (design E14a)."""
    return root / "media" / "sha256" / sha256


class MediaStore:
    def __init__(self, settings: Settings, registry=None):
        from app.core.corpus_governance import get_corpus_registry

        self.settings = settings
        self.registry = registry if registry is not None else get_corpus_registry(settings)
        root = settings.media_root
        if root is None:
            raise RuntimeError("The media store exists only under ASSET_SOURCE=mount with SOURCE_MEDIA_ROOT set.")
        self.root: Path = root
        self._objects: dict[str, MediaObject] = {}
        self.report: MediaStoreReport | None = None

    def open(self) -> MediaStoreReport:
        """The start-up check; each refusal raises CorpusGovernanceError. Idempotent."""
        from app.core.corpus_governance import CorpusGovernanceError

        if self.report is not None:
            return self.report
        if not self.root.is_dir():
            raise CorpusGovernanceError(f"SOURCE_MEDIA_ROOT {self.root} is not a directory")
        registry = self.registry
        if registry.schema_version != "2.0":
            raise CorpusGovernanceError("ASSET_SOURCE=mount needs a schema 2.0 corpus manifest (items addressed by sha256)")
        documents = sorted(item.item_id for item in registry.approved_items if item.kind == "document")
        if documents:
            raise CorpusGovernanceError(
                f"ASSET_SOURCE=mount serves approved videos only; an approved document cannot be served from the media store: {documents[0]}"
            )
        objects: dict[str, MediaObject] = {}
        missing: list[str] = []
        withdrawn: list[str] = []
        for item in registry.approved_items:
            if item.kind != "video" or not item.asset_filenames:
                continue
            path = object_path(self.root, item.sha256)
            # The sha256 was validated as 64 lowercase hex characters at load, so the path cannot leave the root.
            if not path.resolve().is_relative_to(self.root):
                raise CorpusGovernanceError(f"media object path leaves SOURCE_MEDIA_ROOT: {item.item_id}")
            if registry.is_withdrawn(item.asset_filenames[0]):
                # PD-117: never served, whatever the bucket holds; app.main logs asset_store.withdrawn_approved for it.
                state = WITHDRAWN
                withdrawn.append(item.item_id)
            elif not path.is_file():
                LOGGER.warning("Approved media object missing", extra={FIELDS: {"event": "media.object_missing", "item_id": item.item_id}})
                state = MISSING
                missing.append(item.item_id)
            else:
                if path.stat().st_size != item.size_bytes:
                    raise CorpusGovernanceError(f"media object size differs: {item.item_id}")
                state = PRESENT
            filename = item.asset_filenames[0]
            objects[filename] = MediaObject(item.item_id, filename, item.sha256, item.size_bytes, path, state)
        present = sum(1 for media in objects.values() if media.state == PRESENT)
        self._objects = objects
        self.report = MediaStoreReport(approved=len(objects), present=present, missing=tuple(missing), withdrawn=tuple(withdrawn))
        LOGGER.info(
            "Media store checked",
            extra={FIELDS: {"event": "media.store_checked", "approved": len(objects), "present": present, "missing": len(missing)}},
        )
        return self.report

    def lookup(self, filename: str) -> MediaObject | None:
        """The present, approved video with this filename, else None."""
        self.open()
        media = self._objects.get(filename)
        return media if media is not None and media.state == PRESENT else None

    def present_objects(self) -> list[MediaObject]:
        """The present, approved videos, in manifest order."""
        self.open()
        return [media for media in self._objects.values() if media.state == PRESENT]


# Settings objects are not hashable; the store is kept per settings object, which it holds (so its id is never reused).
_STORES: dict[int, MediaStore] = {}
_STORES_LOCK = Lock()


def get_media_store(settings: Settings) -> MediaStore:
    """The process's media store for these settings, built once (the start-up check runs on first open())."""
    with _STORES_LOCK:
        store = _STORES.get(id(settings))
        if store is None or store.settings is not settings:
            store = MediaStore(settings)
            _STORES[id(settings)] = store
        return store
