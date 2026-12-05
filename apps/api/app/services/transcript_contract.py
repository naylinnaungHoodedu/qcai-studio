"""Transcript contract v2 and the media-text state file (Phase 11 slice 11-B, C3; design E12; AC-11-4 "no unaligned
timestamp", plan L1784; R-17 "transcript-or-nothing", L2481).

Pure functions over bytes: nothing here reads the network, a model or a recording. A transcript file lives at
transcripts/v2/<video sha256>.json and is one of two kinds:
- aligned_transcript: cues and chapters. Its source is "asr" (tool and version) with a Content Owner attestation of class
  asr_review, or "author" with an attestation of class audio_comparison whose decision id is in ATTESTATION_DECISIONS, a
  code set that is EMPTY in this slice, so every author-cue file is refused today (SC-11B-21). A narration script is never
  a basis: text equal to the script is not text equal to the audio.
- author_note (Q-10): chapter bounds the Content Owner attests (class chapter_bounds) with a decision id; no cue and no
  excerpt.
The attestation is {class, role, decision, date, covers}: a role from a closed set, never a person's name; covers names
"bounds" and "titles", "summaries" when any chapter has a summary, and "cues" for an aligned transcript, so no
unattested free text reaches a served body. A missing summary is served as "".
Rules (each refusal is a rule id and an index, never file text): exact key sets; item_id, sha256 and filename equal to
the manifest item, which is an approved, bound, public-plane video (the 2026 video is refused by id, filename and
sha256 whatever a manifest says); cues sorted, non-overlapping, 0 <= start < end <= duration_s + 0.5 (the manifest's
mvhd duration), with non-empty text; chapters ordered, non-overlapping, unique ids, each bound within 1.0 s of a cue
bound (aligned), and an excerpt that is a contiguous substring of its own window's cues (the cues inside its bounds
widened by 1.0 s, joined by single spaces). Bounds are checked unrounded; the served integers are floor(start) and
floor(end), refused when equal, so a served time is early by less than 1 s on top of the 1.0 s tolerance (PD-102). Finite
numbers only (no NaN or Infinity, no boolean as a number, no negative zero, no integer too large for a float); a duplicate
key, a byte-order mark, invalid UTF-8, nesting deeper than MAX_DEPTH, text that is not NFC or holds a control character,
and a file over 2 MiB are refused. Every enum field is type-checked as a string before its membership test (R75-02).
No string (a key included) holds a lone surrogate, which JSON reads from an escape and UTF-8 cannot encode, or a
bidirectional embedding, override or isolate control (BIDI_CONTROLS); a backstop refuses any string that cannot be
encoded as UTF-8 for any other reason (D2-01).
The readers in services/transcripts.py are total over this module: any other exception while one
file is parsed or validated refuses that one item as UNEXPECTED_INPUT, never the course load (R75-02). The rule ids are
the numbered table of the Phase 11 spec's section 4 ("Transcript contract rules").
What this cannot prove: that the cues or the chapter bounds match the recording. The attestation is a Content Owner act
the code records and cannot verify (Q-10; DI-174).

The state file corpus/public/media_text_state.json names, per approved video by sha256, its item_id, its transcript
state (none, author_note or aligned_transcript) and, unless none, the transcript file's sha256. It sits outside the
manifest, so manifest_sha256 (stamped on every ledger record) does not move when a transcript is added (SC-11B-6,
PD-103); MEDIA_TEXT_STATE_SHA256 pins it in code instead, so every state change is a reviewed code change. Its path is
computed from this module's own location (parents[2] in the image, parents[4] in a checkout), never from
SOURCE_ASSETS_ROOT, CORPUS_MANIFEST_PATH or the working directory.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
import unicodedata
from typing import Any

from app.schemas import VideoChapter

FORMAT = "qcai-transcript-v2"
STATE_FORMAT = "qcai-media-text-state-v1"
KINDS = ("author_note", "aligned_transcript")
STATE_VALUES = ("none", *KINDS)
MAX_BYTES = 2 * 1024 * 1024
# The deepest nesting a valid file has is 3 (file, cues, cue); anything past MAX_DEPTH is refused before any recursive
# check reads it (R75-02: 1,000 levels parse in Python 3.14 and then overflowed a recursive walk). Nesting deep enough to
# overflow the parser itself (100,000 levels fit in 2 MiB) is json.malformed.
MAX_DEPTH = 8
# The fail-closed rules of the readers (R75-02): any exception other than TranscriptRejected while one transcript file, or
# the state file, is parsed or validated. The log carries the rule id only, never the exception's text.
UNEXPECTED_INPUT = "file.unexpected_input"
STATE_UNEXPECTED_INPUT = "state.unexpected_input"
CUE_END_TOLERANCE_S = 0.5
CHAPTER_BOUND_TOLERANCE_S = 1.0
# Decisions that authorise author cues compared with the audio (class audio_comparison; SC-11B-21). Empty in 11-B: a
# decision id is added here only by a reviewed code change naming the recorded decision.
ATTESTATION_DECISIONS: frozenset[str] = frozenset()
ATTESTATION_ROLES = frozenset({"content_owner"})
ATTESTATION_CLASSES = frozenset({"asr_review", "audio_comparison", "chapter_bounds"})
COVERS = frozenset({"cues", "bounds", "titles", "summaries"})
DECISION_ID = re.compile(r"(?:P2-12-D|P1-D)-[0-9]{2,3}|D-[0-9]{2}|Q-[0-9]{2}")
SHA256 = re.compile(r"[0-9a-f]{64}")
CHAPTER_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# "key": every object key of a transcript or the state file (addendum E4: the longest a file needs is a 64-character sha256).
MAX_TEXT = {"title": 200, "summary": 1000, "excerpt": 1000, "text": 1000, "tool": 100, "version": 100, "key": 100}
# D2-01: the bidirectional embedding, override and isolate controls (U+202A-U+202E, U+2066-U+2069). They reorder the text
# a learner reads around them, so no string of a file may hold one.
BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
# The unbound 2026 video (Q-10): never transcript-bearing, by any identifier, whatever a manifest approves.
EXCLUDED_ITEM_ID = "quantum-computing-and-artificial-intelligence-2026"
EXCLUDED_FILENAME = "Quantum Computing and Artificial Intelligence 2026.mp4"
EXCLUDED_SHA256 = "569fa7f26924e094fc1b911359399f5e23131dae0502cd0d225f2fb058c529cd"

TOP_KEYS = {
    "aligned_transcript": {"format", "kind", "item_id", "sha256", "filename", "source", "attestation", "cues", "chapters"},
    "author_note": {"format", "kind", "item_id", "sha256", "filename", "attestation", "chapters"},
}
CHAPTER_KEYS = {
    "aligned_transcript": ({"id", "title", "start", "end", "excerpt"}, {"summary"}),
    "author_note": ({"id", "title", "start", "end"}, {"summary"}),
}
ATTESTATION_KEYS = {"class", "role", "decision", "date", "covers"}
CUE_KEYS = {"start", "end", "text"}

# The committed state file, pinned: sha256 of its bytes (LF; .gitattributes keeps it LF in every checkout).
MEDIA_TEXT_STATE_SHA256 = "2a1caf121fe465acd437a66c61a52eb6a61c8a9c4c5c0f1705736c1b19a07042"


class TranscriptRejected(ValueError):
    """A refused transcript or state file: rule is a stable id, index the place (never file text)."""

    def __init__(self, rule: str, index: str | int | None = None):
        self.rule = rule
        self.index = index
        super().__init__(rule if index is None else f"{rule} at {index}")


@dataclass(frozen=True)
class VideoItem:
    """What the contract needs of a manifest item: its identity, approval and duration (mvhd, seconds)."""

    item_id: str
    sha256: str | None
    filename: str
    duration_s: float | None
    kind: str = "video"
    approved: bool = False
    bound: bool = False
    public: bool = False


@dataclass(frozen=True)
class Transcript:
    kind: str
    chapters: tuple[VideoChapter, ...]


@dataclass(frozen=True)
class StateRow:
    item_id: str
    transcript: str
    transcript_sha256: str | None


def state_file_path() -> Path:
    """The committed state file beside the corpus manifest the image ships: /app/corpus/public in the image (parents[2]),
    the repository's corpus/public in a checkout (parents[4]). Never from a setting or the working directory."""
    here = Path(__file__).resolve()
    for root in (here.parents[2], here.parents[4] if len(here.parents) > 4 else None):
        if root is not None and (root / "corpus" / "public" / "media_text_state.json").is_file():
            return root / "corpus" / "public" / "media_text_state.json"
    return here.parents[4 if len(here.parents) > 4 else 2] / "corpus" / "public" / "media_text_state.json"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------------------------------------ strict JSON reading


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise TranscriptRejected("json.duplicate_key")
    return dict(pairs)


def _no_constant(name: str) -> Any:
    raise TranscriptRejected("number.not_finite")


def parse_strict_json(data: bytes) -> Any:
    """JSON from bytes: at most 2 MiB, UTF-8 without a byte-order mark, no duplicate key, no NaN or Infinity."""
    if not isinstance(data, (bytes, bytearray)):
        raise TranscriptRejected("file.not_bytes")
    if len(data) > MAX_BYTES:
        raise TranscriptRejected("file.too_large")
    if data.startswith(b"\xef\xbb\xbf"):
        raise TranscriptRejected("file.bom")
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        raise TranscriptRejected("file.not_utf8") from None
    try:
        document = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except TranscriptRejected:
        raise
    except RecursionError:  # nested deep enough to overflow the parser itself
        raise TranscriptRejected("json.malformed") from None
    except ValueError:
        raise TranscriptRejected("json.malformed") from None
    if _depth(document) > MAX_DEPTH:
        raise TranscriptRejected("json.too_deep")
    return document


def _depth(value: Any) -> int:
    """The nesting depth of a parsed value (a scalar is 0), walked without recursion and stopped past MAX_DEPTH."""
    deepest, stack = 0, [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, (dict, list)):
            deepest = max(deepest, depth)
            if deepest > MAX_DEPTH:
                return deepest
            stack.extend((child, depth + 1) for child in (item.values() if isinstance(item, dict) else item))
    return deepest


def _has_surrogate(value: str) -> bool:
    """A lone surrogate (category Cs): json.loads reads an escaped U+D800-U+DFFF without its pair as one character."""
    return any(unicodedata.category(char) == "Cs" for char in value)


def _text(value: Any, field: str, where: str | int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TranscriptRejected(f"{field}.not_text", where)
    # D2-01: a lone surrogate passed every check below in b4ed56e, and the served lesson's JSON response then could not be
    # encoded as UTF-8 (a 500).
    if _has_surrogate(value):
        raise TranscriptRejected(f"{field}.surrogate", where)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # the backstop: whatever the check above says, a string UTF-8 cannot carry is never served
        raise TranscriptRejected(f"{field}.not_utf8", where) from None
    if not allow_empty and not value.strip():
        raise TranscriptRejected(f"{field}.empty", where)
    if unicodedata.normalize("NFC", value) != value:
        raise TranscriptRejected(f"{field}.not_nfc", where)
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise TranscriptRejected(f"{field}.control_character", where)
    if not BIDI_CONTROLS.isdisjoint(value):
        raise TranscriptRejected(f"{field}.bidi_control", where)
    if field in MAX_TEXT and len(value) > MAX_TEXT[field]:
        raise TranscriptRejected(f"{field}.too_long", where)
    return value


def _number(value: Any, field: str, where: str | int) -> float:
    # A bool is an int subclass, so it is refused first; the float conversion is checked before any bound (R75-02: a
    # 400-digit integer raised OverflowError past the refusal handling); a NaN would pass every bound check (each
    # comparison with it is False), so non-finite values are refused here, and so is negative zero.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TranscriptRejected(f"{field}.not_number", where)
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise TranscriptRejected("number.too_large", where) from None
    if not math.isfinite(number):
        raise TranscriptRejected("number.not_finite", where)
    if number == 0 and math.copysign(1.0, number) < 0:
        raise TranscriptRejected("number.negative_zero", where)
    return number


def _keys(value: Any, required: set[str], optional: set[str], rule: str, where: str | int) -> dict:
    if not isinstance(value, dict):
        raise TranscriptRejected(f"{rule}.not_object", where)
    keys = set(value)
    if not required <= keys or not keys <= required | optional:
        raise TranscriptRejected(f"{rule}.keys", where)
    return value


def _strings_nfc(value: Any, where: str) -> None:
    """Every string anywhere in the file (keys included) passes _text: encodable as UTF-8 with no lone surrogate, NFC, and
    free of control characters and bidirectional controls."""
    if isinstance(value, str):
        _text(value, "text", where, allow_empty=True)
    elif isinstance(value, dict):
        for key, item in value.items():
            _text(key, "key", where, allow_empty=True)
            _strings_nfc(item, where)
    elif isinstance(value, list):
        for item in value:
            _strings_nfc(item, where)


# ------------------------------------------------------------------------------------------------ the item identity


def check_item(document: dict, item: VideoItem | None) -> None:
    """The file names exactly its manifest item, which may carry a transcript: an approved, bound, public video, never the
    2026 video."""
    if (document.get("item_id") == EXCLUDED_ITEM_ID or document.get("filename") == EXCLUDED_FILENAME
            or document.get("sha256") == EXCLUDED_SHA256):
        raise TranscriptRejected("item.excluded")
    if item is None:
        raise TranscriptRejected("item.unknown")
    if EXCLUDED_ITEM_ID == item.item_id or EXCLUDED_FILENAME == item.filename or EXCLUDED_SHA256 == item.sha256:
        raise TranscriptRejected("item.excluded")
    if item.kind != "video":
        raise TranscriptRejected("item.not_video")
    if (document.get("item_id"), document.get("sha256"), document.get("filename")) != (item.item_id, item.sha256, item.filename):
        raise TranscriptRejected("item.identity")
    if not item.bound:
        raise TranscriptRejected("item.unbound")
    if not (item.approved and item.public):
        raise TranscriptRejected("item.unapproved")
    if item.duration_s is None or not math.isfinite(item.duration_s) or item.duration_s <= 0:
        raise TranscriptRejected("item.no_duration")


# ------------------------------------------------------------------------------------------------ the contract


def _attestation(document: dict, kind: str, has_summary: bool) -> dict:
    attestation = _keys(document.get("attestation"), ATTESTATION_KEYS, set(), "attestation", "attestation")
    # R75-02: a list or an object is unhashable, so a set membership test raised TypeError; each enum is a str first.
    if not isinstance(attestation["class"], str) or attestation["class"] not in ATTESTATION_CLASSES:
        raise TranscriptRejected("attestation.class", "attestation")
    if not isinstance(attestation["role"], str) or attestation["role"] not in ATTESTATION_ROLES:
        raise TranscriptRejected("attestation.role", "attestation")
    if not isinstance(attestation["decision"], str) or not DECISION_ID.fullmatch(attestation["decision"]):
        raise TranscriptRejected("attestation.decision", "attestation")
    raw_date = attestation["date"]
    try:
        if not isinstance(raw_date, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_date):
            raise ValueError
        date.fromisoformat(raw_date)
    except ValueError:
        raise TranscriptRejected("attestation.date", "attestation") from None
    covers = attestation["covers"]
    if not isinstance(covers, list) or not all(isinstance(entry, str) for entry in covers) or len(covers) != len(set(covers)):
        raise TranscriptRejected("attestation.covers", "attestation")
    if not set(covers) <= COVERS:
        raise TranscriptRejected("attestation.covers_unknown", "attestation")
    needed = {"bounds", "titles"} | ({"summaries"} if has_summary else set()) | ({"cues"} if kind == "aligned_transcript" else set())
    if not needed <= set(covers):
        raise TranscriptRejected("attestation.covers_missing", "attestation")
    expected_class = {"author_note": "chapter_bounds"}.get(kind)
    if kind == "aligned_transcript":
        basis = document["source"].get("basis")
        expected_class = "asr_review" if basis == "asr" else "audio_comparison"
    if attestation["class"] != expected_class:
        raise TranscriptRejected("attestation.class_for_source", "attestation")
    if attestation["class"] == "audio_comparison" and attestation["decision"] not in ATTESTATION_DECISIONS:
        raise TranscriptRejected("attestation.decision_not_listed", "attestation")
    return attestation


def _source(document: dict) -> dict:
    source = document.get("source")
    if not isinstance(source, dict) or "basis" not in source:
        raise TranscriptRejected("source.keys", "source")
    basis = source["basis"]
    if not isinstance(basis, str):
        raise TranscriptRejected("source.basis_not_accepted", "source")
    if basis == "asr":
        _keys(source, {"basis", "tool", "version"}, set(), "source", "source")
        _text(source["tool"], "tool", "source")
        _text(source["version"], "version", "source")
    elif basis == "author":
        _keys(source, {"basis"}, set(), "source", "source")
    else:
        # narration_script and any other basis: equal to a script is not equal to the audio (SC-11B-21).
        raise TranscriptRejected("source.basis_not_accepted", "source")
    return source


def _cues(document: dict, duration_s: float) -> list[tuple[float, float, str]]:
    raw = document.get("cues")
    if not isinstance(raw, list) or not raw:
        raise TranscriptRejected("cues.missing", "cues")
    cues: list[tuple[float, float, str]] = []
    for index, cue in enumerate(raw):
        _keys(cue, CUE_KEYS, set(), "cue", index)
        start, end = _number(cue["start"], "cue.start", index), _number(cue["end"], "cue.end", index)
        text = _text(cue["text"], "text", index)
        if not 0 <= start < end:
            raise TranscriptRejected("cue.bounds", index)
        if end > duration_s + CUE_END_TOLERANCE_S:
            raise TranscriptRejected("cue.after_end", index)
        if cues and start < cues[-1][0]:
            raise TranscriptRejected("cue.unsorted", index)
        if cues and start < cues[-1][1]:
            raise TranscriptRejected("cue.overlap", index)
        cues.append((start, end, text))
    return cues


def _chapters(document: dict, kind: str, duration_s: float, cues: list[tuple[float, float, str]]) -> tuple[VideoChapter, ...]:
    raw = document.get("chapters")
    if not isinstance(raw, list) or not raw:
        raise TranscriptRejected("chapters.missing", "chapters")
    required, optional = CHAPTER_KEYS[kind]
    served: list[VideoChapter] = []
    seen: set[str] = set()
    previous_end = None
    for index, chapter in enumerate(raw):
        _keys(chapter, required, optional, "chapter", index)
        chapter_id = chapter["id"]
        if not isinstance(chapter_id, str) or not CHAPTER_ID.fullmatch(chapter_id):
            raise TranscriptRejected("chapter.id", index)
        if chapter_id in seen:
            raise TranscriptRejected("chapter.duplicate_id", index)
        seen.add(chapter_id)
        title = _text(chapter["title"], "title", index)
        summary = _text(chapter["summary"], "summary", index) if "summary" in chapter else ""
        start, end = _number(chapter["start"], "chapter.start", index), _number(chapter["end"], "chapter.end", index)
        if not 0 <= start < end or end > duration_s + CUE_END_TOLERANCE_S:
            raise TranscriptRejected("chapter.bounds", index)
        if previous_end is not None and start < previous_end:
            raise TranscriptRejected("chapter.order", index)
        previous_end = end
        excerpt = None
        if kind == "aligned_transcript":
            if not any(abs(start - cue_start) <= CHAPTER_BOUND_TOLERANCE_S for cue_start, _, _ in cues):
                raise TranscriptRejected("chapter.start_off_cue", index)
            if not any(abs(end - cue_end) <= CHAPTER_BOUND_TOLERANCE_S for _, cue_end, _ in cues):
                raise TranscriptRejected("chapter.end_off_cue", index)
            excerpt = _text(chapter["excerpt"], "excerpt", index)
            window = " ".join(text for cue_start, cue_end, text in cues
                              if cue_start >= start - CHAPTER_BOUND_TOLERANCE_S and cue_end <= end + CHAPTER_BOUND_TOLERANCE_S)
            if excerpt not in window:
                raise TranscriptRejected("chapter.excerpt_not_in_window", index)
        served_start, served_end = math.floor(start), math.floor(end)
        if served_start == served_end:
            raise TranscriptRejected("chapter.floor_equal", index)
        served.append(VideoChapter(id=chapter_id, title=title, timestamp_start=served_start, timestamp_end=served_end,
                                   summary=summary, transcript_excerpt=excerpt, transcript_status=kind))
    return tuple(served)


def validate_transcript(data: bytes, item: VideoItem | None) -> Transcript:
    """The served chapters of a transcript file, or TranscriptRejected (a rule id and an index; never file text)."""
    document = parse_strict_json(data)
    if not isinstance(document, dict):
        raise TranscriptRejected("file.not_object")
    if not isinstance(document.get("format"), str) or document["format"] != FORMAT:
        raise TranscriptRejected("file.format")
    kind = document.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise TranscriptRejected("file.kind")
    _keys(document, TOP_KEYS[kind], set(), "file", "file")
    _strings_nfc(document, "file")
    check_item(document, item)
    duration_s = float(item.duration_s)
    cues: list[tuple[float, float, str]] = []
    if kind == "aligned_transcript":
        _source(document)
        cues = _cues(document, duration_s)
    chapters = document.get("chapters")
    has_summary = isinstance(chapters, list) and any(isinstance(chapter, dict) and "summary" in chapter for chapter in chapters)
    _attestation(document, kind, has_summary)
    return Transcript(kind=kind, chapters=_chapters(document, kind, duration_s, cues))


# ------------------------------------------------------------------------------------------------ the state file


_CODE_PIN = object()


def parse_state(data: bytes, *, pinned: str | None | object = _CODE_PIN) -> dict[str, StateRow]:
    """The state rows by video sha256, or TranscriptRejected. By default the bytes must have the code pin's sha256
    (MEDIA_TEXT_STATE_SHA256, read at call time); pinned=None skips the pin (a test's own fixture state only)."""
    expected = MEDIA_TEXT_STATE_SHA256 if pinned is _CODE_PIN else pinned
    if expected is not None and sha256_hex(bytes(data)) != expected:
        raise TranscriptRejected("state.off_pin")
    document = parse_strict_json(data)
    _keys(document, {"format", "note", "videos"}, set(), "state", "state")
    # R75-02 (found by the state matrix): every string of the state file is checked as a transcript's are (NFC, no
    # control character; a value at most 1,000 characters), so a row's item id cannot carry a megabyte into the log.
    # Addendum E4: keys too, each at most 100 characters (key.too_long), and a key that is not a sha256 is named by its
    # row's position below, never echoed.
    _strings_nfc(document, "state")
    if not isinstance(document["format"], str) or document["format"] != STATE_FORMAT:
        raise TranscriptRejected("state.format")
    _text(document["note"], "text", "state")
    videos = document["videos"]
    if not isinstance(videos, dict) or not videos:
        raise TranscriptRejected("state.videos")
    rows: dict[str, StateRow] = {}
    item_ids: set[str] = set()
    for position, (sha, row) in enumerate(videos.items()):
        if not isinstance(sha, str) or not SHA256.fullmatch(sha):
            raise TranscriptRejected("state.sha256", position)
        if not isinstance(row, dict) or "transcript" not in row:
            raise TranscriptRejected("state.row_keys", sha)
        transcript = row["transcript"]
        if not isinstance(transcript, str) or transcript not in STATE_VALUES:
            raise TranscriptRejected("state.transcript", sha)
        _keys(row, {"item_id", "transcript"} | ({"transcript_sha256"} if transcript != "none" else set()), set(), "state.row", sha)
        item_id = row["item_id"]
        if not isinstance(item_id, str) or not item_id:
            raise TranscriptRejected("state.item_id", sha)
        if sha == EXCLUDED_SHA256 or item_id == EXCLUDED_ITEM_ID:
            raise TranscriptRejected("state.excluded", sha)
        if item_id in item_ids:
            raise TranscriptRejected("state.duplicate_item", sha)
        item_ids.add(item_id)
        transcript_sha = row.get("transcript_sha256")
        if transcript != "none" and not (isinstance(transcript_sha, str) and SHA256.fullmatch(transcript_sha)):
            raise TranscriptRejected("state.transcript_sha256", sha)
        rows[sha] = StateRow(item_id=item_id, transcript=transcript, transcript_sha256=transcript_sha)
    return rows


def state_problems(rows: dict[str, StateRow], approved: dict[str, VideoItem]) -> list[str]:
    """The state rows against the approved videos (sha256 to item): exactly one row per approved video, with its id."""
    problems = []
    for sha in sorted(set(approved) - set(rows)):
        problems.append(f"state.missing_row: {approved[sha].item_id}")
    for sha in sorted(set(rows) - set(approved)):
        problems.append(f"state.extra_row: {rows[sha].item_id}")
    for sha in sorted(set(rows) & set(approved)):
        if rows[sha].item_id != approved[sha].item_id:
            problems.append(f"state.item_id: {approved[sha].item_id}")
    return problems
