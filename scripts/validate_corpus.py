"""Validate the public corpus manifest.

Run: python scripts/validate_corpus.py --check-public-assets   (AC-1-5; task 1.8: every approved item is reviewed)
     python scripts/validate_corpus.py --check-recall-stop     (plan Phase 2 L, spec conflict 29: no approved document
                                                                 under the p1-floor gate outside development)
     python scripts/validate_corpus.py --check-hashes          (AC-2-6: every manifest hash matches disk)
     python scripts/validate_corpus.py --check-transcripts     (Phase 11 E12, AC-11-4: the media-text state file and every
                                                                 transcripts/v2 file; prints "0 transcript files; alignment
                                                                 is not evidenced" when there is none)
     python scripts/validate_corpus.py --check-near-duplicates (AC-2-8; task 2.9: no two bound items are near-duplicates;
                                                                 Phase 11 E13: neither catalogue the servability predicate
                                                                 admits, governed or development, holds two near-duplicate
                                                                 or an unbound video; it builds no store, so what a built
                                                                 store lists is the store tests' to prove)

--check-hashes accepts a Git LFS pointer's oid as the content hash (CI checks out without LFS) and recomputes
each item's span count and span-set digest and the corpus_version. --video-hash size checks a pointer by oid and
size and a hydrated video by size only, for quick in-suite runs; CI runs the full check. A media-store video (V-1,
storage "media-store": never in the repository) is checked against corpus/public/media_provenance.json, the
committed record of its sha256, size and duration, and every repository entry of that file must name its item's
sha256.

Every run reads corpus/public/withdrawals.json first (PD-117): a missing or malformed list fails the run, and
--check-public-assets fails while the manifest approves an item the list names by its id or its sha256.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
for path in (REPO_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import ALL_VIDEO_NAMES, SOURCE_DOCUMENT_NAMES, Settings  # noqa: E402
from app.core.config_package import get_config_package  # noqa: E402
from app.core.corpus_governance import (  # noqa: E402
    CorpusGovernanceError,
    CorpusRegistry,
    current_withdrawals,
    load_license_register,
    p1_floor_recall_stop,
    review_problems,
)

DEFAULT_REGISTER = REPO_ROOT / "corpus" / "license-register.csv"


def check_hashes(registry: CorpusRegistry, root: Path, video_hash: str) -> tuple[list[str], list[str]]:
    """(problems, report lines) for AC-2-6."""
    from app.core.manifest_v2 import ManifestError, file_sha256_and_size, load_media_provenance
    from app.services.content_assembler import DOCUMENT_TITLE_MAP, MODULE_BLUEPRINTS
    from app.services.spans import (
        authored_canonical_bytes,
        authored_sha256,
        build_spans,
        canonical_authored,
        canonical_document,
        check_library_versions,
        make_splitter,
        span_set_digest,
    )

    problems: list[str] = []
    lines: list[str] = []
    if registry.schema_version != "2.0":
        return [f"--check-hashes needs a schema 2.0 manifest (found {registry.schema_version})"], lines
    package = get_config_package(registry.settings)
    check_library_versions(package)
    splitter = make_splitter(package)
    resolver = Settings(source_assets_root=str(root))
    try:
        provenance = load_media_provenance(REPO_ROOT)
    except ManifestError as exc:
        return [f"media provenance: {exc}"], lines
    by_id = {item.item_id: item for item in registry.items}
    for entry in provenance.values():
        if entry["storage"] != "git-lfs":
            continue
        owner = next((item for item in by_id.values() if entry["filename"] in item.asset_filenames), None)
        if owner is None or owner.sha256 != entry["sha256"]:
            problems.append(f"media provenance: {entry['filename']} names a sha256 that is not its manifest item's")
    for item in registry.items:
        if item.storage == "media-store":
            # V-1: never on disk in the repository; the committed provenance is its record (sha256, size, duration).
            entry = provenance.get(item.sha256)
            if entry is None or entry["storage"] != "media-store" or entry["filename"] not in item.asset_filenames:
                problems.append(f"{item.item_id}: media-store item has no media_provenance entry with its sha256")
            elif entry["size_bytes"] != item.size_bytes or float(entry["duration_s"]) != item.media_duration_s:
                problems.append(f"{item.item_id}: size or duration differs from its media_provenance entry")
            lines.append(f"{item.item_id}: ok (media-provenance)" if not any(p.startswith(f"{item.item_id}:") for p in problems)
                         else f"{item.item_id}: MISMATCH (media-provenance)")
            continue
        if item.kind == "authored":
            digest = authored_sha256(MODULE_BLUEPRINTS)
            size = len(authored_canonical_bytes(MODULE_BLUEPRINTS))
            spans = [record.span_id for record in build_spans(canonical_authored(MODULE_BLUEPRINTS, item_version=item.version), splitter)]
            basis = "canonical-json-authored-v1"
        else:
            paths = resolver._resolve_source_assets(list(item.asset_filenames[:1]))
            if not paths:
                problems.append(f"{item.item_id}: {item.asset_filenames[0]} is not on disk")
                continue
            digest, size, basis = file_sha256_and_size(paths[0], video_hash=video_hash if item.kind == "video" else "full")
            if digest is None:  # --video-hash size on a hydrated video: size only
                digest = item.sha256
            spans = None
            if item.kind == "document" and digest == item.sha256:
                # Spans are recomputed only for unchanged content: a damaged file is already a hash mismatch.
                try:
                    canonical = canonical_document(paths[0], item_id=item.item_id, item_version=item.version,
                                                   source_title=DOCUMENT_TITLE_MAP.get(paths[0].name, paths[0].stem))
                    spans = [record.span_id for record in build_spans(canonical, splitter)]
                except Exception as exc:  # a file that matches its hash but cannot be parsed is still a problem
                    problems.append(f"{item.item_id}: cannot be parsed for spans ({type(exc).__name__})")
        if digest != item.sha256:
            problems.append(f"{item.item_id}: sha256 differs from disk ({basis})")
        if size != item.size_bytes:
            problems.append(f"{item.item_id}: size_bytes {item.size_bytes} differs from disk {size} ({basis})")
        if spans is not None and (len(spans) != item.spans_count or span_set_digest(spans) != item.spans_set_sha256):
            problems.append(f"{item.item_id}: span count or span-set digest differs from a fresh build")
        lines.append(f"{item.item_id}: ok ({basis})" if not any(p.startswith(f"{item.item_id}:") for p in problems) else f"{item.item_id}: MISMATCH ({basis})")
    return problems, lines


def check_near_duplicates(registry: CorpusRegistry, root: Path) -> tuple[list[str], list[str]]:
    from app.core.near_duplicates import candidates_from_manifest, near_duplicate_pairs

    package = get_config_package(registry.settings)
    manifest = json.loads(registry.manifest_path.read_text(encoding="utf-8"))
    candidates = candidates_from_manifest(manifest, root, package)
    pairs = near_duplicate_pairs(candidates, package.near_duplicate)
    problems = [f"{pair.a} ~ {pair.b}: {'; '.join(pair.reasons)}" for pair in pairs]
    lines = [f"near-duplicate gate ({package.raw['near_duplicate']['version']}): {len(candidates)} bound public items, {len(pairs)} near-duplicate pair(s)"]
    for label, catalogue_registry in (("governed", registry), ("development", CorpusRegistry(Settings(
            enforce_corpus_governance=False, corpus_manifest_path=str(registry.manifest_path))))):
        names = catalogue_names(catalogue_registry)
        found = catalogue_problems(catalogue_registry, names, package)
        problems.extend(f"catalogue ({label}): {problem}" for problem in found)
        lines.append(f"catalogue invariant ({label}, design E13): {len(names)} servable or lesson-bound video(s), {len(found)} problem(s)")
    return problems, lines


EXAMPLE_TRANSCRIPT = "_example.chapter-transcript.json"


def check_transcripts(registry: CorpusRegistry, transcripts_dir: Path) -> tuple[list[str], list[str]]:
    """Phase 11 design E12 (AC-11-4): the state file matches its code pin and holds exactly one row per approved video;
    every transcripts/v2/<video sha256>.json is named by a row that is not none, has that row's sha256 and passes the
    contract as that row's kind; no other JSON is in transcripts/ (a stem file of the old shape is refused), the example
    excepted. Messages name a rule and an item id, never file text; any other exception while a file is parsed or
    validated is the rule file.unexpected_input (state.unexpected_input for the state file), never a traceback (R75-02)."""
    from app.services.transcript_contract import (
        STATE_UNEXPECTED_INPUT,
        UNEXPECTED_INPUT,
        TranscriptRejected,
        parse_state,
        sha256_hex,
        state_file_path,
        state_problems,
        validate_transcript,
    )
    from app.services.transcripts import approved_videos, transcript_path

    problems: list[str] = []
    lines: list[str] = []
    try:
        rows = parse_state(state_file_path().read_bytes())
    except OSError:
        return ["state file: unreadable"], lines
    except TranscriptRejected as exc:
        return [f"state file: {exc}"], lines
    except Exception:
        return [f"state file: {STATE_UNEXPECTED_INPUT}"], lines
    approved = approved_videos(registry)
    problems.extend(state_problems(rows, approved))
    v2 = transcripts_dir / "v2"
    files = sorted(v2.iterdir()) if v2.is_dir() else []
    for path in sorted(transcripts_dir.rglob("*")) if transcripts_dir.is_dir() else []:
        if path.is_file() and path.parent != v2 and path.suffix.lower() == ".json" and path.name != EXAMPLE_TRANSCRIPT:
            problems.append(f"transcripts: {path.relative_to(transcripts_dir).as_posix()} is not a v2 transcript (refused)")
    for path in files:
        stem = path.name[:-5] if path.name.endswith(".json") else None
        row = rows.get(stem) if stem else None
        if row is None or row.transcript == "none":
            problems.append(f"transcripts: v2/{path.name} is named by no state row")
    for sha, row in sorted(rows.items(), key=lambda pair: pair[1].item_id):
        if row.transcript == "none":
            continue
        path = transcript_path(transcripts_dir, sha)
        if not path.is_file():
            problems.append(f"{row.item_id}: state names a {row.transcript} but v2/{sha}.json is missing")
            continue
        data = path.read_bytes()
        if sha256_hex(data) != row.transcript_sha256:
            problems.append(f"{row.item_id}: v2/{sha}.json differs from its state row's transcript_sha256")
            continue
        try:
            transcript = validate_transcript(data, approved.get(sha))
        except TranscriptRejected as exc:
            problems.append(f"{row.item_id}: {exc}")
            continue
        except Exception:
            problems.append(f"{row.item_id}: {UNEXPECTED_INPUT}")
            continue
        if transcript.kind != row.transcript:
            problems.append(f"{row.item_id}: the file is a {transcript.kind}, the state row says {row.transcript}")
    checked = sum(1 for row in rows.values() if row.transcript != "none")
    lines.append(f"media-text state: {len(rows)} row(s) for {len(approved)} approved video(s); pin and rows checked")
    lines.append("0 transcript files; alignment is not evidenced" if not files and not checked
                 else f"{len(files)} transcript file(s), {checked} named by the state file")
    return problems, lines


def catalogue_names(registry: CorpusRegistry) -> list[str]:
    """Every video a build with this registry could list, serve or bind (any asset source): the application's videos the
    registry may serve (is_servable_asset), then the lessons' primary and companion videos it may serve, each once."""
    from app.services.content_assembler import MODULE_BLUEPRINTS, _module_lessons

    bound = [name for blueprint in MODULE_BLUEPRINTS for lesson in _module_lessons(blueprint)
             for name in [lesson.get("video_file"), *lesson.get("companion_video_files", [])] if name]
    return [name for name in dict.fromkeys([*ALL_VIDEO_NAMES, *bound]) if registry.is_servable_asset(name)]


def catalogue_problems(registry: CorpusRegistry, names: list[str], package) -> list[str]:
    from app.core.near_duplicates import catalogue_candidates, catalogue_duplicates, unbound_item_ids

    return catalogue_duplicates(catalogue_candidates(names, registry, registry.settings), package.near_duplicate,
                                unbound_item_ids(registry, names))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--check-public-assets",
        action="store_true",
        help="Require every approved asset to have a reviewed license-register row (AC-1-5; task 1.8).",
    )
    parser.add_argument("--check-hashes", action="store_true", help="every manifest hash matches disk (AC-2-6)")
    parser.add_argument("--check-transcripts", action="store_true",
                        help="the media-text state file and the v2 transcripts (Phase 11 design E12, AC-11-4)")
    parser.add_argument("--check-near-duplicates", action="store_true",
                        help="the fingerprint gate (AC-2-8, task 2.9) and the catalogue invariant (Phase 11 design E13, AC-11-4)")
    parser.add_argument(
        "--check-recall-stop",
        action="store_true",
        help="plan Phase 2 L stop (spec conflict 29): no approved document under the p1-floor gate outside development",
    )
    parser.add_argument("--video-hash", choices=("full", "size"), default="full")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="where the assets are (the root, then update_data/)")
    parser.add_argument("--register", type=Path, default=DEFAULT_REGISTER, help="the license register CSV")
    args = parser.parse_args(argv)
    settings = Settings(environment="production", enforce_corpus_governance=True)
    try:
        current_withdrawals()
    except CorpusGovernanceError as exc:
        print(f"Cannot check the corpus without its withdrawals list (PD-117): {exc}", file=sys.stderr)
        return 1
    try:
        registry = CorpusRegistry(settings)
    except CorpusGovernanceError as exc:
        print(f"Corpus manifest is invalid: {exc}", file=sys.stderr)
        return 1
    failed = False
    # Phase 7 (spec 5.4): the Content Owner's optional source metadata is complete per item and well-formed.
    from app.core.manifest_v2 import source_metadata_problems

    metadata = source_metadata_problems(json.loads(registry.manifest_path.read_text(encoding="utf-8"))) if registry.manifest_path else []
    if metadata:
        failed = True
        print("Source metadata is malformed (Phase 7 spec 5.4):\n" + "\n".join(f"- {problem}" for problem in metadata), file=sys.stderr)
    if args.check_public_assets:
        # The served catalogue is the manifest (Decision P1-D-07, D-31): an empty one is valid and serves nothing.
        problems = review_problems(registry, load_license_register(args.register), [*SOURCE_DOCUMENT_NAMES, *ALL_VIDEO_NAMES])
        if problems:
            print("Public corpus is not ready to serve:\n" + "\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
            return 1
        approved = sorted({name for item in registry.approved_items for name in item.asset_filenames})
        withheld = len({*SOURCE_DOCUMENT_NAMES, *ALL_VIDEO_NAMES} - set(approved))
        print(f"Approved for public service: {len(approved)} asset(s); withheld: {withheld} of the application's source assets")
    if args.check_hashes:
        problems, lines = check_hashes(registry, args.root.resolve(), args.video_hash)
        for line in lines:
            print(line)
        if problems:
            failed = True
            print("Manifest hashes do not match disk (AC-2-6):\n" + "\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
        else:
            print(f"Every manifest hash matches disk (AC-2-6): {len(registry.items)} items, {registry.corpus_version}")
    if args.check_near_duplicates:
        problems, lines = check_near_duplicates(registry, args.root.resolve())
        for line in lines:
            print(line)
        if problems:
            failed = True
            print("Near-duplicate bound items (task 2.9):\n" + "\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
    if args.check_transcripts:
        problems, lines = check_transcripts(registry, args.root.resolve() / "transcripts")
        for line in lines:
            print(line)
        if problems:
            failed = True
            print("Transcripts are not valid (Phase 11 E12):\n" + "\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
    if args.check_recall_stop:
        # Approving a document while the gate outside development is p1-floor lowers recall@5 (spec conflict 29).
        # The gate is the one these settings resolve (RETRIEVAL_GATE, else the production default p1-floor); the
        # owner override is reported, never silent. Governed start-up applies the same rule.
        stopped = p1_floor_recall_stop(registry, settings)
        if stopped and not settings.allow_p1_floor_with_documents:
            failed = True
            print(
                f"Recall stop (Phase 2 spec conflict 29): {len(stopped)} approved document item(s) under the p1-floor gate, "
                f"for example {stopped[0]}; switch RETRIEVAL_GATE under D-05 or recalibrate first",
                file=sys.stderr,
            )
        elif stopped:
            print(f"warning: recall stop overridden (ALLOW_P1_FLOOR_WITH_DOCUMENTS) for {len(stopped)} document item(s)", file=sys.stderr)
        else:
            print(f"Recall stop (spec conflict 29) clear: gate {settings.retrieval_gate}, no approved document under p1-floor")
    print(f"Validated corpus manifest at {registry.manifest_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
