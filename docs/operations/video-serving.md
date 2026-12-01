# Video serving (V-1)

Owner decisions P2-12-D-14 (learner-facing use of the approved videos) and P2-12-D-15 (video serving built on `main` ahead of slice 11-D). Records: `BEP-2-12/00_meta/DECISIONS.md`. Slice 11-D later absorbs or supersedes this change.

## What is served

- **14 videos:** V01-V05 and V07-V15, each approved by SHA-256 in `corpus/public/manifest.json` and in a reviewed row of `corpus/license-register.csv`.
- **V06** (`Quantum Computing and Artificial Intelligence 2026.mp4`) is excluded. It stays unapproved and unbound (Q-10), and it is never served, whatever is in the media store.
- **Rights:** the register rows record the owner's assertion and approval under P2-12-D-14 (`reviewed_by` "Project owner"). There is no library review behind them. The rights of the summarised primary sources remain unverified.
- **Never ground truth:** the videos are learning resources. Ground truth stays the primary e-books and proceedings.

## Where the bytes live

The videos are never in the image, the build context or any Git commit:

- **V01-V12** are Git LFS files in the repository.
- **V13-V15** are the three 15-minute documentaries. They are not in the repository at all; `MEDIA_STORE_VIDEO_NAMES` names them.

### Under `ASSET_SOURCE=mount`

The API reads every approved video from a private Cloud Storage bucket mounted read-only at `SOURCE_MEDIA_ROOT`. Each object is at `<SOURCE_MEDIA_ROOT>/media/sha256/<lowercase sha256>`; this content addressing is design E14a. `SOURCE_ASSETS_ROOT` is never read for a video.

Start-up refuses in five cases:

- the root is missing or is not a directory;
- the manifest is not schema 2.0;
- any document is approved;
- an object's size differs from the manifest. This check runs whatever `MANIFEST_DRIFT_CHECK` says.
- the settings combine mount with no absolute root, or with an ungoverned build.

A missing object is logged as `media.object_missing` and is not served. It shows on `/ready`:

- `source_assets` drops below `source_assets_approved`;
- `media_store.missing` counts it.

Range requests return 206 as before. A request re-checks the object's size and answers 503 if it changed after start-up (`assets.media_size_changed`).

### Under `ASSET_SOURCE=checkout`

This is the default and the rollback. Approved videos are served from the checkout as before. The three media-store videos are never served, so `/ready` shows 11 against 14.

### Integrity (deviation from E14, recorded)

No object is hashed at start-up or when it is served. A network mount cannot hash about 3.9 GB at every instance start, so a substituted object of the same size would not be caught by the app. The mitigations are:

- objects are named by their hash;
- only the staging identity has write access;
- each request re-checks the size;
- the owner's full-download SHA-256 probe covers each object (`scripts/stage_media.py --check` on a download).

## The label (W-1)

The label follows the wording basis the owner approved in `VERIFIER_RELEASE_PLAN.md` G5. It is visible text: it sits beside the player before playback, and it appears again in the lesson's source panel with the SHA-256 prefix.

- **V13-V15** (synthesized narration, declared or inferred): "AI-generated video. Narration and some visuals were produced with AI tools and reviewed by people. It summarises <source title>; it is not the source itself. Check facts against the source."
- **V01-V12** (narration method not stated): "AI-generated video. It was produced with AI tools and reviewed by people. It summarises course source material for this lesson; it is not a source itself. Check facts against the lesson's sources."

The label's fields come from `corpus/public/media_provenance.json`, which is keyed by SHA-256. `scripts/generate_manifest.py` copies them into each item's `media.generation`, and `validate_corpus.py --check-public-assets` refuses an approved video that has none.

For V01-V12, the tool "LTX 2.5 (owner-reported)" is owner-reported (P2-12-D-13 Q-3) and has not been verified.

## Transcripts and captions

- **`TRANSCRIPT_POLICY=strict`** (the default) serves no chapter timestamps or excerpts, because no validated transcript exists.
- **`legacy`** brings the curated chapter outlines back. It is a rollback, and it is logged as `config.override`. The page labels the outlines "Outline (not a transcript)".
- **No empty captions track is rendered.** The page says that no transcript or caption track is available.
- **Out of scope:** SRT caption ingestion (W-2) and the slice 11-D generalisation.

## Bindings

Each lesson keeps one primary video. A documentary is a companion video on the lesson whose lecture comes from the same source book:

| Video | Lesson |
|---|---|
| V14 "Inside QC+AI 2025" | `nisq-reality-overview` (primary V05) |
| V13 "Inside QC+AI 2026" | `clinical-and-kernel-qcai-systems` (the excluded V06 slot; the documentary is its only player) |
| V15 "The Industry Use Cases" | `industry-use-cases` (primary V02) |

The binding is the blueprint field `companion_video_files`. It is not part of the authored text, so it changes neither the authored SHA-256 nor any span.

**R-18 exposure.** V13 sits on the lesson that teaches QUEN. Its aneurysm chapter and numeric cards are in the R-18 risk class. The owner approved serving; R-18 is tracked separately (P2-12-D-16).

## Operations

See `infra/cloudrun/deployment.md`, section "Video serving (V-1): the media mount": staging with `scripts/stage_media.py`, the bucket and volume, the settings, the start-up refusals, the no-traffic probe and the rollback.
