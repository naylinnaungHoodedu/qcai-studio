"""Lecture transcripts as served (Phase 11 slice 11-B; design E12; AC-11-4 "no unaligned timestamp", plan L1784).

The contract itself is services/transcript_contract.py (pure, over bytes). This module joins it to the corpus registry
(which videos are approved and bound, their sha256 and duration) and to the transcripts directory. The curated chapter
outlines are not here: they are frozen in services/transcripts_legacy_curated.py, read only by the legacy policy, the
near-duplicate gate and the frozen AC-2-5 search, never by strict.
"""

from __future__ import annotations

from pathlib import Path

from app.services.transcript_contract import VideoItem


def video_item(registry, filename: str) -> VideoItem | None:
    """The contract's view of a video's manifest item through the registry: identity, duration and whether it is approved,
    bound and public. None when the manifest does not name the file."""
    item = registry.item_for_filename(filename)
    if item is None:
        return None
    return VideoItem(item_id=item.item_id, sha256=item.sha256, filename=filename, duration_s=item.media_duration_s, kind=item.kind,
                     approved=any(filename in approved.asset_filenames for approved in registry.approved_items),
                     bound=registry.is_bound(filename), public=not registry.is_private_plane(filename))


def approved_videos(registry) -> dict[str, VideoItem]:
    """Every approved, bound, public video of the registry's manifest, by sha256: the rows the state file must hold."""
    out: dict[str, VideoItem] = {}
    for item in registry.approved_items:
        if item.kind != "video" or not item.asset_filenames or not item.sha256:
            continue
        found = video_item(registry, item.asset_filenames[0])
        if found is not None and found.approved and found.bound and found.public:
            out[item.sha256] = found
    return out


def transcript_path(transcripts_dir: Path, video_sha256: str) -> Path:
    """Where a video's v2 transcript or author note lives: transcripts/v2/<video sha256>.json."""
    return Path(transcripts_dir) / "v2" / f"{video_sha256}.json"
