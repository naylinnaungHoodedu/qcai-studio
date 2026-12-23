# ADR-013: Media delivery and code-only releases

## Status

Accepted for engineering on 2026-12-05 (Phase 11 slice 11-D); the D-10 "existing route" reading awaits the PfO's
ratification (DI-149). The slice's parameters are provisional defaults PD-114..PD-123; its spec readings are the SC-11D
rows of the slice plan, those that needed it confirmed by the lead (SC-11D-9, -10, -12, -14, -20, -21 and -22). This
record states a mechanism; it is no evidence for any acceptance criterion (see Residuals).

## Context

- V-1 (P2-12-D-14, P2-12-D-15): the owner-approved videos are served from a private Cloud Storage bucket mounted
  read-only into the API container (`ASSET_SOURCE=mount`), each stored at `media/sha256/<sha256>`. Start-up checks each
  object's size only, a recorded deviation from E14c.
- D-10 REC "Media to object storage", "existing route" (L2551) is not ratified. The Phase 11 entry (section 0.2 of the
  spec) has slice 11-D apply the recommended reading as a provisional default.
- Hold H9 (A-15 "P11 storage", release evidence "Approved budget") and Q-20 are open, while V-1's bucket, its objects
  and their reads already exist under P2-12-D-14 and P2-12-D-15 (DI-193).
- Release v1.0.0 was a split pair of zips that carried the curated MP4 and DOCX files and could not be built while they
  were unapproved. The design makes releases code only (E15, E16) and a media file in an image or a release a stop
  condition (E25).
- Withdrawal (E14e) had no list in the repository: the rollback planner read a missing list as empty.

## Decision

1. **The route stays the only path.** A learner gets a media file only through the existing authenticated asset routes,
   with byte ranges; no signed URL, public object or CDN is added (D-10 "existing route" reading, provisional).
2. **Read-only mount, content-addressed keys.** The API reads `<SOURCE_MEDIA_ROOT>/media/sha256/<64 lowercase hex>`, the
   name being the manifest's sha256 of the item, and never writes to the mount.
3. **`MEDIA_VERIFY`** (PD-114, SC-11D-10). `size`, today's V-1 behaviour, stays the default. `sha256` hashes each
   present approved object in a background thread after start-up; the route answers 503 with `Retry-After: 30` until the
   object is verified and 404 on a mismatch. Production moves to `sha256` only by a D-05 settings change once its cost
   is measured (DI-194).
4. **Withdrawals and retention.** `corpus/public/withdrawals.json` (PD-116) is read by one standard-library parser,
   `app.core.withdrawals`, from a code-relative path; an item is listed by its id or its sha256, and a missing or
   malformed file is refused, never read as empty. A listed item is unservable in every mode, and the CI governance
   check and the rollback planner refuse a manifest that approves one (PD-117; SC-11D-9, SC-11D-20). The bucket keeps
   the objects approved by the current or the previous release's manifest, less the withdrawn (PD-123). The two releases
   are the API's, chosen from the deployment records by the rollback planner's one selection, in which a split (canary)
   record is never a release (DI-198), and each manifest must name its release's recorded corpus_version (SC-11D-29), so
   a removal never reaches the serving release's objects. `scripts/stage_assets.py` prints the bucket writes for D-05
   approval and runs none, and `scripts/check_asset_store.py` checks owner exports of the listing and the bucket policy
   (an object reader role for the API, write for the staging identity alone).
5. **Code-only releases** (PD-120; SC-11D-12, SC-11D-13, SC-11D-22). `tools/package_release.py` bundles the tracked
   files under an allow-list as committed at HEAD, with a CycloneDX 1.5 SBOM, an unsigned in-toto statement (SLSA
   provenance v1) and `SHA256SUMS.txt`. The tag comes from `--tag` or a tag ref; `--check` builds a `ci-<commit>` bundle
   for pull-request CI that is never a release. The licence register check stays a precondition; the media approval
   gate, the curated asset lists and Git LFS hydration go.
6. **No media in images or releases** (PD-119, PD-121, PD-122). The boundary scan's media category fails a build
   context, every layer of an image and a release zip on a media name or on media bytes (MP4, QuickTime, Matroska or
   WebM, AVI, PDF, and a legacy Office file's OLE2 bytes); a release zip also fails on an archive by its name or its
   first bytes (a renamed DOCX, and a binary or ASCII cpio, among them), and is scanned for secrets and personal data.
   Not seen (stated): a renamed
   DOCX inside an image or a build context, an archive inside an image file, an MP4 whose major brand is rewritten to an
   image brand, a `%PDF-` that does not start a line of the first 512 bytes, a binary cpio whose first name is longer
   than 485 bytes (its NUL falls past the first 512 bytes), and the names `.mkv`, `.avi` and `.doc` on
   a file whose bytes are not media (they are no media names; their media bytes are sniffed). The one exception is a
   third-party package file pinned by its exact full in-image path and sha256 (SC-11D-21): the locked `python-docx`
   package's own template,
   `usr/local/lib/python3.13/site-packages/docx/templates/default.docx`.

## Consequences

- New decision items: DI-193 (H9 and Q-20: the bucket's spend and the Phase 11 exit), DI-194 (`MEDIA_VERIFY=sha256` in
  production), DI-195 (the mount's platform behaviour, inferred and unconfirmed), DI-196 (code-only release evidence: a
  real tag push; the statement is unsigned; the passage scan needs the private fingerprint file), DI-197 (the image
  media scans run in a job that is not a required check). DI-198 (P2-12-D-44, main track, built in this slice): split
  records are never read as releases by the rollback planner, PD-123's retention or the synthetic probe.
- The slice's readings and choices are its SC-11D rows, recorded in section 7 of the Phase 11 spec with its PD and DI rows (sections 12.1 and 12.2).
- A withdrawal is one pull request that lists the item and withdraws its approval in the manifest and the licence
  register together (SC-11D-20); the bucket object is then removed by the printed cloud write, after its approval.
- A release carries no media: learners get media only through the route, and a clone hydrates its own MP4 payloads with
  Git LFS.
- A bucket's default convenience bindings (a legacy bucket owner role for the project's owners and editors) fail
  `check_asset_store.py`: write access belongs to the staging identity alone (E14d).

## Alternatives

- A storage client library in the API (direct reads or signed URLs): it needs a new dependency and an egress-guard
  exception (E14), and the mount already serves.
- Media in releases (the v1.0.0 split bundles): contrary to E15 and E16; media reach learners only through the route.
- Hashing every object before the first serve as the default (the design's provisional default, L955-956): its
  per-instance cost on a network mount is unmeasured, so it is built behind `MEDIA_VERIFY=sha256` and stays off until
  measured (SC-11D-10, DI-194).

## Residuals

- AC-11-5 is not claimed. Its evidence needs the first pushed CI runs of the image and bundle scans and a real release
  tag (DI-196); this record describes the mechanism only.
- The D-10 reading awaits the PfO's ratification (DI-149); H9 and Q-20 stay open (DI-193).
- The withdrawals list in governance, the media store and the validator, `MEDIA_VERIFY` and the `/ready` block were
  built after slice 11-B merged. The frontend image's build-commit check needed slice 11-C's frontend build change, so
  it came in a follow-up pull request after 11-C merged. The frontend image's scan in CI, the pull-request bundle check
  (`tools/package_release.py --check`) and the release job's scan of the tag's code zip were kept with it: a recorded
  deviation from the QC-01 order (the Phase 11 spec, sections 12.2 and 13).
- CI's images are not the deployed ones: each has another digest, and the frontend's has the Dockerfile's default
  build arguments apart from the commit. The image scans run in a job that is not a required check (DI-197).
