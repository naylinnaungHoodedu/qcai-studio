# Video serving (V-1)

Owner decisions P2-12-D-14 (learner-facing use of the approved videos) and P2-12-D-15 (video serving built on `main` ahead of slice 11-D). Records: `BEP-2-12/00_meta/DECISIONS.md`. Slice 11-D (ADR-013) builds on it without replacing it: `MEDIA_VERIFY` (hashing before serving, off by default), the withdrawals list `corpus/public/withdrawals.json`, the bucket's retention rule and its check, and `/ready`'s `slis.asset_store`. Documents under mount stay refused (SC-11D-19).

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

Start-up refuses in six cases:

- the root is missing or is not a directory;
- the manifest is not schema 2.0;
- any document is approved;
- an object's size differs from the manifest. This check runs whatever `MANIFEST_DRIFT_CHECK` says.
- the settings combine mount with no absolute root, or with an ungoverned build;
- the withdrawals list is missing or is not the PD-116 shape. This one holds under checkout too (PD-117).

A missing object is logged as `media.object_missing` and is not served. It shows on `/ready`:

- `source_assets` drops below `source_assets_approved`;
- `media_store.missing` and `slis.asset_store.missing` count it.

A withdrawn item (listed in `corpus/public/withdrawals.json` by its id or its sha256, PD-116) is never served, in either mode: its route answers 404 before any file is read, and it leaves the catalogue and the media store. `slis.asset_store.withdrawn` counts it. If the manifest still approves it, CI's governance check refuses that manifest, and a governed start-up logs `asset_store.withdrawn_approved` once (SEV-1, SC-11D-9). The withdrawal order (one pull request for the list, the manifest and the licence register, then the deploy, then the printed removal) is in `infra/cloudrun/deployment.md`.

Range requests return 206 for one satisfiable byte range. Following RFC 9110, a Range header with a unit other than `bytes`, or with several ranges (never served as multipart), is ignored and the whole video is sent with 200; an unsatisfiable range answers 416 with `Content-Range: bytes */<size>`. A request re-checks the object's size and answers 503 if it changed after start-up (`assets.media_size_changed`).

A video is reached by its canonical id (`...-video`, the `download_url` the API sends) or by its legacy id. Eight approved videos share their legacy id with a same-stem, unapproved document; the lookup takes the approved video, so a legacy id resolves the same way in both modes. Since slice 11-B (PD-105) the checkout lookup decides governance before it looks at a file: status codes are unchanged except for those eight legacy ids under enforcement with the document on disk (now the video, before 404), and two more by-id cases change only their 404 detail, "not approved" for matches that may not be served with no file on disk (before "not found") and "not found" for a servable match with no file behind an unservable one on disk (before "not approved").

### Under `ASSET_SOURCE=checkout`

This is the default and the rollback. Approved videos are served from the checkout, as before V-1, when their files are on disk.

- **Production image (the rollback):** the image holds no MP4 (`.dockerignore` and `.gcloudignore` exclude `*.mp4`), so the checkout rollback serves no video at all, and `/ready` shows 0 against 14. This matches `infra/cloudrun/deployment.md`.
- **Development checkout with the Git LFS files pulled:** V01-V12 are on disk and the three media-store videos never are, so `/ready` shows 11 against 14.

**Never run a pre-V-1 frontend against an API with `ASSET_SOURCE=mount`** (V1-R2-03). The pre-V-1 frontend (`qcai-frontend-00062-sin` or older) has no AI-generated label: it plays the approved videos with no label, an empty captions track and a "Transcript" heading, and lists V13-V15 in the source panel by kind only, which breaks the labelling condition of P2-12-D-14 (G5.1-G5.3). So a frontend rollback goes with the API side first: set `ASSET_SOURCE=checkout` on the API (and, to take the image back too, then route the API to a pre-V-1 revision by name, or roll it back by digest where the script gives a plan), confirm `/ready` shows 0 served videos, then roll the frontend back. The V-1 frontend against an older or checkout API is safe: a video without a label from the API gets the generic AI-generated label (`GENERIC_AI_VIDEO_LABEL`). After any rollback, open a lesson page with a video and check that every playing video shows its AI-generated label. The runbook is `infra/cloudrun/deployment.md` "Video serving (V-1)", Rollback.

**A digest rollback of the API to a pre-V-1 image needs `ASSET_SOURCE=checkout` first** (V1-R3-01). A pre-V-1 image refuses `ASSET_SOURCE=mount` at start-up in every environment, and a digest deploy keeps the service's environment, so the order is: set `ASSET_SOURCE=checkout` (cloud write, D-05 approval), confirm `/ready` shows `asset_source` `checkout` and 0 against 14, and only then run the `scripts/rollback_by_digest.py` plan (it prints the reset as step 0). The other way round, the rollback revision never starts and V-1 keeps serving. Routing traffic by name to a pre-V-1 revision (`qcai-api-00047-lor`) needs no environment change: that revision keeps its own environment.

### Integrity (`MEDIA_VERIFY`, PD-114)

Under `MEDIA_VERIFY=size`, the default, no object is hashed when it is served, and at start-up only under `MANIFEST_DRIFT_CHECK=full` (every instance start then reads about 3.9 GB over the mount). With `fast`, a substituted object of the same size is not caught by the app: a deviation from E14c, recorded.

Under `MEDIA_VERIFY=sha256` one background thread per instance hashes each present object once after start-up. An object is served only once its hash equals the manifest's; until then its route answers 503 with `Retry-After: 30`. A mismatched or unreadable object answers 404 and logs `asset_store.hash_mismatch` (SEV-1). Its limit (SC-11D-11): the object leaves service, not the catalogue built at start-up, so the lesson still lists it until the next start, which hashes it again. With `MANIFEST_DRIFT_CHECK=full` as well, each object is read twice per start. `sha256` stays off in production until its cost is measured and approved (DI-194).

Under `size` the mitigations are:

- objects are named by their hash;
- write access to the bucket is meant to be held by the staging identity only. **Not verified for the deployed bucket:** the release record (`RELEASE_V1_2026-12-01.md`) records only the API service account's `roles/storage.objectViewer`, and no record names the bucket's write principals (project-level owner and editor roles normally carry storage write too). The owner records them from a cloud read of the bucket's IAM policy before this mitigation is relied on;
- each request re-checks the size;
- the owner's full-download SHA-256 probe covers each object (`scripts/stage_media.py --check` on a download).

## The label (W-1)

The label follows the wording basis the owner approved in `VERIFIER_RELEASE_PLAN.md` G5. It is visible text: it sits beside the player before playback, and it appears again in the lesson's source panel with the SHA-256 prefix and the primary-source references (G5.2). The narration clause is used only for a declared narration (G5).

- **V13, V14** (synthesized narration, declared): "AI-generated video. Narration and some visuals were produced with AI tools and reviewed by people. It summarises <source title>; it is not the source itself. Check facts against the source."
- **V15** (imagery declared; synthesized narration inferred from its production script, not declared, P2-12-D-13 section 3.3): "AI-generated video. Some visuals were produced with AI tools (LTX 2.5 Fast) and reviewed by people. It summarises <source title>; it is not the source itself. Check facts against the source." It asserts no narration method. It says "Some visuals": its record declares one five-second LTX 2.5 Fast plate per scene beside authored graphics, the same kind of declaration as the LTX inserts of V13 and V14 (`visuals_scope` `some`, V1-R2-01).
- **V01-V12** (visuals by LTX 2.5 as the owner reported, P2-12-D-13 Q-3, not verified; narration method and summarised source not stated): "AI-generated video. Its visuals were produced with AI tools (LTX 2.5, as reported by the course owner) and reviewed by people. The narration method is not stated. It summarises course material; it is not a source itself, and which primary source it draws on is not stated. Check facts against the course's primary sources."

**Primary-source references (G5.2).** Each video's entry in the lesson's source panel lists primary-source references (`SourceAsset.primary_sources`, with `primary_sources_basis`):

- **V13-V15:** the source the video summarises (`named`).
- **V01-V12:** the course's three primary sources (Raj et al.; the QC+AI 2025 and 2026 proceedings), marked as the course's sources because the owner has not stated which one each video draws on (`course`), with a link to the full bibliography on `/syllabus`.

**Deviation still open (G5.1 for V01-V12).** G5.1 asks the label to name the primary sources the video is derived from. For V01-V12 the owner has not stated them (P2-12-D-13 section 2), so the label says that the source is not stated and the panel lists the course's sources instead. When the owner states them, they go into `summarises` in `media_provenance.json`, and the manifest is regenerated with `scripts/generate_manifest.py`; the label then names them.

The label's fields come from `corpus/public/media_provenance.json` (schema 1.2), which is keyed by SHA-256. Each `generation` block holds `tool`, `visuals_tool` (the visuals tool the label names), `visuals_scope` (`all` when the record declares the video's visuals AI-generated, V01-V12; `some` when it declares AI-generated inserts or plates only, V13-V15; the label then says "Some visuals"), `narration` (`synthesized` declared, `synthesized_inferred`, or `not_stated`), `summarises` and `disclosure_basis`. `scripts/generate_manifest.py` copies them into each item's `media.generation`; none of them enters `corpus_version`. `validate_corpus.py --check-public-assets` refuses an approved video that has none.

**Elsewhere on the site.** The home, about, syllabus and lesson pages call the videos "AI-generated companion videos", learning resources and not sources. They are never counted as source assets or as the corpus that shapes the curriculum, and the syllabus list shows each video's label. The home page is grounded in curated research, the about page names no lecture media as an input, and the search page says videos are not indexed (V1-R3-02). The lesson page's downloads panel is headed "Course media and references" and lists source documents and AI-generated companion videos under separate headings (V1-R2-01). When the API sends no asset, or cannot be reached, the about page says that source documents and videos are withheld; it never counts a hard-coded list (V1-R2-02).

## Transcripts and captions

- **`TRANSCRIPT_POLICY=strict`** (the default) serves a video's chapter times and excerpts only from a transcript file `transcripts/v2/<video sha256>.json` that passes the transcript contract v2 (`apps/api/app/services/transcript_contract.py`, Phase 11 slice 11-B) and that the state file `corpus/public/media_text_state.json` names with its hash. The state file is pinned in code, so every change to it is a reviewed code change with regenerated records. All 14 rows are `none`: no validated transcript or author note exists (Q-10, DI-174), so strict serves no chapter timestamps or excerpts, and `validate_corpus.py --check-transcripts` prints "0 transcript files; alignment is not evidenced". A refused file serves nothing and logs `transcripts.rejected`; a missing, malformed or off-pin state file serves no chapter, sets every video's `transcript_state` to `none` and logs `transcripts.state_rejected` once.
- **API fields.** Under strict each listed video carries `transcript_state` (`none`, `author_note` or `aligned_transcript`), and a lesson carries `companion_chapters` (each companion's own validated chapters, by asset id) when a companion has any.
- **`legacy`** brings the frozen curated chapter outlines back, times and excerpts included, exactly as before slice 11-B. It is a rollback, and it is logged as `config.override`; the outlines are not aligned with the recordings (R-17). With an 11-B or later frontend the page shows their titles and summaries under "Outline (not a transcript)" and hides their times and excerpts; the API body still carries them. An earlier frontend (`qcai-frontend-00083-tak`, `-00081-der`) shows those unaligned times and excerpts and lets them seek, so set `legacy` only while an 11-B or later frontend serves (D7-01).
- **What the page shows.** "Transcript excerpts" with times, excerpts and seek only when the video's state and every chapter are `aligned_transcript`; attested author-note bounds show times only, under "Outline (not a transcript)"; legacy, mixed or unknown chapters show no time, excerpt or seek.
- **No empty captions track is rendered.** Under either policy, the page says that no transcript or caption track is available (over validated transcript excerpts it says that no caption track is available in the app); under `legacy` the note sits above the chapter outline (V1-R3-01).
- **The 2026 video** is unbound: it has no state row, it is never listed or served, and a transcript file naming it is refused (DI-178).
- **Open:** transcripts or author notes for the 14 videos (DI-174), ASR tooling (DI-175), the rights of derived transcripts (DI-176), W-2 captions (DI-177), and the policy and caption state production runs (DI-180).
- **Out of scope:** SRT caption ingestion (W-2). Documents under mount are not served: start-up refuses an approved document there until a slice approves one and builds its lookup (SC-11D-19).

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
