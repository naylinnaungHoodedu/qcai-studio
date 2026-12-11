"""Build the code-only release bundle (Phase 11 slice 11-D; design E15, E16; PD-119, PD-120; SC-11D-12, SC-11D-13,
SC-11D-22). Code only: media are never released (approved videos are served from the private media store, design E14).

Run: python tools/package_release.py [--tag vX.Y.Z] [--out DIR]
         a release: the tag comes from --tag, else from a tag ref (GITHUB_REF_TYPE=tag and GITHUB_REF_NAME), else the
         build is refused; a branch ref and a tag that is not vX.Y.Z are refused, and an existing tag must name HEAD
     python tools/package_release.py --check --commit <40 hex> [--out DIR]
         PR CI: the same bundle, named ci-<commit> and never a release; --commit must be the checkout's HEAD

The bundle is every file `git ls-files -z` lists under the allow-list (ALLOW_PREFIXES and ALLOW_FILES: PD-120, with
SC-11D-12's corpus/public/ and transcripts/ so every COPY source of both Dockerfiles ships, and SC-11D-22's evaluation/,
seeds/ and the ignore and compose files), less the boundary policy's exclusions (_excluded: a secret-like name is never
opened; private-plane and licensed paths) and build leftovers. Each file is packaged with its bytes at HEAD, so the
provenance statement's commit is exactly what ships; an untracked or ignored file is never packaged, whatever the
working tree holds. The register precondition, the boundary policy and the scanner are read from the checkout, so a
checkout with any staged or unstaged change to a tracked file (git status, untracked files aside; a rename once, by its
new path, whichever column reports it), or with a tracked file marked assume-unchanged or skip-worktree (git ls-files
-v; git status cannot show its edits), is refused before anything runs: what is checked is then what ships. A sparse
checkout marks every path it leaves out skip-worktree, so it is refused (`git sparse-checkout disable` ends it); the
refusal names that command for a skip-worktree mark and `git update-index --no-assume-unchanged` for an assume-unchanged
one. A media or archive file under the allow-list, by name or by its first bytes (scan_boundary's PD-119 rules), refuses
the build before anything is written. Every repository import of a bundled Python file (app., a top-level repository
package such as evaluation. or scripts., a sibling module) must resolve inside the bundle, and every other top-level
path a bundled module names from the repository root must be in OUTSIDE_PATHS with its reason.

Outputs, under --out (default dist/release/): qcai-studio-<tag>-code.zip; qcai-studio-<tag>-code.cdx.json (CycloneDX
1.5, one file component per member with its SHA-256); qcai-studio-<tag>-provenance.intoto.json (an in-toto Statement v1
with an SLSA provenance v1 predicate whose subject is the zip, unsigned: the predicate's extension says so);
RELEASE_NOTES_<tag>.md; SHA256SUMS.txt over the other four. The zip is scanned with scripts/scan_boundary.py
--release-zip (boundary, media and PD-121 content scans); a finding removes it and nothing else is written.
Precondition: scripts/validate_corpus.py --check-public-assets (SC-11D-13: the manifest and the licence register agree).
There is no media approval gate, no Git LFS hydration and no curated asset list. A bare import of a name that a
tracked module outside the bundle has, or of a directory that holds one (a PEP 420 namespace package), reached through
a sys.path insert, which does not ship that module, is refused, unless the name is a standard-library module's. Limits (stated): a repository path built from a variable, os.path or a
string outside a `<root> / "..."` chain, a root variable bound inside a function of another module, and an import made
with importlib, are not followed.

Exit: 0 built; 1 refused; 2 usage.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
import zipfile

TOOLS_ROOT = Path(__file__).resolve().parents[1]  # the checkout this packager, its scanner and its validator come from
REPO_ROOT = TOOLS_ROOT  # the repository packaged (tests point it at a temporary git repository)
PRODUCT = "qcai-studio"

# PD-120 (SC-11D-12, SC-11D-22): tracked files under these prefixes, and these files, are the bundle.
ALLOW_PREFIXES = ("apps/", "scripts/", "tools/", "docs/", "infra/", "evaluation/", "seeds/", "corpus/public/", "transcripts/")
ALLOW_FILES = frozenset({"corpus/license-register.csv", "README.md", "LICENSE", ".dockerignore", ".gcloudignore", "docker-compose.yml"})
BUILD_LEFTOVERS = frozenset({"node_modules", ".next", "__pycache__", ".pytest_cache", "dist"})
# Top-level repository paths that bundled modules name but the bundle does not ship (PD-120), each with its reason.
OUTSIDE_PATHS = {
    ".github": "CI workflow and repository settings, read by tests that pin them in a checkout; not part of a code release",
    ".gitattributes": "repository line-ending and LFS attributes, read by tests in a checkout",
    ".git": "the checkout's git folder, tested only to tell a checkout from an archive",
    "CODEOWNERS": "a repository settings path a test checks, in a checkout",
    "corpus/private": "the private plane, never packaged; tests name its README, the one public exception, by path",
    "deploy": "deployment records (deploy/records), read by the plan-only rollback planner in a checkout; a release holds none",
    "dist": "the packager's own output folder",
    "gold.jsonl": "a gold-label export target inside the checkout that its test asserts is refused",
    "hydrate-assets.sh": "the Git LFS hydration script of a clone; releases carry no media and no LFS payloads",
    "ledger-export.jsonl": "a test-local output name asserted absent from the checkout",
    "ledger-export-review3.jsonl": "a test-local output name asserted absent from the checkout",
    "lqs": "the ULQS research package, read by its tests in a checkout; outside the PD-120 list",
    "proposals.jsonl": "a test-local output name asserted absent from the checkout",
    "staged-media": "a path the media stager must refuse (inside the repository), named by its test",
}
RELEASE_TAG = re.compile(r"v\d+\.\d+\.\d+")
COMMIT = re.compile(r"[0-9a-f]{40}")
ZIP_DATE = (1980, 1, 1, 0, 0, 0)
BLOB_MODES = {"100644": 0o644, "100755": 0o755}


class PackagingRefused(RuntimeError):
    """The bundle is refused (exit 1)."""


def _boundary():
    """The boundary policy of configuration package v1, the one scripts/scan_boundary.py applies (task 2.8)."""
    api_root = TOOLS_ROOT / "apps" / "api"
    if str(api_root) not in sys.path:
        sys.path.insert(0, str(api_root))
    from app.core.config import Settings
    from app.core.config_package import get_config_package

    return get_config_package(Settings()).boundary


def _excluded(relative_path: Path, boundary, root: Path | None = None) -> bool:
    """Never packaged: a private-plane path, a licensed volume or a secret-like name (never opened). The same
    policy as the boundary scan, so a workstation that holds local env files cannot package them (task 2.8)."""
    from app.core.data_planes import is_licensed_volume_path, is_private_plane_path, is_secret_like_name

    rel = relative_path.as_posix()
    root = REPO_ROOT if root is None else root
    return (
        is_secret_like_name(rel, boundary)
        or is_private_plane_path(rel, root, boundary)
        or is_licensed_volume_path(rel, root, boundary)
    )


def _git(root: Path, *arguments: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", *arguments], cwd=root, input=data, capture_output=True, check=True).stdout


def tracked_files(root: Path | None = None) -> list[str]:
    """Every path git tracks, from `git ls-files -z`: never a walk of the working tree (untracked and ignored files
    are not listed)."""
    root = REPO_ROOT if root is None else root
    return sorted(path for path in _git(root, "ls-files", "-z").decode("utf-8").split("\0") if path)


def uncommitted_changes(root: Path) -> list[str]:
    """Each tracked path with a staged or unstaged change (git status, untracked files aside): a rename or a copy once, by
    its new path, whichever column reports it (an intent-to-add rename is reported in the worktree column)."""
    entries = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no").decode("utf-8").split("\0")
    changed, index = [], 0
    while index < len(entries):
        entry, index = entries[index], index + 1
        if len(entry) > 3:
            changed.append(entry[3:])
            if "R" in entry[:2] or "C" in entry[:2]:
                index += 1  # a rename's or copy's source path follows as its own entry
    return changed


def hidden_marks(root: Path) -> list[tuple[str, str]]:
    """(tag, path) of each tracked path marked assume-unchanged or skip-worktree (git ls-files -v: a lowercase tag is
    assume-unchanged, S or s skip-worktree, s both): git status never lists its edits, so the checks could read a file
    that is not HEAD's."""
    records = _git(root, "ls-files", "-v", "-z").decode("utf-8").split("\0")
    return [(record[0], record[2:]) for record in records
            if len(record) > 2 and (record[0].islower() or record[0] == "S")]


def hidden_paths(root: Path) -> list[str]:
    """Each tracked path marked assume-unchanged or skip-worktree (hidden_marks)."""
    return [path for _tag, path in hidden_marks(root)]


def assert_clean_checkout(root: Path) -> None:
    """Refuse a checkout with a staged or unstaged change to a tracked file, or a tracked file whose edits git status cannot
    show: the precondition, the boundary policy and the scanner come from the checkout and the bytes from HEAD, so they
    must be the same (untracked files never ship)."""
    changed = uncommitted_changes(root)
    if changed:
        raise PackagingRefused(f"the checkout has uncommitted changes to {len(changed)} tracked path(s), for example "
                               f"{changed[0]}; commit or discard them before packaging")
    hidden = hidden_marks(root)
    if hidden:
        # A sparse checkout marks every path it leaves out skip-worktree, and clearing one mark leaves that file missing
        # (an uncommitted change); `git sparse-checkout disable` restores the files and clears every skip-worktree mark.
        steps = []
        if any(tag in "Ss" for tag, _path in hidden):
            steps.append("run git sparse-checkout disable (a sparse checkout, or any skip-worktree mark, is refused)")
        if any(tag.islower() for tag, _path in hidden):
            steps.append("clear the assume-unchanged marks (git update-index --no-assume-unchanged)")
        raise PackagingRefused(f"the checkout marks {len(hidden)} tracked path(s) assume-unchanged or skip-worktree, for "
                               f"example {hidden[0][1]}: git status cannot show their edits; {' and '.join(steps)} "
                               "before packaging")


def is_allowed(rel: str) -> bool:
    """A file under the PD-120 allow-list."""
    return rel in ALLOW_FILES or rel.startswith(ALLOW_PREFIXES)


def _leftover(rel: str) -> bool:
    parts = rel.split("/")
    return (any(part in BUILD_LEFTOVERS for part in parts) or parts[-1].startswith("qcai_dev.db")
            or tuple(parts[:2]) in {("corpus", "private"), ("lqs", "private")}
            or (tuple(parts[:3]) == ("docs", "thesis", "ethics") and "private" in parts)
            or parts[-1].endswith((".private.json", ".private.jsonl")))


def bundle_paths(tracked: list[str], boundary, root: Path | None = None) -> list[str]:
    """The tracked files the bundle ships: allow-listed, not a build leftover, not excluded by the boundary policy."""
    return [rel for rel in tracked if is_allowed(rel) and not _leftover(rel) and not _excluded(Path(rel), boundary, root)]


def committed_blobs(root: Path, paths: list[str]) -> dict[str, tuple[int, bytes]]:
    """(file mode, bytes) of each path at HEAD. A path not committed, a link or a submodule refuses the build."""
    entries = {}
    for record in _git(root, "ls-tree", "-r", "-z", "--full-tree", "HEAD").decode("utf-8").split("\0"):
        if record:
            meta, path = record.split("\t", 1)
            mode, kind, object_id = meta.split()
            entries[path] = (mode, kind, object_id)
    request = []
    for path in paths:
        entry = entries.get(path)
        if entry is None:
            raise PackagingRefused(f"{path} is tracked but not committed at HEAD; commit it before packaging")
        if entry[0] not in BLOB_MODES:
            raise PackagingRefused(f"{path} is a link or a submodule (mode {entry[0]}); the bundle holds files only")
        request.append(entry[2])
    output = _git(root, "cat-file", "--batch", data="".join(f"{object_id}\n" for object_id in request).encode("ascii"))
    blobs, offset = {}, 0
    for path in paths:
        end = output.index(b"\n", offset)
        _, kind, size = output[offset:end].split()
        if kind != b"blob":
            raise PackagingRefused(f"{path} is not a blob at HEAD")
        start = end + 1
        blobs[path] = (BLOB_MODES[entries[path][0]], output[start:start + int(size)])
        offset = start + int(size) + 1
    return blobs


def _scanner():
    spec = importlib.util.spec_from_file_location("package_release_scan_boundary", TOOLS_ROOT / "scripts" / "scan_boundary.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def media_refusals(blobs: dict[str, tuple[int, bytes]]) -> list[str]:
    """PD-119: a member named as media or an archive, or whose first bytes are media's (MP4, QuickTime, Matroska or WebM,
    AVI, PDF or a legacy Office file's OLE2 bytes) or an archive's (a renamed DOCX, and a binary or ASCII cpio, among
    them), as the scanner reads a release zip."""
    scanner = _scanner()
    return sorted(rel for rel, (_, data) in blobs.items()
                  if scanner.is_media_name(rel, archives=True) or scanner.media_kind(data[:scanner.SNIFF_BYTES])
                  or scanner.is_archive_content(data[:scanner.SNIFF_BYTES]))


def _parent(path: str | None) -> str | None:
    if path is None or path == "":
        return None
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _join(base: str, part: str) -> str:
    part = part.strip("/")
    return f"{base}/{part}" if base else part


def _path_of(node: ast.AST, rel: str, known: dict[str, str]) -> str | None:
    """The repository-relative path an expression names ("" is the root), or None when it cannot be read."""
    if isinstance(node, ast.Name):
        return known.get(node.id)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "Path" and len(node.args) == 1 and isinstance(node.args[0], ast.Name) \
                and node.args[0].id == "__file__":
            return rel
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"resolve", "absolute"} and not node.args:
            return _path_of(node.func.value, rel, known)
        return None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return _parent(_path_of(node.value, rel, known))
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents" \
            and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int):
        path = _path_of(node.value.value, rel, known)
        for _ in range(node.slice.value + 1):
            path = _parent(path)
        return path
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant) \
            and isinstance(node.right.value, str):
        base = _path_of(node.left, rel, known)
        return None if base is None else _join(base, node.right.value)
    return None


def _named_path_allowed(path: str) -> bool:
    if path == "" or is_allowed(path) or any(prefix.startswith(path + "/") or prefix == path + "/" for prefix in ALLOW_PREFIXES):
        return True
    return any(path == name or path.startswith(name + "/") for name in OUTSIDE_PATHS)


def root_variables(rel: str, tree: ast.AST, seed: dict[str, str] | None = None) -> dict[str, str]:
    """Names bound to a repository path: Path(__file__) and its parents, paths built from them with `/`, and (seed) the
    ones a module imports from another repository module."""
    known: dict[str, str] = dict(seed or {})
    assignments = [node for node in ast.walk(tree) if isinstance(node, ast.Assign) and len(node.targets) == 1
                   and isinstance(node.targets[0], ast.Name)]
    changed = True
    while changed:
        changed = False
        for node in assignments:
            name = node.targets[0].id
            if name not in known:
                path = _path_of(node.value, rel, known)
                if path is not None:
                    known[name] = path
                    changed = True
    return known


def outside_path_problems(rel: str, tree: ast.AST, known: dict[str, str] | None = None) -> list[str]:
    """Each `<root> / "..."` chain a module builds from the repository root that names a path outside the bundle and
    outside OUTSIDE_PATHS (known: root_variables, with the root variables the module imports)."""
    known = root_variables(rel, tree) if known is None else known
    chains = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            chains.add(id(node.left))
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and id(node) not in chains:
            current = node  # the outermost link of a `/` chain: its longest constant prefix is the path named
            while isinstance(current, ast.BinOp) and _path_of(current, rel, known) is None:
                current = current.left
            path = _path_of(current, rel, known) if isinstance(current, ast.BinOp) else None
            if path is not None and not _named_path_allowed(path):
                problems.append(f"{rel}:{node.lineno}: names {path!r}, outside the bundle and not in OUTSIDE_PATHS")
    return problems


def import_problems(blobs: dict[str, tuple[int, bytes]], tracked: list[str]) -> list[str]:
    """Every repository import of a bundled Python file must resolve inside the bundle (PD-120), and every repository
    path it names must be bundled or pinned (outside_path_problems)."""
    bundled = set(blobs)
    bundled_dirs = {path.rsplit("/", index)[0] for path in bundled for index in range(1, path.count("/") + 1)}
    tracked_dirs = {path.rsplit("/", index)[0] for path in tracked for index in range(1, path.count("/") + 1)}
    tracked_set = set(tracked)
    top_level = {path.split("/")[0] for path in tracked if "/" in path} | {path[:-3] for path in tracked if "/" not in path and path.endswith(".py")}
    outside_modules: dict[str, str] = {}  # a bare module name -> the tracked file outside the bundle that has it
    for path in sorted(tracked_set - bundled):
        if path.endswith(".py"):
            parts = path[:-3].split("/")
            name = parts[-2] if parts[-1] == "__init__" and len(parts) > 1 else parts[-1]
            # Each directory that holds it is a name too: a bare import reaches a PEP 420 namespace package by it.
            for candidate in (name, *parts[:-1]):
                if candidate not in sys.stdlib_module_names:
                    outside_modules.setdefault(candidate, path)

    def base_of(module: str, directory: str) -> str | None:
        first = module.split(".")[0]
        if first == "app":
            return "apps/api/"
        if directory and (f"{directory}/{first}.py" in tracked_set or f"{directory}/{first}" in tracked_dirs):
            return f"{directory}/"
        if first in top_level:
            return ""
        return None

    def resolves(stem: str) -> bool:
        return f"{stem}.py" in bundled or f"{stem}/__init__.py" in bundled or stem in bundled_dirs

    problems, trees = [], {}
    for rel, (_, data) in sorted(blobs.items()):
        if rel.endswith(".py"):
            try:
                trees[rel] = ast.parse(data, filename=rel)
            except (SyntaxError, ValueError):
                problems.append(f"{rel}: not valid Python")
    cache: dict[str, dict[str, str]] = {}

    def known_of(rel: str, stack: tuple[str, ...] = ()) -> dict[str, str]:
        """rel's root variables, with those it imports from bundled repository modules (followed, cycles cut)."""
        if rel in cache or rel in stack:
            return cache.get(rel, {})
        directory = rel.rsplit("/", 1)[0] if "/" in rel else ""
        seed = {}
        for node in ast.walk(trees[rel]):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                base = base_of(node.module, directory)
                stem = None if base is None else base + node.module.replace(".", "/")
                target = next((name for name in (f"{stem}.py", f"{stem}/__init__.py") if stem and name in trees), None)
                if target is not None:
                    imported = known_of(target, (*stack, rel))
                    seed.update({alias.asname or alias.name: imported[alias.name] for alias in node.names if alias.name in imported})
        cache[rel] = root_variables(rel, trees[rel], seed)
        return cache[rel]

    for rel, tree in sorted(trees.items()):
        directory = rel.rsplit("/", 1)[0] if "/" in rel else ""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                base = base_of(module, directory)
                if base is None and module.split(".")[0] in outside_modules:
                    problems.append(f"{rel}:{node.lineno}: import {module} names {outside_modules[module.split('.')[0]]}, "
                                    "a tracked module outside the bundle")
                elif base is not None and not resolves(base + module.replace(".", "/")):
                    problems.append(f"{rel}:{node.lineno}: import {module} does not resolve inside the bundle")
        problems += outside_path_problems(rel, tree, known_of(rel))
    return problems


def _scan_bundles(bundles: list[Path], report: Path) -> None:
    """Boundary-scan the built bundles (task 2.8: scans of releases; PD-121 content scans); any finding removes them."""
    completed = subprocess.run(
        [sys.executable, "scripts/scan_boundary.py", *[arg for bundle in bundles for arg in ("--release-zip", str(bundle))],
         "--report", str(report)],
        cwd=TOOLS_ROOT,
        check=False,
    )
    if completed.returncode != 0:
        for bundle in bundles:
            bundle.unlink(missing_ok=True)
        raise RuntimeError(f"The release bundles failed the boundary scan; see {report}. They were removed.")


def _assert_public_register() -> None:
    """SC-11D-13: the corpus manifest and the licence register agree (scripts/validate_corpus.py --check-public-assets).
    There is no media approval gate: a code-only bundle ships no media."""
    completed = subprocess.run([sys.executable, "scripts/validate_corpus.py", "--check-public-assets"], cwd=TOOLS_ROOT, check=False)
    if completed.returncode != 0:
        raise PackagingRefused("scripts/validate_corpus.py --check-public-assets failed: the manifest and the register disagree")


def release_tag(tag: str | None, environ) -> str:
    """vX.Y.Z from --tag or from a tag ref (GITHUB_REF_TYPE=tag); a branch ref or another form is refused."""
    ref_tag = environ.get("GITHUB_REF_NAME", "") if environ.get("GITHUB_REF_TYPE") == "tag" else None
    if tag is not None and ref_tag is not None and tag != ref_tag:
        raise PackagingRefused(f"--tag {tag!r} is not the tag ref {ref_tag!r}")
    tag = tag if tag is not None else ref_tag
    if tag is None:
        raise PackagingRefused("no release tag: give --tag vX.Y.Z or build from a tag ref (a branch ref is never a release)")
    if not RELEASE_TAG.fullmatch(tag):
        raise PackagingRefused(f"{tag!r} is not a release tag of the form vX.Y.Z")
    return tag


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_zip(path: Path, blobs: dict[str, tuple[int, bytes]]) -> None:
    """One zip, members sorted, with a fixed date and Unix as every member's creating system (zipfile writes 0 on Windows
    and 3 elsewhere), at zlib's default deflate level: the same commit gives the same bytes on any platform with the same
    zlib."""
    with zipfile.ZipFile(path, "w", allowZip64=True) as archive:
        for rel in sorted(blobs):
            mode, data = blobs[rel]
            info = zipfile.ZipInfo(rel, date_time=ZIP_DATE)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, data)


def sbom(tag: str, members: dict[str, str], zip_sha256: str) -> dict:
    """CycloneDX 1.5: the release as the metadata component, one file component per member with its SHA-256."""
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'urn:{PRODUCT}:{tag}:{zip_sha256}')}",
        "version": 1,
        "metadata": {"component": {"type": "application", "bom-ref": f"{PRODUCT}@{tag}", "name": PRODUCT, "version": tag}},
        "components": [{"type": "file", "bom-ref": f"file:{rel}", "name": rel, "hashes": [{"alg": "SHA-256", "content": sha}]}
                       for rel, sha in sorted(members.items())],
    }


def statement(zip_name: str, zip_sha256: str, tag: str, commit: str, check: bool, environ) -> dict:
    """An in-toto Statement v1 with an SLSA provenance v1 predicate; unsigned (PD-120), as its extension says."""
    builder = "github-actions" if environ.get("GITHUB_ACTIONS") == "true" else "local"
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": zip_name, "digest": {"sha256": zip_sha256}}],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": f"urn:{PRODUCT}:package-release:v1",
                "externalParameters": {"tag": tag, "mode": "check" if check else "release"},
                "resolvedDependencies": [{"name": "source", "digest": {"gitCommit": commit}}],
            },
            "runDetails": {"builder": {"id": f"urn:{PRODUCT}:builder:{builder}"}},
            "extension": {"unsigned": True, "note": "no signature: verify the zip against SHA256SUMS.txt and the source commit"},
        },
    }


def scan_sentence(report: dict) -> str:
    """The notes' boundary-scan sentence, from the scan report: the scans that ran, and the licensed-passage scan as "not
    run" unless the report says it passed (it needs the private fingerprint file, DI-196; the packager supplies none)."""
    passage = ("licensed-passage scan: passed" if report.get("passage_scan_result") == "pass"
               else "licensed-passage scan: not run (needs the private fingerprint file; DI-196)")
    return ("The bundle passed the boundary scan (private-plane and licensed-volume paths, media, secrets and personal data) "
            f"before these notes were written; {passage}. Private evaluation material is excluded.")


def release_notes(tag: str, commit: str, names: dict[str, str], check: bool, scan: dict) -> str:
    kind = f"This is a CI check bundle ({tag}), never a release.\n\n" if check else ""
    return f"""# QC+AI Studio Release {tag}

Code only; media are not released.

{kind}## Assets

- `{names['zip']}`: the repository's tracked code, tooling, documentation, corpus manifest, licence register and transcripts under the release allow-list, as committed at `{commit}`; no video, document or archive
- `{names['sbom']}`: CycloneDX 1.5 software bill of materials, one file component per member with its SHA-256
- `{names['statement']}`: in-toto Statement v1 with an SLSA provenance v1 predicate whose subject is the zip; unsigned
- `SHA256SUMS.txt`: SHA-256 checksums of the files above and these notes

## Verifying

1. Check every file against `SHA256SUMS.txt` (for example `sha256sum -c SHA256SUMS.txt`).
2. The provenance statement's subject digest is the zip's SHA-256, and its source commit is `{commit}`.

## Trust and transparency

- Seeded demo activity in project, builder, and arena surfaces is explicitly labeled and derived from fictional audit personas documented on `/audit-fixtures`.
- {scan_sentence(scan)}
- Approved videos are served from the private media store and are never part of a release.
"""


def build(root: Path, out: Path, tag: str, *, commit: str | None = None, check: bool = False, environ=None) -> list[Path]:
    """Build the bundle of root's HEAD under out; returns the five outputs. Raises PackagingRefused or RuntimeError."""
    environ = os.environ if environ is None else environ
    assert_clean_checkout(root)
    head = _git(root, "rev-parse", "HEAD").decode("ascii").strip()
    if commit is not None and commit != head:
        raise PackagingRefused("--commit is not the checkout's HEAD")
    if not check:
        tagged = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}"], cwd=root,
                                capture_output=True, text=True, check=False).stdout.strip()
        if tagged and tagged != head:
            raise PackagingRefused(f"the tag {tag} names another commit than HEAD")
    tracked = tracked_files(root)
    blobs = committed_blobs(root, bundle_paths(tracked, _boundary(), root))
    media = media_refusals(blobs)
    if media:
        raise PackagingRefused(f"{len(media)} tracked media or archive file(s) under the allow-list (PD-119), for example "
                               f"{media[0]}; nothing was written")
    problems = import_problems(blobs, tracked)
    if problems:
        raise PackagingRefused(f"{len(problems)} import or path problem(s): " + "; ".join(problems[:20]))
    names = {"zip": f"{PRODUCT}-{tag}-code.zip", "sbom": f"{PRODUCT}-{tag}-code.cdx.json",
             "statement": f"{PRODUCT}-{tag}-provenance.intoto.json", "notes": f"RELEASE_NOTES_{tag}.md", "sums": "SHA256SUMS.txt"}
    out.mkdir(parents=True, exist_ok=True)
    for name in [*names.values(), "boundary-scan.json"]:
        (out / name).unlink(missing_ok=True)
    archive = out / names["zip"]
    write_zip(archive, blobs)
    _scan_bundles([archive], out / "boundary-scan.json")
    scan = json.loads((out / "boundary-scan.json").read_text(encoding="utf-8"))
    zip_sha256 = _sha256(archive.read_bytes())
    members = {rel: _sha256(data) for rel, (_, data) in blobs.items()}
    (out / names["sbom"]).write_text(json.dumps(sbom(tag, members, zip_sha256), indent=2) + "\n", encoding="utf-8")
    (out / names["statement"]).write_text(
        json.dumps(statement(names["zip"], zip_sha256, tag, head, check, environ), indent=2) + "\n", encoding="utf-8")
    (out / names["notes"]).write_text(release_notes(tag, head, names, check, scan), encoding="utf-8")
    covered = [out / names[key] for key in ("zip", "sbom", "statement", "notes")]
    (out / names["sums"]).write_text("".join(f"{_sha256(path.read_bytes())}  {path.name}\n" for path in covered), encoding="utf-8")
    return [*covered, out / names["sums"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", help="the release tag vX.Y.Z (default: the tag ref)")
    parser.add_argument("--check", action="store_true", help="PR CI: build a ci-<commit> bundle, never a release")
    parser.add_argument("--commit", help="with --check: the checkout's HEAD commit (40 hex)")
    parser.add_argument("--out", type=Path, help="the output folder (default: dist/release/)")
    args = parser.parse_args(argv)
    if args.check and args.tag is not None or not args.check and args.commit is not None:
        print("package_release: --check takes --commit and no --tag; a release takes no --commit", file=sys.stderr)
        return 2
    root = REPO_ROOT
    default_out = root / "dist" / "release"
    out = args.out or default_out
    try:
        if args.check:
            if not COMMIT.fullmatch(args.commit or ""):
                raise PackagingRefused("--check needs --commit <40 lowercase hex>")
            tag = f"ci-{args.commit}"
        else:
            tag = release_tag(args.tag, os.environ)
        assert_clean_checkout(root)
        _assert_public_register()
        if out.resolve() == default_out.resolve():
            shutil.rmtree(default_out, ignore_errors=True)
        outputs = build(root, out, tag, commit=args.commit, check=args.check)
    except RuntimeError as refusal:
        print(f"Packaging refused: {refusal}", file=sys.stderr)
        return 1
    for path in outputs:
        print(f"Created {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
