"""Stage the approved videos as content-addressed objects for the media mount (V-1; P2-12-D-14, P2-12-D-15; design E14a).

Run: python scripts/stage_media.py --source DIR [--source DIR ...] --out OUT
         for every approved video item of corpus/public/manifest.json, finds its file by name under the sources (each
         source, then its update_data/), hashes it in full, refuses a sha256 or size that differs from the manifest, and
         copies it to OUT/media/sha256/<lowercase sha256>; an object already there with the right hash is kept
     python scripts/stage_media.py --check DIR
         verifies an existing tree (a staged OUT, or a local download from the bucket) by full sha256: every approved
         video is present with the manifest's size and sha256, and nothing else is in media/sha256/

It never stages V06 or any unapproved or unbound item (the approved set is CorpusRegistry.approved_items of the governed
manifest), never writes into the repository, and makes no cloud call: uploading OUT/media/ to the private bucket is the
owner's cloud write (infra/cloudrun/deployment.md, "Video serving (V-1): the media mount"). A Git LFS pointer is refused:
stage from a hydrated copy (never run git lfs pull in a worktree that another build uses).

Exit: 0 ok; 1 a mismatch, a missing file or an unexpected object; 2 usage.
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
for path in (REPO_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.core.corpus_governance import CorpusRegistry  # noqa: E402
from app.core.manifest_v2 import is_lfs_pointer  # noqa: E402
from app.core.media_store import object_path  # noqa: E402

BLOCK = 8 * 1024 * 1024


def approved_videos(manifest: Path | None = None) -> list:
    settings = Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                        corpus_manifest_path=str(manifest) if manifest else None)
    registry = CorpusRegistry(settings)
    if registry.schema_version != "2.0":
        raise SystemExit("stage_media needs a schema 2.0 manifest")
    return [item for item in registry.approved_items if item.kind == "video" and item.asset_filenames]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def _find(name: str, sources: list[Path]) -> Path | None:
    for source in sources:
        for candidate in (source / name, source / "update_data" / name):
            if candidate.is_file():
                return candidate
        matches = sorted(path for path in source.rglob(name) if path.is_file())
        if matches:
            return matches[0]
    return None


def stage(sources: list[Path], out: Path, manifest: Path | None = None) -> list[str]:
    problems: list[str] = []
    out = out.resolve()
    if out == REPO_ROOT or REPO_ROOT in out.parents:
        return [f"--out {out} is inside the repository; stage outside it (no MP4 bytes in the repository)"]
    for item in approved_videos(manifest):
        name = item.asset_filenames[0]
        found = _find(name, sources)
        if found is None:
            problems.append(f"{item.item_id}: {name} not found under the sources")
            continue
        if is_lfs_pointer(found):
            problems.append(f"{item.item_id}: {found} is a Git LFS pointer; stage from a hydrated copy")
            continue
        size = found.stat().st_size
        if size != item.size_bytes:
            problems.append(f"{item.item_id}: size {size} differs from the manifest {item.size_bytes}")
            continue
        digest = sha256_of(found)
        if digest != item.sha256:
            problems.append(f"{item.item_id}: sha256 differs from the manifest")
            continue
        target = object_path(out, item.sha256)
        if target.is_file() and target.stat().st_size == size and sha256_of(target) == digest:
            print(f"{item.item_id}: already staged ({digest[:12]})")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        shutil.copyfile(found, partial)
        if sha256_of(partial) != digest:
            partial.unlink(missing_ok=True)
            problems.append(f"{item.item_id}: the copy does not hash to the manifest sha256")
            continue
        partial.replace(target)
        print(f"{item.item_id}: staged {digest[:12]} ({size} bytes)")
    return problems


def check(root: Path, manifest: Path | None = None) -> list[str]:
    problems: list[str] = []
    expected = {item.sha256: item for item in approved_videos(manifest)}
    store = root / "media" / "sha256"
    if not store.is_dir():
        return [f"{store} is not a directory"]
    present = {path.name for path in store.iterdir()}
    for name in sorted(present - set(expected)):
        problems.append(f"unexpected object in media/sha256/: {name[:12]} (not an approved video; V06 is never staged)")
    for sha, item in expected.items():
        path = object_path(root, sha)
        if not path.is_file():
            problems.append(f"{item.item_id}: missing")
        elif path.stat().st_size != item.size_bytes:
            problems.append(f"{item.item_id}: size {path.stat().st_size} differs from the manifest {item.size_bytes}")
        elif sha256_of(path) != sha:
            problems.append(f"{item.item_id}: sha256 differs from the manifest")
        else:
            print(f"{item.item_id}: ok ({sha[:12]})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, action="append", default=[], help="a folder holding hydrated video files")
    parser.add_argument("--out", type=Path, help="the staging root; objects go to OUT/media/sha256/<sha256>")
    parser.add_argument("--check", type=Path, help="verify an existing staged tree or bucket download by full sha256")
    parser.add_argument("--manifest", type=Path, help="the corpus manifest (default: the repository's)")
    args = parser.parse_args(argv)
    if bool(args.check) == bool(args.out):
        parser.print_usage(sys.stderr)
        print("give either --source ... --out OUT, or --check DIR", file=sys.stderr)
        return 2
    if args.out and not args.source:
        print("--out needs at least one --source", file=sys.stderr)
        return 2
    problems = check(args.check, args.manifest) if args.check else stage(args.source, args.out, args.manifest)
    if problems:
        print("\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
        return 1
    print("media store tree is complete" if args.check else f"staged every approved video under {args.out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
