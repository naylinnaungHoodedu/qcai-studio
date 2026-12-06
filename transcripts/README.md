# Lecture transcripts (contract v2)

Phase 11 slice 11-B (design E12; AC-11-4 "no unaligned timestamp"; R-17 "transcript-or-nothing").

**Today no video has a transcript or an author note.** Under `TRANSCRIPT_POLICY=strict` (the default) the API therefore
serves no chapter timestamp or excerpt for any video, and each approved video carries `transcript_state: "none"`.
`TRANSCRIPT_POLICY=legacy` (the rollback, logged as `config.override` outside development) serves the frozen curated
outlines of `apps/api/app/services/transcripts_legacy_curated.py` again: their timestamps and excerpts are **not** aligned
with any recording. The page hides them (it shows times and excerpts only for validated chapters), but the API body
carries them.

## Where a transcript goes

- `transcripts/v2/<video sha256>.json`: one file per video, named by the video's content sha256 (the manifest item's).
- `corpus/public/media_text_state.json`: one row per approved video (`item_id`, `transcript`: `none`, `author_note` or
  `aligned_transcript`, and `transcript_sha256` when not `none`). Its sha256 is pinned in
  `apps/api/app/services/transcript_contract.py` (`MEDIA_TEXT_STATE_SHA256`), so adding a transcript is always a reviewed
  code change: the file, its state row, the pin and the regenerated code-pinned records land together.
- Nothing else: any other JSON in this directory (a `<video stem>.json` of the old shape included) is refused by
  `python scripts/validate_corpus.py --check-transcripts`, a required CI step. This example file is the only exception
  and is never read.

## The two kinds

- `aligned_transcript`: `cues` (sorted, non-overlapping, `0 <= start < end <= duration + 0.5 s`, non-empty text) and
  `chapters` (ordered, unique ids, each bound within 1.0 s of a cue bound, `excerpt` a contiguous substring of the cues in
  its window). `source` is `{"basis": "asr", "tool": ..., "version": ...}` with an attestation of class `asr_review`, or
  `{"basis": "author"}` with class `audio_comparison` and a decision id listed in `ATTESTATION_DECISIONS` (empty today, so
  author cues are refused). A narration script is never a basis: text equal to the script is not text equal to the audio.
- `author_note` (Q-10): chapter bounds the Content Owner attests (class `chapter_bounds`, with a decision id); no cues and
  no excerpt.

The `attestation` is `{class, role, decision, date, covers}`: the role is `content_owner`, never a person's name; `covers`
names `bounds` and `titles`, `summaries` when a chapter has one, and `cues` for an aligned transcript. Served times are
`floor(start)` and `floor(end)`. The checker refuses duplicate keys, a byte-order mark, text that is not NFC or holds a
control character, NaN or Infinity, a boolean as a number and files over 2 MiB; its messages name a rule and an index,
never file text.

## What the code cannot prove

That the cues or bounds match the audio. The attestation is a Content Owner act the code records and cannot verify. Rights
to publish a derived transcript (D-02/D-31), ASR tooling and the 14 videos' transcripts or author notes are open
(DI-174, DI-175, DI-176). Caption delivery (W-2) is not part of this contract (DI-177). The 2026 video is never
transcript-bearing (Q-10).

`_example.chapter-transcript.json` shows the `aligned_transcript` shape for a synthetic item; its text is a placeholder,
not a transcript of any recording.
