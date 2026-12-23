"""The read-only media store behind ASSET_SOURCE=mount (V-1, owner decisions P2-12-D-14 and P2-12-D-15; design E14a, E14c).

The approved videos live in a private Cloud Storage bucket mounted read-only into the API container. SOURCE_MEDIA_ROOT
is the mount root, and each approved video is stored content-addressed at

    <SOURCE_MEDIA_ROOT>/media/sha256/<lowercase sha256 hex>

Only approved video items are served from it; SOURCE_ASSETS_ROOT is never consulted under mount. Start-up (open())
refuses a root that is not a directory, a manifest that is not schema 2.0 (a 1.0 item has no sha256), any approved
document and an object whose size differs from the manifest (drift: the bytes are not the approved bytes; this check
runs whatever MANIFEST_DRIFT_CHECK says). Documents stay refused under mount (PD-115, SC-11D-19): the document pipeline is
keyed on filenames, which a content-addressed object does not have, and the manifest approves no document; the slice
that first approves a document generalises the store. A missing object is logged and not served, and /ready shows it as
a count mismatch.

MEDIA_VERIFY (design E14c, PD-114) says how a present object is checked before it is served:
- "size", the default (SC-11D-10, DI-194): V-1's check, the manifest's size at start-up and at each request
  (app.api.routes.assets). The store hashes nothing, so a same-size substituted object is served; the objects are named
  by hash and only the staging identity is meant to write them. MANIFEST_DRIFT_CHECK=full hashes every approved object
  synchronously at start-up and refuses a mismatch, at the cost of reading every object (about 3.9 GB) at each instance
  start, which is why production keeps "fast".
- "sha256": open() also starts one background thread per store ("media-verify") that hashes each present object once,
  in manifest order. An object is "unverified" until its hash equals the manifest's, then "verified"; the route answers
  503 with Retry-After for an unverified object and serves a verified one. A "mismatched" object (one whose hash differs,
  or that cannot be read) is never served again by this instance (404), logs asset_store.hash_mismatch once by item id,
  and stays in the catalogue built at start-up until the next start hashes it again (SC-11D-11). The thread ends with
  asset_store.verification_done (counts and seconds). With MANIFEST_DRIFT_CHECK=full each object is read twice.
lookup() and present_objects() keep V-1's meaning under both settings (present and size-checked), because drift_report
and the catalogue call them before any hash completes; serve_state() is the route's question.

Slice 11-D (PD-117): an approved video that corpus/public/withdrawals.json lists, by its item id or its sha256, is given
the state "withdrawn" before any stat: it is never served or listed and is counted apart, never as missing.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from threading import Lock, Thread
import time

from app.core.config import Settings
from app.core.structured_logging import FIELDS

LOGGER = logging.getLogger("qcai.api.media_store")
PRESENT = "present"
MISSING = "missing"
WITHDRAWN = "withdrawn"
# MEDIA_VERIFY=sha256 (PD-114): the verification state of a present object.
UNVERIFIED = "unverified"
VERIFIED = "verified"
MISMATCHED = "mismatched"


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
        # MEDIA_VERIFY=sha256: filename -> unverified | verified | mismatched, written by the thread, read by requests.
        self._verification: dict[str, str] = {}
        self._verification_lock = Lock()
        self.verification_thread: Thread | None = None

    def open(self) -> MediaStoreReport:
        """The start-up check; each refusal raises CorpusGovernanceError. Idempotent."""
        from app.core.corpus_governance import CorpusGovernanceError

        if self.report is not None:
            return self.report
        if not self.root.is_dir():
            raise CorpusGovernanceError("SOURCE_MEDIA_ROOT is not a directory")
        registry = self.registry
        if registry.schema_version != "2.0":
            raise CorpusGovernanceError("ASSET_SOURCE=mount needs a schema 2.0 corpus manifest (items addressed by sha256)")
        documents = sorted(item.item_id for item in registry.approved_items if item.kind == "document")
        if documents:
            raise CorpusGovernanceError(
                f"ASSET_SOURCE=mount serves approved videos only; an approved document cannot be served from the media store: {registry.shown(documents[0])}"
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
                raise CorpusGovernanceError(f"media object path leaves SOURCE_MEDIA_ROOT: {registry.shown(item.item_id)}")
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
                    raise CorpusGovernanceError(f"media object size differs: {registry.shown(item.item_id)}")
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
        if self.settings.media_verify == "sha256":
            self._start_verification([media for media in objects.values() if media.state == PRESENT])
        return self.report

    def _start_verification(self, present: list[MediaObject]) -> None:
        """MEDIA_VERIFY=sha256 (PD-114): one daemon thread per store hashes each present object once, in manifest order."""
        with self._verification_lock:
            self._verification = {media.filename: UNVERIFIED for media in present}
        self.verification_thread = Thread(target=self._verify, args=(present,), name="media-verify", daemon=True)
        self.verification_thread.start()

    def _verify(self, present: list[MediaObject]) -> None:
        from app.core import manifest_v2

        started = time.monotonic()
        for media in present:
            try:
                sha256, size, _basis = manifest_v2.file_sha256_and_size(media.path)
                matches = (sha256, size) == (media.sha256, media.size_bytes)
            except Exception:  # an object that cannot be read is not shown to be the approved bytes: never served
                matches = False
            with self._verification_lock:
                self._verification[media.filename] = VERIFIED if matches else MISMATCHED
            if not matches:
                LOGGER.error("Media object hash differs", extra={FIELDS: {"event": "asset_store.hash_mismatch", "item_id": media.item_id}})
        with self._verification_lock:
            states = list(self._verification.values())
        LOGGER.info(
            "Media verification done",
            extra={FIELDS: {"event": "asset_store.verification_done", "verified": states.count(VERIFIED),
                            "mismatched": states.count(MISMATCHED), "seconds": round(time.monotonic() - started, 3)}},
        )

    def join_verification(self, timeout: float | None = None) -> bool:
        """Wait for the verification thread; True when none runs (MEDIA_VERIFY=size) or it has finished."""
        thread = self.verification_thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    def serve_state(self, filename: str) -> tuple[MediaObject | None, str]:
        """The route's question: (the object, its state). A present object under MEDIA_VERIFY=size is "present"; under
        sha256 its verification state (unverified, verified or mismatched). Otherwise (None, missing | withdrawn)."""
        self.open()
        media = self._objects.get(filename)
        if media is None:
            return None, MISSING
        if media.state != PRESENT:
            return None, media.state
        if self.settings.media_verify != "sha256":
            return media, PRESENT
        with self._verification_lock:
            return media, self._verification.get(filename, UNVERIFIED)

    def counts(self) -> dict[str, int]:
        """The live counts (no id, path or hash): approved, present, missing and withdrawn from start-up; verified,
        unverified and mismatched under MEDIA_VERIFY=sha256 (they partition present; 0 under size)."""
        report = self.open()
        with self._verification_lock:
            states = list(self._verification.values())
        return {"approved": report.approved, "present": report.present, "missing": len(report.missing),
                "verified": states.count(VERIFIED), "unverified": states.count(UNVERIFIED), "mismatched": states.count(MISMATCHED),
                "withdrawn": len(report.withdrawn)}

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
