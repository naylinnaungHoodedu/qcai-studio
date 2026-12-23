"""Build-commit check of the CI-built frontend image (Phase 11 slice 11-D, C9; SC-11D-15, SC-11D-25).

Run: python scripts/check_image_build_sha.py --image-tar frontend-image.tar --commit <40 lowercase hex> [--record PATH]

The frontend image holds the commit it was built from in two forms, both from the build argument GIT_SHA: the image's
GIT_SHA variable, which /health and /ready report, and NEXT_PUBLIC_BUILD_SHA, which `next build` writes into the built
files (the web-vitals samples, /status and /accessibility carry it). The check passes only when:
- the image configuration sets GIT_SHA once, to the commit;
- at least one browser file (app/.next/static/) and one server file (app/.next/server/) hold the commit;
- no file under app/.next/ holds another build id.
A build id is a whole word (letters, digits, "_" and "-") of 40 lowercase hex characters, alone or after "ci-", the form
the web-vitals API accepts. /accessibility shows a dated record that cites the commits it was made on, in the properties
"commit" and "checkout" of --record (default apps/frontend/src/lib/accessibility-audits.ts). Such a citation in a server
file, the value of an object's property of one of these names (after "{" or ","), is no build id and no stamp. The same
commit in any other place of a server file, or anywhere in another built file, is a build id like every other.

The input is the archive that `docker save` writes for one image, the one scripts/scan_boundary.py --image-tar reads in
the same CI job. Its layers are read in the order of manifest.json, as a container sees them: a later layer's file
replaces an earlier one, and a whiteout (.wh.<name>, or .wh..wh..opq for a whole directory) deletes it. A flat
`docker export` tar has no image configuration, so it is refused, as an OCI-only layout is, and as an archive or a layer
with a compression other than gzip is.

Limits (stated): only the image configuration and the files under app/.next/ are read, not node_modules or the base
image; symbolic links are not followed; a wrong id that has not the form above ("unknown", the Dockerfile's default) is
seen as the missing commit, not named; a citation is known by the bytes before it and by its value, not by parsing the
file, so a stale build id that equals a cited commit and is the value of such a property would pass.

Exit 0 when the check passes, 1 on any finding (each printed on stderr), 2 on a usage error or an input that cannot be
read (one line on stderr). It starts no process and makes no network call. Standard library only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import posixpath
import re
import sys
import tarfile
import zlib

REPO_ROOT = Path(__file__).resolve().parents[1]
RECORD = Path("apps/frontend/src/lib/accessibility-audits.ts")
BUILT = "app/.next/"  # apps/frontend/Dockerfile's runner stage: WORKDIR /app, the standalone server and .next/static
BROWSER = BUILT + "static/"
SERVER = BUILT + "server/"
COMMIT = re.compile(r"[0-9a-f]{40}")
WORD = re.compile(rb"[0-9A-Za-z_-]{40,}")
BUILD_ID = re.compile(rb"(?:ci-)?[0-9a-f]{40}")
CITED = re.compile(rb"""[{,]\s*(["']?)(?:commit|checkout)\1\s*:\s*["']\Z""")  # what stands before a citation in an object
WHITEOUT = ".wh."
OPAQUE = ".wh..wh..opq"
Files = dict[str, set[tuple[str, bool]]]  # path: its build ids, each with whether it stands there as a citation
UNREADABLE_INPUT = (OSError, ValueError, KeyError, EOFError, zlib.error, tarfile.TarError)


def build_ids(data: bytes) -> set[tuple[str, bool]]:
    """Each whole word of the bytes that has the form of a build id, with whether it stands there as a citation."""
    return {(word.group().decode("ascii"), CITED.search(data, max(0, word.start() - 80), word.start()) is not None)
            for word in WORD.finditer(data) if BUILD_ID.fullmatch(word.group())}


def recorded_ids(record: Path) -> set[str]:
    """The commits that the accessibility record cites."""
    return {word for word, cited in build_ids(record.read_bytes()) if cited}


def _name(raw: str) -> str:
    """A member name without its leading ./ or /, normalised."""
    return posixpath.normpath("/" + raw).lstrip("/")


def _open(archive: tarfile.TarFile, member: tarfile.TarInfo):
    stream = archive.extractfile(member)
    if stream is None:
        raise ValueError(f"{member.name} is not a file")
    return stream


def _check_read_to_end(archive: tarfile.TarFile, label: str) -> None:
    """tarfile ends a read silently at a member header it cannot parse; the block it stopped at must be an end-of-archive
    (zero) block or the end of the data. The rest is read too: a gzip layer's checksum is checked only at its end."""
    archive.fileobj.seek(archive.offset)
    if archive.fileobj.read(tarfile.BLOCKSIZE).strip(b"\0"):
        raise tarfile.ReadError(f"{label}: a member header cannot be read, so the tar was not read to its end")
    while archive.fileobj.read(1 << 20):
        pass


def _layer_files(files: Files, layer: tarfile.TarFile) -> Files:
    """The build ids of each file under app/.next/ after this layer (files: before it)."""
    added: Files = {}
    for member in layer:
        name = _name(member.name)
        folder, base = posixpath.split(name)
        folders = {name[:at] for at, char in enumerate(name) if char == "/"}  # each is a directory in this layer
        if member.isdir():
            files = {path: ids for path, ids in files.items() if path not in folders | {name}}  # its files below stay
            continue
        if base == OPAQUE:
            gone = folder
        elif base.startswith(WHITEOUT):
            gone = posixpath.join(folder, base[len(WHITEOUT):])
        else:
            gone = name  # this layer's own file or link takes the place of an earlier one
            if name.startswith(BUILT) and (member.isreg() or member.islnk()):
                added[name] = build_ids(_open(layer, member).read())
        files = {path: ids for path, ids in files.items()
                 if gone and path != gone and not path.startswith(gone + "/") and path not in folders}
    return {**files, **added}  # a whiteout deletes files of the layers below, never one of its own layer


def _tar_mode(head: bytes) -> str:
    """The tarfile mode for a tar that starts with these two bytes: gzip or plain, the forms that CI checks. Any other
    compression is refused (exit 2): Python drops a damaged later stream of a bzip2 or xz file without an error."""
    return "r:gz" if head == b"\x1f\x8b" else "r:"


def read_image(path: Path) -> tuple[list[str], Files]:
    """(the configuration's environment entries, the build ids of each file under app/.next/) of a `docker save` archive."""
    with path.open("rb") as raw:
        mode = _tar_mode(raw.read(2))
    with tarfile.open(path, mode) as archive:
        members = {_name(member.name): member for member in archive.getmembers()}
        _check_read_to_end(archive, path.name)
        if "manifest.json" not in members:
            raise ValueError("no manifest.json: the input must be a `docker save` archive")
        manifest = json.load(_open(archive, members["manifest.json"]))
        if not (isinstance(manifest, list) and len(manifest) == 1 and isinstance(manifest[0], dict)
                and isinstance(manifest[0].get("Config"), str) and isinstance(manifest[0].get("Layers"), list)
                and manifest[0]["Layers"] and all(isinstance(layer, str) for layer in manifest[0]["Layers"])):
            raise ValueError("manifest.json is not a `docker save` manifest of one image with its Config and Layers")
        config = json.load(_open(archive, members[_name(manifest[0]["Config"])]))
        settings = config.get("config") if isinstance(config, dict) else None
        environment = settings.get("Env") if isinstance(settings, dict) else None
        if not (isinstance(environment, list) and all(isinstance(entry, str) for entry in environment)):
            raise ValueError("the image configuration has no Env list")
        files: Files = {}
        for name in manifest[0]["Layers"]:
            stream = _open(archive, members[_name(name)])
            mode = _tar_mode(stream.read(2))
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode=mode) as layer:
                files = _layer_files(files, layer)
                _check_read_to_end(layer, name)
    return environment, files


def findings(environment: list[str], files: Files, commit: str, recorded: set[str]) -> list[str]:
    found = []
    stamped = [value for name, _, value in (entry.partition("=") for entry in environment) if name == "GIT_SHA"]
    if stamped != [commit]:
        found.append(f"the image configuration's GIT_SHA is {', '.join(stamped) or 'not set'}, not {commit}")
    for kind, folder in (("browser", BROWSER), ("server", SERVER)):
        if not any((commit, False) in ids for path, ids in files.items() if path.startswith(folder)):
            found.append(f"no {kind} file under {folder} holds {commit}")
    for path, ids in sorted(files.items()):
        cited = recorded if path.startswith(SERVER) else set()
        others = {word for word, citation in ids if word != commit and not (citation and word in cited)}
        found += [f"{path} holds another build id: {other}" for other in sorted(others)]
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--image-tar", type=Path, required=True, metavar="PATH", help="the image: a `docker save` archive")
    parser.add_argument("--commit", required=True, help="the commit the image was built from (40 lowercase hex)")
    parser.add_argument("--record", type=Path, default=REPO_ROOT / RECORD, metavar="PATH",
                        help=f"the accessibility record the image was built with (default: {RECORD.as_posix()})")
    args = parser.parse_args(argv)
    if not COMMIT.fullmatch(args.commit):
        parser.error("--commit must be 40 lowercase hex characters")
    try:
        recorded = recorded_ids(args.record)
        environment, files = read_image(args.image_tar)
    except UNREADABLE_INPUT as exc:
        reason = " ".join(str(exc).split())  # tarfile lists each format it tried on a line of its own
        print(f"image build id error: an input cannot be read ({type(exc).__name__}: {reason})", file=sys.stderr)
        return 2
    found = findings(environment, files, args.commit, recorded)
    for finding in found:
        print(f"image build id: {finding}", file=sys.stderr)
    if found:
        return 1
    holding = sorted(path for path, ids in files.items() if (args.commit, False) in ids)
    citing = sorted(path for path, ids in files.items() if any(citation for _, citation in ids))
    print(f"image build id: {args.commit} in GIT_SHA and in {', '.join(holding)}; no other build id in {len(files)} files "
          f"under {BUILT}; commits the accessibility record cites: in {', '.join(citing) or 'no file'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
