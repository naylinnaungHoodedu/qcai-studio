"""Lecture transcripts as served (Phase 11 slice 11-B; design E12; AC-11-4 "no unaligned timestamp", plan L1784).

The contract itself is services/transcript_contract.py (pure, over bytes). This module joins it to the corpus registry
(which videos are approved and bound, their sha256 and duration) and to the transcripts directory. The curated chapter
outlines are not here: they are frozen in services/transcripts_legacy_curated.py, read only by the legacy policy, the
near-duplicate gate and the frozen AC-2-5 search, never by strict.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.core.structured_logging import FIELDS
from app.schemas import VideoChapter
from app.services import transcript_contract
from app.services.transcript_contract import StateRow, TranscriptRejected, VideoItem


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


# ------------------------------------------------------------------------------------------------ the strict reader

LOGGER = logging.getLogger("qcai.api.transcripts")
# A refused state file is logged once per process (design E12); start-up continues and no chapter is served.
_STATE_REJECTION_LOGGED = False


def load_media_text_state() -> dict[str, StateRow] | None:
    """The committed state rows, or None (logged once per process) when the file is missing, malformed or off its code pin.
    The path is the code's own (transcript_contract.state_file_path), never a setting. Total (R75-02): any other
    exception while the file is read or parsed is the refusal STATE_UNEXPECTED_INPUT, logged by rule id only."""
    global _STATE_REJECTION_LOGGED
    try:
        return transcript_contract.parse_state(transcript_contract.state_file_path().read_bytes())
    except TranscriptRejected as exc:
        rule = exc.rule
    except OSError:
        rule = "state.unreadable"
    except Exception:  # fail closed: never the exception's text, which may quote the file
        rule = transcript_contract.STATE_UNEXPECTED_INPUT
    if not _STATE_REJECTION_LOGGED:
        _STATE_REJECTION_LOGGED = True
        LOGGER.warning("Media-text state file refused; no chapter is served",
                       extra={FIELDS: {"event": "transcripts.state_rejected", "rule": rule}})
    return None


def strict_chapters(transcripts_dir: Path, registry, state: dict[str, StateRow] | None, filename: str,
                    video_sha256: str | None) -> tuple[list[VideoChapter], str]:
    """TRANSCRIPT_POLICY=strict: (chapters, transcript_state) of one served video. Chapters come only from
    transcripts/v2/<sha256>.json when its state row is not none, its bytes have the row's transcript_sha256 and it passes
    the contract as the row's kind; anything else serves [] and state "none", with one transcripts.rejected event (the
    item and a rule id) when a named file is refused. No file is read for a row that is none; the curated chapters are
    never read. Total (R75-02): any exception other than TranscriptRejected while the file is parsed or validated refuses
    this one item as UNEXPECTED_INPUT; the course still loads and the log never carries the exception's text."""
    if state is None or not video_sha256:
        return [], "none"
    row = state.get(video_sha256)
    if row is None or row.transcript == "none":
        return [], "none"

    def refused(rule: str, item_id: str | None = None) -> tuple[list[VideoChapter], str]:
        LOGGER.warning("Transcript refused; no chapter is served for this video",
                       extra={FIELDS: {"event": "transcripts.rejected", "item_id": item_id or row.item_id, "rule": rule}})
        return [], "none"

    try:
        data = transcript_path(transcripts_dir, video_sha256).read_bytes()
    except OSError:
        return refused("file.missing")
    if transcript_contract.sha256_hex(data) != row.transcript_sha256:
        return refused("file.state_mismatch")
    try:
        item = video_item(registry, filename)
        # R75-02 (found by the state matrix): the row must name the manifest item it is keyed by, or nothing is served
        # (validate_corpus.py --check-transcripts reports the same as state.item_id).
        if item is not None and item.item_id != row.item_id:
            return refused("file.state_item_mismatch", item.item_id)
        transcript = transcript_contract.validate_transcript(data, item)
    except TranscriptRejected as exc:
        return refused(exc.rule)
    except Exception:  # fail closed: one item refused, never the course load, never the exception's text
        return refused(transcript_contract.UNEXPECTED_INPUT)
    if transcript.kind != row.transcript:
        return refused("file.kind_mismatch")
    return [chapter.model_copy(deep=True) for chapter in transcript.chapters], row.transcript
