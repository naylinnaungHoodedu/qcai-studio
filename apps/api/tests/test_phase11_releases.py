"""Phase 11 slice 11-D: the media category of the boundary scan and code-only releases (design E15, E16, E25; AC-11-5
mechanism only, never evidence for it; PD-119, PD-120, PD-121, PD-122; SC-11D-12, SC-11D-13, SC-11D-21,
SC-11D-22, SC-11D-26, SC-11D-27).

Every test builds a synthetic tree, image tar, zip or temporary git repository, or reads the repository's real ignore
files and Dockerfiles; none walks or scans the real tree (SC-11D-27): CI scans the real build contexts
(api-and-evaluation) and the built API image (api-image-boundary-scan) as steps. C8: tools/package_release.py builds the
code-only bundle of a repository's HEAD (git ls-files under the PD-120 allow-list), refuses media, unresolved imports and
unpinned outside paths, and writes the CycloneDX SBOM, the unsigned in-toto statement, the notes and SHA256SUMS.txt.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import re
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("phase11_releases_scan_boundary", REPO_ROOT / "scripts" / "scan_boundary.py")
scanner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scanner)

MEDIA_SUFFIXES = (".mp4", ".docx", ".pdf", ".mov", ".webm", ".m4a")
MP4_HEAD = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
PDF_HEAD = b"%PDF-1.7\n%synthetic\n"
AVIF_HEAD = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1"
# The four lesson cover images tracked at the repository root (33,514,199 bytes in all); PD-122 keeps them out of both
# build contexts.
ROOT_PNGS = (
    "Advanced_Programming_and_Software_Development_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.png",
    "Intermediate_Quantum_Programming_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.png",
    "Introduction_to_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.png",
    "Quantum Computing and Artificial Intelligence Industry Use Cases.png",
)


def _args(**extra) -> SimpleNamespace:
    base = dict(root=str(REPO_ROOT), repo=False, working_tree=False, docker_context=[], image_tar=[], release_zip=[],
                fingerprints=None)
    return SimpleNamespace(**{**base, **extra})


def _tar_bytes(members: list[tarfile.TarInfo | tuple[str, bytes]]) -> bytes:
    """A filesystem tar: (name, bytes) for a regular file, or a prepared TarInfo (a link) as it is."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for member in members:
            if isinstance(member, tarfile.TarInfo):
                archive.addfile(member)
                continue
            name, data = member
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _outer_tar(path: Path, files: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def _docker_save(path: Path, layers: list[list], extra: dict[str, bytes] | None = None) -> Path:
    """A minimal `docker save` archive: manifest.json naming each layer tar, each layer a filesystem tar."""
    blobs = {f"blobs/sha256/{index:064x}": _tar_bytes(layer) for index, layer in enumerate(layers)}
    manifest = json.dumps([{"Config": "config.json", "RepoTags": ["qcai-api:test"], "Layers": list(blobs)}]).encode()
    return _outer_tar(path, {"manifest.json": manifest, "config.json": b"{}", **blobs, **(extra or {})})


def _link(name: str, target: str, hard: bool) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.LNKTYPE if hard else tarfile.SYMTYPE
    info.linkname = target
    return info


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def _context(tmp_path: Path, files: dict[str, bytes], ignore: str = "node_modules/\n") -> str:
    context = tmp_path / "ctx"
    for rel, data in files.items():
        (context / rel).parent.mkdir(parents=True, exist_ok=True)
        (context / rel).write_bytes(data)
    (context / "Dockerfile").write_text("FROM scratch\nCOPY . .\n", encoding="utf-8")
    (context / ".dockerignore").write_text(ignore, encoding="utf-8")
    return "ctx/Dockerfile:ctx"


def _scan(tmp_path: Path, target: str, files: dict[str, bytes]) -> tuple[dict, dict]:
    """One scan of `files` as the named non-repository target: (the scan block, the whole report)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    if target == "docker-context":
        report = scanner.run(_args(root=str(tmp_path), docker_context=[_context(tmp_path, files)]))
    elif target == "image":
        image = _docker_save(tmp_path / "image.tar", [list(files.items())])
        report = scanner.run(_args(image_tar=[str(image)]))
    else:
        report = scanner.run(_args(release_zip=[str(_zip(tmp_path / "bundle.zip", files))]))
    (scan,) = report["scans"]
    return scan, report


def _media_paths(scan: dict, prefix: str = "") -> list[str]:
    return [path.removeprefix(prefix) for path in scan["media_paths"]]


def _installed_docx_template() -> bytes:
    import docx

    return (Path(docx.__file__).parent / "templates" / "default.docx").read_bytes()


# --- C1: the media category (PD-119) ---


def test_an_image_tar_with_media_in_a_deleted_layer_fails(tmp_path, capsys):
    # Layer 1 adds a video, layer 2 deletes it with a whiteout: the image still ships the bytes (every layer counts).
    image = _docker_save(tmp_path / "image.tar", [
        [("app/app/main.py", b"print('x')"), ("app/x.mp4", b"not really a video")],
        [("app/.wh.x.mp4", b""), ("app/app/other.py", b"y")],
    ])
    report = scanner.run(_args(image_tar=[str(image)]))
    (scan,) = report["scans"]
    assert (scan["format"], scan["layers"]) == ("docker-save", 2)
    assert scan["media_paths"] == ["app/x.mp4"] and scan["media_content"] == []
    assert report["media_scan_result"] == "fail"
    # The AC-2-7 path half is a separate category and stays as it was.
    assert report["path_scan_result"] == "pass"
    assert scanner.main(["--image-tar", str(image)]) == 1
    assert '"media_scan_result": "fail"' in capsys.readouterr().out
    # A flat `docker export` tar fails the same way; without the video it passes.
    flat = tmp_path / "export.tar"
    flat.write_bytes(_tar_bytes([("app/app/main.py", b"x"), ("app/lecture.mp4", b"x")]))
    assert scanner.run(_args(image_tar=[str(flat)]))["scans"][0]["media_paths"] == ["app/lecture.mp4"]
    flat.write_bytes(_tar_bytes([("app/app/main.py", b"x")]))
    clean = scanner.run(_args(image_tar=[str(flat)]))
    assert clean["media_scan_result"] == "pass" and scanner.main(["--image-tar", str(flat)]) == 0


@pytest.mark.parametrize("target", ["docker-context", "image", "release-zip"])
@pytest.mark.parametrize("suffix", [*MEDIA_SUFFIXES, ".MP4", ".Docx", ".PDF", ".MoV", ".WEBM", ".M4A"])
def test_each_media_extension_fails_in_each_non_repo_target(tmp_path, target, suffix):
    scan, report = _scan(tmp_path, target, {"app/main.py": b"x", f"app/media/lesson{suffix}": b"x"})
    assert scan["media_category"] == "applied"
    assert _media_paths(scan, "ctx/") == [f"app/media/lesson{suffix}"] and scan["media_content"] == []
    assert report["media_scan_result"] == "fail"
    clean, clean_report = _scan(tmp_path / "clean", target, {"app/main.py": b"x", "app/media/lesson.png": b"x"})
    assert clean["media_paths"] == [] and clean_report["media_scan_result"] == "pass"


@pytest.mark.parametrize("target", ["docker-context", "image", "release-zip"])
def test_a_name_that_is_only_a_media_suffix_fails(tmp_path, target):
    scan, report = _scan(tmp_path, target, {"app/main.py": b"x", "app/.docx": b"x", "app/media/.MP4": b"x"})
    assert _media_paths(scan, "ctx/") == ["app/.docx", "app/media/.MP4"] and report["media_scan_result"] == "fail"


def test_a_release_zip_with_a_nested_archive_fails(tmp_path):
    nested = ("dist/inner.zip", "backup/site.tar", "backup/site.tgz", "backup/site.tar.gz", "backup/site.7z", "x/y.GZ",
              "backup/site.tar.xz", "backup/site.tar.bz2", "backup/site.tar.zst", "backup/site.tbz2", "backup/site.txz",
              "backup/site.tzst", "backup/site.lz4", "backup/site.lzma", "backup/site.rar", "lib/app.jar", "lib/app.war",
              "wheels/pkg-1.0-py3-none-any.whl", "eggs/pkg.egg", "backup/initrd.cpio")
    report = scanner.run(_args(release_zip=[str(_zip(tmp_path / "bundle.zip", {"README.md": b"x", **{n: b"x" for n in nested}}))]))
    (scan,) = report["scans"]
    assert scan["media_paths"] == sorted(nested) and report["media_scan_result"] == "fail"
    # Archives fail in a release bundle only: an image legitimately holds compressed files (PD-119).
    image = _docker_save(tmp_path / "image.tar", [[("usr/share/doc/pkg/changelog.gz", b"x"),
                                                    ("usr/share/doc/pkg/changes", b"\x1f\x8b\x08\x00")]])
    assert scanner.run(_args(image_tar=[str(image)]))["media_scan_result"] == "pass"
    # A renamed archive fails a release bundle by its first bytes: a zip (a renamed DOCX among them), gzip, bzip2, xz,
    # zstd, 7z, rar, lz4 and tar.
    renamed = {"data/one.bin": _zip(tmp_path / "inner.zip", {"word/document.xml": b"<w/>"}).read_bytes(),
               "data/two.bin": b"\x1f\x8b\x08\x00" + b"\x00" * 16, "data/three.bin": b"BZh91AY&SY" + b"\x00" * 16,
               "data/four.bin": b"\xfd7zXZ\x00" + b"\x00" * 16, "data/five.bin": b"\x28\xb5\x2f\xfd" + b"\x00" * 16,
               "data/six.bin": b"7z\xbc\xaf\x27\x1c" + b"\x00" * 16, "data/seven.bin": b"Rar!\x1a\x07\x00" + b"\x00" * 16,
               "data/eight.bin": b"\x04\x22\x4d\x18" + b"\x00" * 16, "data/nine.bin": _tar_bytes([("a.txt", b"x")]),
               "data/empty.zip.txt": b"PK\x05\x06" + b"\x00" * 18, "README.md": b"BZh is a prefix, not a stream\n"}
    (scan,) = scanner.run(_args(release_zip=[str(_zip(tmp_path / "renamed.zip", renamed))]))["scans"]
    assert scan["media_paths"] == [] and scan["media_content"] == [
        {"path": name, "kind": "archive"} for name in sorted(renamed) if name != "README.md"]


def test_the_repo_target_reports_no_media_category(tmp_path):
    # The repository tracks the course media on purpose (Git LFS videos, the DOCX sources): the category would fail
    # every checkout, so it is not applied to --repo (F10) and the report says so.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lecture.mp4").write_bytes(MP4_HEAD)
    (repo / "notes.docx").write_bytes(b"x")
    (repo / "README.md").write_text("x", encoding="utf-8")
    for command in (["git", "init", "-q"], ["git", "add", "-A"]):
        subprocess.run(command, cwd=repo, check=True, capture_output=True)
    report = scanner.run(_args(root=str(repo), repo=True))
    (scan,) = report["scans"]
    assert scan["target"] == "repository" and scan["files"] == 3
    assert scan["media_category"] == scanner.REPO_MEDIA_NOT_APPLIED and scan["media_category"].startswith("not applied")
    assert "media_paths" not in scan and "media_content" not in scan
    assert report["media_scan_result"] == "not_applied" and report["path_scan_result"] == "pass"
    assert scanner.main(["--repo", "--root", str(repo)]) == 0


def test_a_symlink_or_hardlink_named_as_media_fails(tmp_path):
    image = _docker_save(tmp_path / "image.tar", [[
        ("app/app/main.py", b"x"),
        _link("app/lecture.mp4", "app/main.py", hard=False),
        _link("app/handout.pdf", "app/app/main.py", hard=True),
        _link("app/ok-link.py", "app/main.py", hard=False),
    ]])
    report = scanner.run(_args(image_tar=[str(image)]))
    (scan,) = report["scans"]
    assert scan["media_paths"] == ["app/handout.pdf", "app/lecture.mp4"] and report["media_scan_result"] == "fail"
    # Links still carry no content of their own for the other categories: the file count holds regular files only.
    assert scan["files"] == 1


@pytest.mark.parametrize("target", ["docker-context", "image", "release-zip"])
def test_a_suffixless_mp4_or_pdf_fails_and_an_avif_passes(tmp_path, target):
    staged = "media/sha256/" + "ab" * 32  # a staged media-store object has no suffix
    files = {staged: MP4_HEAD + b"\x00" * 64, "app/data/blob": PDF_HEAD, "app/public/cover": AVIF_HEAD,
             "app/public/heic": AVIF_HEAD.replace(b"avif", b"heic", 1), "app/main.py": b"print('x')"}
    scan, report = _scan(tmp_path, target, files)
    assert [(item["path"].removeprefix("ctx/"), item["kind"]) for item in scan["media_content"]] == [
        ("app/data/blob", "pdf"), (staged, "mp4")]
    assert scan["media_paths"] == [] and report["media_scan_result"] == "fail"
    # The values in the report are paths and kinds only.
    assert "ftyp" not in json.dumps(report) and "%PDF" not in json.dumps(report)
    assert scanner.media_kind(None) is None and scanner.media_kind(b"") is None and scanner.media_kind(b"PK\x03\x04") is None


@pytest.mark.parametrize("target", ["docker-context", "image", "release-zip"])
def test_a_quicktime_webm_avi_or_late_pdf_header_fails_by_content(tmp_path, target):
    files = {"app/a": b"\xef\xbb\xbf\r\n %PDF-1.4\n", "app/b": b"\n\n%PDF-1.7\n",
             "app/c": b"\x00\x00\x00\x08wide\x00\x00\x10\x00mdat" + b"\x00" * 16,
             "app/d": b"\x00\x00\x00\x14moov\x00\x00\x00\x0cmvhd", "app/e": b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01",
             "app/f": b"RIFF\x00\x10\x00\x00AVI LIST", "app/g.py": b"print('%PDF-')\n",
             "app/h": b"RIFF\x00\x10\x00\x00WEBPVP8 ", "app/i.txt": b"for free, wide and skip\n", "app/main.py": b"x = 1\n"}
    scan, report = _scan(tmp_path, target, files)
    assert [(item["path"].removeprefix("ctx/"), item["kind"]) for item in scan["media_content"]] == [
        ("app/a", "pdf"), ("app/b", "pdf"), ("app/c", "mov"), ("app/d", "mov"), ("app/e", "webm"), ("app/f", "avi")]
    assert report["media_scan_result"] == "fail"
    # A stated limit: an MP4 whose major brand is rewritten to an image brand reads as an image (PD-119).
    assert scanner.media_kind(b"\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00mp41isom") is None
    assert "an MP4 whose major brand is rewritten to an image brand" in " ".join((scanner.__doc__ or "").split())


def test_only_an_empty_whiteout_file_in_a_layer_is_skipped(tmp_path):
    whiteout = tarfile.TarInfo("app/.wh.hidden.mp4")  # a link named as a whiteout counts by its name
    whiteout.type, whiteout.linkname = tarfile.SYMTYPE, "app/main.py"
    image = _docker_save(tmp_path / "image.tar", [
        [("app/main.py", b"x"), ("app/lecture.mp4", b"x")],
        [("app/.wh.lecture.mp4", b""), ("app/.wh.notes", MP4_HEAD), ("app/.wh.handout.pdf", b"x"), whiteout],
    ])
    (scan,) = scanner.run(_args(image_tar=[str(image)]))["scans"]
    assert scan["media_paths"] == ["app/.wh.handout.pdf", "app/.wh.hidden.mp4", "app/lecture.mp4"]
    assert scan["media_content"] == [{"path": "app/.wh.notes", "kind": "mp4"}]
    # A flat export tar has no whiteouts: every member is scanned, an empty one named .wh.* among them.
    flat = tmp_path / "export.tar"
    flat.write_bytes(_tar_bytes([("app/main.py", b"x"), ("app/.wh.lecture.mp4", b"")]))
    assert scanner.run(_args(image_tar=[str(flat)]))["scans"][0]["media_paths"] == ["app/.wh.lecture.mp4"]


@pytest.mark.parametrize("manifest", [b"{}", b"[]", b"[1]", b'[{"Config": "config.json"}]', b'[{"Layers": []}]',
                                      b'[{"Layers": "blobs/sha256/x"}]', b'[{"Layers": [1]}]', b'[{"Layers": [""]}]', b"not json"])
def test_a_malformed_or_layerless_manifest_json_is_refused(tmp_path, capsys, manifest):
    image = _outer_tar(tmp_path / "image.tar", {"manifest.json": manifest, "app/lecture.mp4": b"x"})
    with pytest.raises(ValueError):
        scanner.run(_args(image_tar=[str(image)]))
    assert scanner.main(["--image-tar", str(image)]) == 2
    assert "boundary scan error: an input cannot be read (" in capsys.readouterr().err


# --- PD-119 as amended after the verification of c65ffb1: codecs, PDF and OLE2 sniffs, ./ members, more archives ---


@pytest.mark.parametrize("method", [zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2, getattr(zipfile, "ZIP_ZSTANDARD", None)])
def test_a_corrupt_lzma_bzip2_or_zstandard_member_exits_2(tmp_path, capsys, method):
    if method is None:
        pytest.skip("this Python's zipfile has no Zstandard method")
    path = tmp_path / "corrupt.zip"
    with zipfile.ZipFile(path, "w", compression=method) as archive:
        archive.writestr("app/main.py", bytes(range(256)) * 64)
    data = bytearray(path.read_bytes())
    start = 30 + len("app/main.py")
    data[start + 8:start + 40] = b"\xa5" * 32  # inside the compressed stream (after LZMA's properties header)
    path.write_bytes(bytes(data))
    assert scanner.main(["--release-zip", str(path)]) == 2
    err = capsys.readouterr().err
    assert "boundary scan error: an input cannot be read (" in err and "Traceback" not in err


@pytest.mark.parametrize("target", ["docker-context", "image", "release-zip"])
def test_a_pdf_header_on_a_later_line_or_a_legacy_office_file_fails_by_content(tmp_path, target):
    files = {"app/a": b"%!PS-Adobe-3.0\n%PDF-1.4\n", "app/b": b"\x00\x01garbage\n%PDF-1.4\n",
             "app/c": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 24, "app/notes.md": b"The header is `%PDF-1.4`.\n",
             "app/main.py": b"x = 1\n"}
    scan, report = _scan(tmp_path, target, files)
    assert [(item["path"].removeprefix("ctx/"), item["kind"]) for item in scan["media_content"]] == [
        ("app/a", "pdf"), ("app/b", "pdf"), ("app/c", "ole2")]
    assert report["media_scan_result"] == "fail"
    doc = " ".join((scanner.__doc__ or "").split())
    assert "a `%PDF-` that does not start a line of the first SNIFF_BYTES" in doc
    adr = " ".join((REPO_ROOT / "docs" / "adr" / "ADR-013-media-delivery.md").read_text(encoding="utf-8").split())
    for limit in ("a `%PDF-` that does not start a line of the first 512 bytes", "the names `.mkv`, `.avi` and `.doc`"):
        assert limit in adr, limit


def test_a_docker_save_archive_with_dot_slash_names_is_read_by_its_manifest(tmp_path):
    # Re-tarred with `tar -C dir -cf x.tar .`, every member name starts with ./ (and a manifest may name ./ layers).
    layer = _tar_bytes([("app/main.py", b"x"), ("app/lecture.mp4", b"x"), ("app/.wh.notes.pdf", b"")])
    blob = "blobs/sha256/" + "2" * 64
    for name, layer_name, outer_prefix in (("dot-members", blob, "./"), ("dot-layers", "./" + blob, "")):
        manifest = json.dumps([{"Config": "config.json", "RepoTags": ["qcai-api:test"], "Layers": [layer_name]}]).encode()
        image = _outer_tar(tmp_path / f"{name}.tar", {f"{outer_prefix}manifest.json": manifest,
                                                     f"{outer_prefix}config.json": b"{}", outer_prefix + blob: layer})
        report = scanner.run(_args(image_tar=[str(image)]))
        (scan,) = report["scans"]
        assert (scan["format"], scan["layers"]) == ("docker-save", 1), name
        assert scan["media_paths"] == ["app/lecture.mp4"] and report["media_scan_result"] == "fail", name


def test_more_archive_formats_fail_a_release_by_name_or_first_bytes(tmp_path):
    names = ("pkg/tool.deb", "old/data.Z", "old/data.lz", "win/setup.cab", "rpm/pkg.rpm")
    renamed = {"data/deb.bin": b"!<arch>\ndebian-binary   " + b"\x00" * 16, "data/compress.bin": b"\x1f\x9d\x90" + b"\x00" * 16,
               "data/lzip.bin": b"LZIP\x01" + b"\x00" * 16, "data/cab.bin": b"MSCF\x00\x00\x00\x00" + b"\x00" * 16,
               "data/rpm.bin": b"\xed\xab\xee\xdb\x03\x00" + b"\x00" * 16, "data/newc.bin": b"070701" + b"0" * 104,
               "data/crc.bin": b"070702" + b"0" * 104, "data/odc.bin": b"070707" + b"0" * 70,
               "README.md": b"070701 is a cpio magic; LZIP and MSCF are words here\n"}
    report = scanner.run(_args(release_zip=[str(_zip(tmp_path / "bundle.zip", {**{n: b"x" for n in names}, **renamed}))]))
    (scan,) = report["scans"]
    assert scan["media_paths"] == sorted(names)
    assert scan["media_content"] == [{"path": name, "kind": "archive"} for name in sorted(renamed) if name != "README.md"]
    assert report["media_scan_result"] == "fail"


def _flag_encrypted(path: Path) -> Path:
    """Set the encryption bit of a one-member zip's local and central headers (zipfile cannot write an encrypted member)."""
    data = bytearray(path.read_bytes())
    central = data.index(b"PK\x01\x02")
    data[6] |= 0x01
    data[central + 8] |= 0x01
    path.write_bytes(bytes(data))
    return path


def test_every_unreadable_input_exits_2(tmp_path, capsys):
    # A layer manifest.json names but the archive lacks.
    missing = _outer_tar(tmp_path / "missing.tar", {
        "manifest.json": json.dumps([{"Layers": ["blobs/sha256/" + "0" * 64]}]).encode()})
    # A release zip member that is encrypted, or stored with a method zipfile does not read.
    encrypted = _flag_encrypted(_zip(tmp_path / "encrypted.zip", {"app/main.py": b"x = 1\n"}))
    unsupported = tmp_path / "unsupported.zip"
    data = bytearray(_zip(tmp_path / "plain.zip", {"app/main.py": b"x = 1\n"}).read_bytes())
    central = data.index(b"PK\x01\x02")
    data[8:10] = data[central + 10:central + 12] = (99).to_bytes(2, "little")
    unsupported.write_bytes(bytes(data))
    # A deflated member whose stream is corrupt.
    corrupt = tmp_path / "corrupt.zip"
    with zipfile.ZipFile(corrupt, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("app/main.py", b"x = 1\n" * 400)
    data = bytearray(corrupt.read_bytes())
    start = 30 + len("app/main.py")
    data[start:start + 8] = b"\xff" * 8
    corrupt.write_bytes(bytes(data))
    # A gzip-compressed layer cut short (tarfile raises EOFError from the gzip stream).
    layer = gzip.compress(_tar_bytes([(f"app/file{index}.bin", bytes(range(256)) * 400) for index in range(40)]))
    truncated = _outer_tar(tmp_path / "truncated.tar", {
        "manifest.json": json.dumps([{"Layers": ["blobs/sha256/" + "1" * 64]}]).encode(),
        "blobs/sha256/" + "1" * 64: layer[:len(layer) // 2]})
    for arguments in (["--image-tar", str(missing)], ["--image-tar", str(truncated)], ["--release-zip", str(encrypted)],
                      ["--release-zip", str(unsupported)], ["--release-zip", str(corrupt)]):
        assert scanner.main(arguments) == 2, arguments
        err = capsys.readouterr().err
        assert "boundary scan error: an input cannot be read (" in err and "Traceback" not in err, arguments


def test_a_member_that_is_not_a_regular_file_is_never_opened(tmp_path, monkeypatch):
    context = tmp_path / "ctx"
    (context / "app").mkdir(parents=True)
    (context / "app" / "clip").write_bytes(MP4_HEAD)
    real_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: False if self.name == "clip" else real_is_file(self))
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: pytest.fail(f"opened {self.name}"))
    assert scanner._head_of_file(context / "app" / "clip") is None
    assert scanner._file_reader(context / "app" / "clip")() is None


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="no FIFOs on this platform")
def test_a_fifo_named_as_media_fails_by_name_without_blocking(tmp_path):
    import os

    context = tmp_path / "ctx"
    (context / "app").mkdir(parents=True)
    os.mkfifo(context / "app" / "lecture.mp4")
    (context / "app" / "main.py").write_bytes(b"x = 1\n")
    (context / "Dockerfile").write_text("FROM scratch\nCOPY . .\n", encoding="utf-8")
    report = scanner.run(_args(root=str(tmp_path), docker_context=["ctx/Dockerfile:ctx"]))
    assert report["scans"][0]["media_paths"] == ["ctx/app/lecture.mp4"] and report["media_scan_result"] == "fail"


def test_an_oci_only_layout_is_refused_and_a_dual_layout_reads_manifest_json(tmp_path, capsys):
    layer = _tar_bytes([("app/app/main.py", b"x"), ("app/lecture.mp4", b"x")])
    index = json.dumps({"schemaVersion": 2, "manifests": []}).encode()
    oci_only = _outer_tar(tmp_path / "oci.tar", {"oci-layout": b'{"imageLayoutVersion": "1.0.0"}', "index.json": index,
                                                 "blobs/sha256/" + "0" * 64: layer})
    with pytest.raises(ValueError, match="OCI-only"):
        scanner.run(_args(image_tar=[str(oci_only)]))
    assert scanner.main(["--image-tar", str(oci_only)]) == 2
    assert "OCI-only" in capsys.readouterr().err
    index_only = _outer_tar(tmp_path / "index-only.tar", {"index.json": index, "blobs/sha256/" + "0" * 64: layer})
    assert scanner.main(["--image-tar", str(index_only)]) == 2
    # `docker save` since Docker 25 writes both layouts; the scanner reads the layers manifest.json names.
    dual = _docker_save(tmp_path / "dual.tar", [[("app/app/main.py", b"x"), ("app/lecture.mp4", b"x")]],
                        extra={"oci-layout": b'{"imageLayoutVersion": "1.0.0"}', "index.json": index})
    report = scanner.run(_args(image_tar=[str(dual)]))
    assert report["scans"][0]["format"] == "docker-save" and report["scans"][0]["media_paths"] == ["app/lecture.mp4"]


def _binary_cpio(order: str, first_name: bytes = b"data.txt") -> bytes:
    """An old binary cpio header (magic 070707 octal, every field a 16-bit word in the given byte order) and its first
    name, NUL-terminated as the header's name size says."""
    name = first_name + b"\x00"
    # magic, dev, ino, mode, uid, gid, nlink, rdev, mtime (two words), namesize, filesize (two words)
    fields = (0o070707, 0, 1, 0o100644, 0, 0, 1, 0, 0, 0, len(name), 0, 0)
    return b"".join(field.to_bytes(2, order) for field in fields) + name + b"\x00" * 16


def test_a_binary_cpio_fails_a_release_by_its_first_bytes(tmp_path):
    files = {"data/cpio_le.bin": _binary_cpio("little"), "data/cpio_be.bin": _binary_cpio("big"),
             # A first name of 485 bytes ends in a NUL at byte 511, the last of the first SNIFF_BYTES: seen. One of 486
             # bytes ends past them, so that cpio is not seen (the stated bound).
             "data/cpio_name485.bin": _binary_cpio("little", b"n" * 485),
             "data/cpio_name486.bin": _binary_cpio("little", b"n" * 486),
             # Text that starts with the same two bytes ("q" and a Latin letter whose UTF-8 lead byte is C7) is no cpio.
             "docs/q.md": "q\u01c7 is text whose first name would never end in a NUL\n".encode("utf-8")}
    assert scanner.SNIFF_BYTES == 512
    report = scanner.run(_args(release_zip=[str(_zip(tmp_path / "bundle.zip", files))]))
    (scan,) = report["scans"]
    assert scan["media_content"] == [{"path": "data/cpio_be.bin", "kind": "archive"},
                                     {"path": "data/cpio_le.bin", "kind": "archive"},
                                     {"path": "data/cpio_name485.bin", "kind": "archive"}]
    doc = " ".join((scanner.__doc__ or "").split())
    assert "a binary one whose first name ends in a NUL where its header says" in doc
    assert "a first name of up to 485 bytes, so that its NUL is inside the first SNIFF_BYTES" in doc
    assert ("a binary cpio in a release zip whose first name is longer than 485 bytes (its NUL is past the first "
            "SNIFF_BYTES)") in doc
    assert "a binary (old) cpio" not in doc
    adr = " ".join((REPO_ROOT / "docs" / "adr" / "ADR-013-media-delivery.md").read_text(encoding="utf-8").split())
    assert "(a renamed DOCX, and a binary or ASCII cpio, among them)" in adr
    assert "a binary cpio whose first name is longer than 485 bytes" in adr


def test_image_member_names_are_normalised_and_an_escape_or_a_collision_exits_2(tmp_path, capsys):
    layer = _tar_bytes([("app/main.py", b"x"), ("app/lecture.mp4", b"x")])
    blob = "blobs/sha256/" + "3" * 64
    manifest = json.dumps([{"Config": "config.json", "RepoTags": ["qcai-api:test"], "Layers": [blob]}]).encode()
    # A manifest named through a parent step is the manifest: the image is read by it, not as a flat tar.
    dotted = _outer_tar(tmp_path / "dotted.tar", {"blobs/../manifest.json": manifest, "config.json": b"{}",
                                                  blob: layer})
    report = scanner.run(_args(image_tar=[str(dotted)]))
    (scan,) = report["scans"]
    assert (scan["format"], scan["layers"], scan["media_paths"]) == ("docker-save", 1, ["app/lecture.mp4"])
    # Two members with one normalised name, a member that leaves the archive root, and a layer member that does.
    collision = _outer_tar(tmp_path / "collision.tar", {"manifest.json": manifest, "blobs/../manifest.json": b"[]",
                                                        "config.json": b"{}", blob: layer})
    escape = _outer_tar(tmp_path / "escape.tar", {"manifest.json": manifest, "../config.json": b"{}", blob: layer})
    inner = _outer_tar(tmp_path / "inner.tar", {"manifest.json": manifest, "config.json": b"{}",
                                                blob: _tar_bytes([("app/../../outside.py", b"x")])})
    for image, message in ((collision, "two image members have one normalised name"),
                           (escape, "an image member name leaves the archive root"),
                           (inner, "an image member name leaves the archive root")):
        assert scanner.main(["--image-tar", str(image)]) == 2, image.name
        err = capsys.readouterr().err
        assert "boundary scan error: an input cannot be read (ValueError" in err and message in err, image.name
        assert "Traceback" not in err


def _corrupt_second_header(data: bytes) -> bytes:
    """The tar with its second member's header checksum broken: tarfile stops reading there without an error."""
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        second = archive.getmembers()[1].offset
    corrupt = bytearray(data)
    corrupt[second + 148:second + 156] = b"0000000\x00"
    return bytes(corrupt)


def test_an_image_tar_or_layer_whose_headers_stop_before_its_end_exits_2(tmp_path, capsys):
    layer = _tar_bytes([("app/main.py", b"x = 1\n"), ("app/lecture.mp4", MP4_HEAD), ("app/other.py", b"y = 2\n")])
    broken = _corrupt_second_header(layer)
    with tarfile.open(fileobj=io.BytesIO(broken)) as archive:
        assert [member.name for member in archive.getmembers()] == ["app/main.py"]  # tarfile's silent stop
    blob = "blobs/sha256/" + "4" * 64
    manifest = json.dumps([{"Config": "config.json", "Layers": [blob]}]).encode()
    saved = _outer_tar(tmp_path / "saved.tar", {"manifest.json": manifest, "config.json": b"{}", blob: broken})
    flat = tmp_path / "flat.tar"
    flat.write_bytes(broken)
    for image in (saved, flat):
        assert scanner.main(["--image-tar", str(image)]) == 2, image.name
        err = capsys.readouterr().err
        assert "boundary scan error: an input cannot be read (ReadError" in err and "not read to its end" in err
        assert "Traceback" not in err
    # Control: a layer with no end-of-archive blocks, cut right after its last member's data, is read in full.
    with tarfile.open(fileobj=io.BytesIO(layer)) as archive:
        last = archive.getmembers()[-1]
    cut = layer[:last.offset_data + -(-last.size // tarfile.BLOCKSIZE) * tarfile.BLOCKSIZE]
    unterminated = _outer_tar(tmp_path / "unterminated.tar", {"manifest.json": manifest, "config.json": b"{}",
                                                              blob: cut})
    report = scanner.run(_args(image_tar=[str(unterminated)]))
    assert report["scans"][0]["media_paths"] == ["app/lecture.mp4"] and report["scans"][0]["files"] == 3


def _compressed_images(tmp_path: Path, data: bytes) -> list[Path]:
    """The same compressed filesystem tar as the one layer of a `docker save` archive and as a flat image."""
    blob = "blobs/sha256/" + "5" * 64
    manifest = json.dumps([{"Config": "config.json", "Layers": [blob]}]).encode()
    flat = tmp_path / "flat.tar"
    flat.write_bytes(data)
    return [_outer_tar(tmp_path / "saved.tar", {"manifest.json": manifest, "config.json": b"{}", blob: data}), flat]


@pytest.mark.parametrize("streams", [1, 2])
def test_a_gzip_image_or_layer_is_read_to_its_last_checksum(tmp_path, capsys, streams):
    # The checksum stands after the last compressed block, so every member of a damaged one-stream tar is read before it:
    # only a read to the end of the decoded data finds it wrong. The second of two streams holds the second file.
    layer = _tar_bytes([("app/r1", b"x = 1\n"), ("app/r2", b"y = 2\n")])[:3072]  # two files, and only the two end blocks
    good = gzip.compress(layer) if streams == 1 else gzip.compress(layer[:1024]) + gzip.compress(layer[1024:])
    wrong = good[:-8] + bytes(byte ^ 0xFF for byte in good[-8:-4]) + good[-4:]
    for image in _compressed_images(tmp_path, good):
        report = scanner.run(_args(image_tar=[str(image)]))
        assert [scan["files"] for scan in report["scans"]] == [2], image.name
        assert scanner.main(["--image-tar", str(image)]) == 0, image.name
    capsys.readouterr()
    for image in _compressed_images(tmp_path, wrong):
        assert scanner.main(["--image-tar", str(image)]) == 2, image.name
        err = capsys.readouterr().err
        assert "boundary scan error: an input cannot be read (" in err and "Traceback" not in err, image.name


@pytest.mark.parametrize("compress, checksum", [(bz2.compress, slice(-4, -2)), (lzma.compress, slice(-12, -8))], ids=["bzip2", "xz"])
def test_an_image_or_layer_with_another_compression_exits_2(tmp_path, capsys, compress, checksum):
    # Python reads a bzip2 or xz file whose second stream is damaged as if it ended after the first: the second file is
    # gone without an error. So these forms are refused, an intact one too.
    layer = _tar_bytes([("app/r1", b"x = 1\n"), ("app/r2", b"y = 2\n")])[:3072]  # two files, and only the two end blocks
    first, second = compress(layer[:1024]), bytearray(compress(layer[1024:]))
    second[checksum] = bytes(byte ^ 0xFF for byte in second[checksum])
    with tarfile.open(fileobj=io.BytesIO(first + bytes(second))) as archive:
        assert archive.getnames() == ["app/r1"]
    for data in (compress(layer), first + compress(layer[1024:]), first + bytes(second)):
        for image in _compressed_images(tmp_path, data):
            assert scanner.main(["--image-tar", str(image)]) == 2, image.name
            err = capsys.readouterr().err
            assert "boundary scan error: an input cannot be read (" in err and "Traceback" not in err, image.name


def test_third_party_media_passes_only_at_its_exact_path_with_its_hash(tmp_path, monkeypatch):
    # SC-11D-21: exactly one pinned entry, the locked python-docx package's own template, by its full in-image path
    # (the API image's system site-packages: apps/api/Dockerfile starts FROM python:3.13-slim) and its sha256.
    (entry,) = scanner.THIRD_PARTY_MEDIA
    assert entry["path"] == "usr/local/lib/python3.13/site-packages/docx/templates/default.docx" and "SC-11D-21" in entry["reason"]
    assert (REPO_ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8").startswith("FROM python:3.13-slim@sha256:")
    lock = (REPO_ROOT / "apps" / "api" / "requirements.lock").read_text(encoding="utf-8")
    assert "python-docx==1.2.0 " in lock and "python-docx==1.2.0" in entry["reason"]
    template = _installed_docx_template()  # the test environment installs the same lock (CI: --require-hashes)
    assert hashlib.sha256(template).hexdigest() == entry["sha256"]
    in_image = "usr/local/lib/python3.13/site-packages/docx/templates/default.docx"

    def image_scan(files: list) -> tuple[dict, dict]:
        report = scanner.run(_args(image_tar=[str(_docker_save(tmp_path / "image.tar", [files]))]))
        return report["scans"][0], report

    scan, report = image_scan([(in_image, template), ("app/app/main.py", b"x")])
    assert scan["media_paths"] == [] and scan["allowed_third_party_media"] == [{"path": in_image, "count": 1}]
    assert report["media_scan_result"] == "pass"
    # The same path with other bytes fails; the same bytes at another path fail; a partial segment is no match.
    for files, failing in (
        ([(in_image, b"X" + template[1:])], in_image),
        ([("app/corpus/public/default.docx", template)], "app/corpus/public/default.docx"),
        ([("usr/lib/not-site-packages/docx/templates/default.docx", template)], "usr/lib/not-site-packages/docx/templates/default.docx"),
        # Another directory ending in the package's own path: the full path is the pin, not a suffix of it.
        ([("app/corpus/public/site-packages/docx/templates/default.docx", template)],
         "app/corpus/public/site-packages/docx/templates/default.docx"),
        ([("opt/usr/local/lib/python3.13/site-packages/docx/templates/default.docx", template)],
         "opt/usr/local/lib/python3.13/site-packages/docx/templates/default.docx"),
        ([("app/site-packages/docx/templates/default.docx.mp4", template)], "app/site-packages/docx/templates/default.docx.mp4"),
    ):
        scan, report = image_scan(files)
        assert scan["media_paths"] == [failing] and scan["allowed_third_party_media"] == []
        assert report["media_scan_result"] == "fail"
    # Each check on its own: only the pinned full path is hashed (any other member is sniffed, never read whole), and the
    # match is by the full path, so a path that merely ends with it is no match even with the pinned bytes.
    hashed = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(scanner, "hashlib", SimpleNamespace(sha256=lambda data=b"": hashed.append(len(data)) or real_sha256(data)))
    image_scan([("opt/" + in_image, template)])
    assert hashed == []
    image_scan([(in_image, template)])
    assert len(hashed) == 1
    monkeypatch.undo()
    assert scanner.third_party_media(in_image, entry["sha256"]) is entry
    assert scanner.third_party_media("opt/" + in_image, entry["sha256"]) is None
    # A later layer that replaces the pinned bytes fails even though the first layer's copy is allowed.
    report = scanner.run(_args(image_tar=[str(_docker_save(tmp_path / "two.tar", [[(in_image, template)], [(in_image, b"other")]]))]))
    assert report["scans"][0]["media_paths"] == [in_image] and report["media_scan_result"] == "fail"
    # A link at the pinned path has no bytes to match, so it fails.
    report = scanner.run(_args(image_tar=[str(_docker_save(tmp_path / "link.tar", [[_link(in_image, "x", hard=False)]]))]))
    assert report["scans"][0]["media_paths"] == [in_image]
    # Images only: a build context or a release zip holding the template fails.
    for target in ("docker-context", "release-zip"):
        scan, report = _scan(tmp_path / target, target, {"site-packages/docx/templates/default.docx": template})
        assert scan["media_paths"] and "allowed_third_party_media" not in scan and report["media_scan_result"] == "fail"


def test_root_pngs_are_outside_both_build_contexts(tmp_path):
    # PD-122: the real ignore files, applied to a synthetic context holding the four root PNG names; images elsewhere
    # in the tree (the frontend's public files) stay in the context.
    for ignore_file in (".dockerignore", ".gcloudignore"):
        lines = (REPO_ROOT / ignore_file).read_text(encoding="utf-8").splitlines()
        assert "/*.png" in lines, ignore_file
        index = lines.index("/*.png")
        assert lines[index - 2].startswith("# Phase 11 (media):"), ignore_file
        context = tmp_path / ignore_file.lstrip(".")
        for rel in (*ROOT_PNGS, "apps/frontend/public/icon.png", "apps/api/app/main.py"):
            (context / rel).parent.mkdir(parents=True, exist_ok=True)
            (context / rel).write_bytes(b"x")
        patterns = [line.strip().lstrip("/") for line in lines if line.strip() and not line.startswith("#")]
        assert scanner.walk_context(context, patterns) == ["apps/api/app/main.py", "apps/frontend/public/icon.png"], ignore_file
    assert scanner.walk_context(tmp_path / "dockerignore", scanner.dockerignore_patterns(REPO_ROOT / ".dockerignore")) == [
        "apps/api/app/main.py", "apps/frontend/public/icon.png"]


# --- C2: release content scans (PD-121) ---
# Every planted value is assembled at run time, so this module holds no literal the bundle check would flag.


def _content_scan(tmp_path: Path, files: dict[str, str | bytes]) -> tuple[dict, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    data = {name: value.encode("utf-8") if isinstance(value, str) else value for name, value in files.items()}
    report = scanner.run(_args(release_zip=[str(_zip(tmp_path / "bundle.zip", data))]))
    (scan,) = report["scans"]
    return scan, report


def _rules(findings: list[dict]) -> list[tuple[str, int | None, str]]:
    return sorted((item["path"], item["line"], item["rule"]) for item in findings)


def _high_entropy(length: int) -> str:
    import base64

    return base64.b64encode(hashlib.sha256(b"phase11-11d-synthetic").digest() * 2).decode("ascii")[:length]


def test_a_private_key_block_and_each_token_form_fail_in_a_release(tmp_path):
    planted = {
        "private_key_block": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "github_token": "gh" + "p_" + "A1b2" * 9,
        "aws_access_key": "AK" + "IA" + "QWERTYUIOPASDFGH",
        "google_api_key": "AI" + "za" + "Sy" + "C3d4" * 8 + "e",
        "anthropic_key": "sk-" + "ant-" + "api03-" + "F5g6" * 6,
        "slack_token": "xo" + "xb-" + "1234567890-abcdef",
    }
    files = {f"app/{rule}.py": f"value = {value!r}\n" for rule, value in planted.items()}
    files["app/pkcs8.pem.txt"] = "-----BEGIN " + "PRIVATE KEY-----\n"
    files["app/clean.py"] = "print('nothing here')\n"
    scan, report = _content_scan(tmp_path, files)
    assert _rules(scan["secret_findings"]) == sorted(
        [(f"app/{rule}.py", 1, rule) for rule in planted] + [("app/pkcs8.pem.txt", 1, "private_key_block")])
    assert scan["personal_data_findings"] == [] and report["content_scan_result"] == "fail"
    text = json.dumps(report)
    assert not any(value in text for value in planted.values())
    # The content rules are release rules: an image or a build context holding the same files is not content-scanned.
    image = _docker_save(tmp_path / "image.tar", [[(name, value.encode()) for name, value in files.items()]])
    assert scanner.run(_args(image_tar=[str(image)]))["content_scan_result"] == "not_applied"


def test_a_high_entropy_or_hex_assignment_fails_and_a_low_entropy_name_passes(tmp_path):
    secret = _high_entropy(32)
    hex40 = hashlib.sha1(b"synthetic deploy token").hexdigest()
    digest = hashlib.sha256(b"synthetic content").hexdigest()
    files = {
        "app/settings.py": f'API_KEY = "{secret}"\nDEPLOY_TOKEN = "{hex40}"\nSTORAGE_KEY = "qcai-learner-record-sync-v1"\n',
        "app/config.json": f'{{"db_password": "{secret}", "cache_key": "{digest}"}}\n',
        "app/short.py": 'session_secret = "short"\nreview_token: str = "abc"\n',
    }
    scan, report = _content_scan(tmp_path, files)
    assert _rules(scan["secret_findings"]) == [
        ("app/config.json", 1, "hex_assignment"), ("app/config.json", 1, "high_entropy_assignment"),
        ("app/settings.py", 1, "high_entropy_assignment"), ("app/settings.py", 2, "hex_assignment")]
    assert scanner.shannon_bits("qcai-learner-record-sync-v1") < scanner.ENTROPY_MIN_BITS <= scanner.shannon_bits(secret)
    assert secret not in json.dumps(report) and hex40 not in json.dumps(report) and digest not in json.dumps(report)
    # The P-6 tuning: in the two generated digest files only, an exact 64-character lowercase hex value is a sha256
    # digest; another hex length there, and the same digest anywhere else, still fail.
    assert sorted(scanner.GENERATED_DIGEST_FILES) == [
        "apps/api/tests/data/phase8_shared_baseline_v1.json", "evaluation/fixtures/recorded_responses_synthetic_v1.jsonl"]
    baseline = "apps/api/tests/data/phase8_shared_baseline_v1.json"
    scan, report = _content_scan(tmp_path / "digests", {
        baseline: f'{{"test_a_password_check": "{digest}",\n "PASSWORD": "{hex40}"}}\n',
        "apps/api/tests/data/other_baseline.json": f'{{"test_a_password_check": "{digest}"}}\n'})
    assert _rules(scan["secret_findings"]) == [
        ("apps/api/tests/data/other_baseline.json", 1, "hex_assignment"), (baseline, 2, "hex_assignment")]


def test_personal_data_rules_and_the_address_allow_list(tmp_path, monkeypatch):
    person = "learner.one" + "@" + "mail-provider.net"
    campus = "student" + "@" + "university.edu"
    phone = "+" + "44 20 7946 0958"
    reserved = ["someone" + "@" + domain for domain in
                ("example.com", "example.org", "site.example", "a.test", "b.invalid", "c.localhost", "d.local")]
    # One value per line: findings are counted once per line and rule, so each line proves its own case.
    files = {"docs/contacts.md": f"Write to {person}.\nOr to {campus}.\nCall {phone}.\n" + "\n".join(reserved) + "\n",
             "app/version.py": "VERSION = '1.2.3+20261204'\nx = y +12\n"}
    scan, report = _content_scan(tmp_path, files)
    assert _rules(scan["personal_data_findings"]) == [
        ("docs/contacts.md", 1, "email_address"), ("docs/contacts.md", 2, "email_address"),
        ("docs/contacts.md", 3, "phone_number")]
    assert scan["secret_findings"] == [] and report["content_scan_result"] == "fail"
    assert not any(value in json.dumps(report) for value in (person, campus, phone))
    # An allowed address passes by its digest alone; a one-character change of it fails.
    allowed = "contact" + "@" + "studio-site.org"
    monkeypatch.setattr(scanner, "ALLOWED_ADDRESS_SHA256", {hashlib.sha256(allowed.encode()).hexdigest(): "synthetic"})
    scan, report = _content_scan(tmp_path / "allowed", {"README.md": f"Mail {allowed.upper()}\n"})
    assert scan["personal_data_findings"] == [] and report["content_scan_result"] == "pass"
    changed = allowed.replace("contact", "contacT").replace("T@", "s@")
    scan, report = _content_scan(tmp_path / "changed", {"README.md": f"Mail {changed}\n"})
    assert _rules(scan["personal_data_findings"]) == [("README.md", 1, "email_address")]
    # Editing a synthetic site.ts (in the bundle or beside the scanner) widens nothing: nothing is read from it.
    site = f'export const CONTACT_EMAIL = "{person}";\n'
    (tmp_path / "root" / "apps" / "frontend" / "src" / "lib").mkdir(parents=True)
    (tmp_path / "root" / "apps" / "frontend" / "src" / "lib" / "site.ts").write_text(site, encoding="utf-8")
    monkeypatch.setattr(scanner, "REPO_ROOT", tmp_path / "root")
    scan, report = _content_scan(tmp_path / "site", {"apps/frontend/src/lib/site.ts": site})
    assert _rules(scan["personal_data_findings"]) == [("apps/frontend/src/lib/site.ts", 1, "email_address")]


def test_the_two_allowed_addresses_are_pinned_by_digest_only():
    # PD-121: the site's contact constant and the AI vendor's attribution address, by sha256; no address in the code.
    assert len(scanner.ALLOWED_ADDRESS_SHA256) == 2
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) and reason for digest, reason in scanner.ALLOWED_ADDRESS_SHA256.items())
    source = (REPO_ROOT / "scripts" / "scan_boundary.py").read_text(encoding="utf-8")
    assert [match.group(0) for match in scanner.EMAIL.finditer(source)] == []
    # Each digest is the one of the address it names, read here from the files that hold it (never by the scanner).
    site = (REPO_ROOT / "apps" / "frontend" / "src" / "lib" / "site.ts").read_text(encoding="utf-8")
    contact = re.search(r'CONTACT_EMAIL\s*=\s*"([^"]+)"', site).group(1)
    spec = (REPO_ROOT / "docs" / "architecture" / "phase2-implementation-spec.md").read_text(encoding="utf-8")
    vendor = re.search(r"Co-Authored-By: [^<\n]*<([^>\s]+)>", spec).group(1)
    assert {hashlib.sha256(address.lower().encode()).hexdigest() for address in (contact, vendor)} == set(scanner.ALLOWED_ADDRESS_SHA256)


def test_a_secret_like_member_is_never_opened_and_keeps_its_path_finding(tmp_path, monkeypatch):
    opened: list[str] = []
    real_open = zipfile.ZipFile.open

    def recording_open(self, name, *args, **kwargs):
        opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return real_open(self, name, *args, **kwargs)

    token = "gh" + "p_" + "Z9y8" * 9
    bundle = _zip(tmp_path / "bundle.zip", {"app/.env.local": f"TOKEN={token}\n".encode(), "app/ok.py": b"x = 1\n"})
    monkeypatch.setattr(zipfile.ZipFile, "open", recording_open)
    report = scanner.run(_args(release_zip=[str(bundle)]))
    (scan,) = report["scans"]
    assert "app/.env.local" not in opened and "app/ok.py" in opened
    assert scan["secret_like_paths"] == ["app/.env.local"] and report["path_scan_result"] == "fail"
    assert scan["secret_findings"] == [] and scan["content_skipped_secret_like"] == 1
    assert token not in json.dumps(report)


def test_a_member_larger_than_the_bound_is_a_finding(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_SCAN_BYTES", 64)
    scan, report = _content_scan(tmp_path, {"docs/big.md": "word " * 40, "docs/small.md": "word\n"})
    assert _rules(scan["secret_findings"]) == [("docs/big.md", None, "unscanned_large_member")]
    assert report["content_scan_result"] == "fail"


def test_fixture_findings_allow_a_known_line_and_a_stale_entry_fails(tmp_path, monkeypatch):
    line = f'FAKE_KEY = "{_high_entropy(30)}"'
    entry = {"path": "app/tests/test_x.py", "rule": "high_entropy_assignment",
             "line_sha256": hashlib.sha256(line.encode()).hexdigest(), "reason": "a synthetic fake key"}
    monkeypatch.setattr(scanner, "FIXTURE_FINDINGS", (entry,))
    scan, report = _content_scan(tmp_path, {"app/tests/test_x.py": f"import os\n{line}   \n"})
    assert scan["allowed_fixture_findings"] == [{"path": "app/tests/test_x.py", "line": 2, "rule": "high_entropy_assignment"}]
    assert scan["secret_findings"] == [] and report["content_scan_result"] == "pass"
    # The same line in another file is not allowed; the entry's own file without the line makes the entry stale.
    scan, report = _content_scan(tmp_path / "moved", {"app/tests/test_y.py": f"{line}\n", "app/tests/test_x.py": "import os\n"})
    assert _rules(scan["secret_findings"]) == [
        ("app/tests/test_x.py", None, "stale_fixture_finding:high_entropy_assignment"),
        ("app/tests/test_y.py", 1, "high_entropy_assignment")]
    assert report["content_scan_result"] == "fail"


def test_every_fixture_finding_names_a_reason_and_a_line_that_still_gives_it():
    # The pinned entries are read against exactly the files they name (no walk of the tree, SC-11D-27).
    assert len(scanner.FIXTURE_FINDINGS) == 46
    for entry in scanner.FIXTURE_FINDINGS:
        assert set(entry) == {"path", "rule", "line_sha256", "reason"} and len(entry["reason"]) > 30, entry
        data = (REPO_ROOT / entry["path"]).read_bytes()
        found = {(rule, line_hash) for _, rule, line_hash in scanner.content_findings(entry["path"], data)}
        assert (entry["rule"], entry["line_sha256"]) in found, entry["path"]


# --- PD-121 as amended: assignment forms, key files, encodings, URL credentials and member names ---


def _planted_forms() -> list[tuple[str, str, str]]:
    """(member, line, rule) for each assignment form PD-121 covers; every value is assembled at run time."""
    value = _high_entropy(40)
    hex40 = hashlib.sha1(b"synthetic deploy token").hexdigest()
    return [
        ("app/settings.py", f'guest_token_secret: str | None = "{value}"', "high_entropy_assignment"),   # typed (Python)
        ("app/review.py", f'review_token: str = "{value}"', "high_entropy_assignment"),                 # typed, long
        ("web/src/api.ts", f'const API_KEY: string = "{value}";', "high_entropy_assignment"),           # typed (TS)
        ("infra/app.yaml", f"client_secret: {value}", "high_entropy_assignment"),                      # unquoted YAML
        ("infra/app.yml", f"api_key: {value}==", "high_entropy_assignment"),                           # base64 padding
        ("infra/app.ini", f"password = {value}", "high_entropy_assignment"),                           # unquoted INI
        ("infra/app.toml", f"deploy_token = {hex40}", "hex_assignment"),                               # unquoted TOML
        ("infra/Dockerfile", f"ENV API_TOKEN={value}", "high_entropy_assignment"),                     # Dockerfile ENV =
        ("infra/api.Dockerfile", f"ENV API_TOKEN {value}", "high_entropy_assignment"),                 # Dockerfile ENV
        ("scripts/deploy.sh", f"export DEPLOY_TOKEN={hex40}", "hex_assignment"),                       # shell
        ("app/bytes.py", f'API_KEY = b"{value}"', "high_entropy_assignment"),                          # b prefix
        ("app/raw.py", f"API_KEY = r'{value}'", "high_entropy_assignment"),                            # r prefix
        ("app/fstring.py", f'API_KEY = f"{value}"', "high_entropy_assignment"),                        # f prefix
        ("app/template.py", f'API_KEY = f"{{prefix}}{value}"', "high_entropy_assignment"),             # around a {...}
        ("web/src/template.ts", f"const apiKey = `{value}`;", "high_entropy_assignment"),              # backticks
        ("app/env.py", f'os.environ["API_KEY"] = "{value}"', "high_entropy_assignment"),               # subscript
        ("app/config.py", f"config['db_password'] = '{value}'", "high_entropy_assignment"),            # subscript, '
        ("web/src/client.ts", f'const clientSecret = "{value}";', "high_entropy_assignment"),          # camelCase
        ("app/bare.py", f'SECRET = "{value}"', "high_entropy_assignment"),                             # bare name
        ("docs/headers.md", f'x-api-key: "{value}"', "high_entropy_assignment"),                       # hyphenated
        ("tools/main.go", f'accessToken := "{value}"', "high_entropy_assignment"),                     # Go :=
        ("app/db.py", f'DATABASE_URL = "postgresql+psycopg://qcai:{value}@10.20.30.40:5432/qcai"', "url_credentials"),
        ("infra/db.yaml", f"DATABASE_URL: postgresql://qcai:{value}@cache.internal:5432/qcai", "url_credentials"),
    ]


@pytest.mark.parametrize("index", range(len(_planted_forms())))
def test_each_secret_assignment_form_fails_in_a_release(tmp_path, index):
    member, line, rule = _planted_forms()[index]
    scan, report = _content_scan(tmp_path, {member: line + "\n", "app/clean.py": "x = 1\n"})
    assert _rules(scan["secret_findings"]) == [(member, 1, rule)], line
    assert scan["personal_data_findings"] == [] and report["content_scan_result"] == "fail"
    assert _high_entropy(40) not in json.dumps(report) and "qcai:" not in json.dumps(report)


def test_an_expression_a_short_literal_or_another_name_passes(tmp_path):
    value = _high_entropy(40)
    files = {
        # In code, an unquoted value is an expression, never a literal; in a configuration member a value starting with $
        # is a substitution, however long and random the text after the $ is.
        "app/settings.py": f"api_key = settings.anthropic_api_key_value\nclient_secret: {value}\n",
        "infra/app.yaml": ("password: ${{ secrets.DB_PASSWORD_FOR_THE_LONG_NAME }}\napi_key: $ANTHROPIC_API_KEY_VALUE_X\n"
                           f"deploy_token: ${value}\n"),
        # A short literal under a typed secret name, and long literals under names whose last segment is not a secret.
        "app/short.py": 'review_token: str = "abc"\n',
        "app/names.py": f'monkey = "{value}"\nturkey: str = "{value}"\nsecrets_dir = "{value}"\n',
        # An interpolation is an expression: only the text outside it counts (an f-string, a template literal, a pattern).
        "app/keys.py": ('cache_key = f"gateway:{self.registry}:{provider}:{region_identifier}"\n'
                        'client_key = f"round1-{row.item_id[4:20]}-{attempt_number_value}"\n'),
        "web/src/url.ts": "const apiKey = `${baseUrl}/${tenantIdentifier}/${resourcePath}`;\n",
        "docs/headers.md": "Idempotency-Key: `^[A-Za-z0-9._:-]{8,128}$`\n",
        # A short password in a URL, a template one, and an image reference are no URL credential.
        "docs/urls.md": ("postgresql://qcai:replace-me@cloudsql/qcai\npostgresql://qcai:${DB_PASSWORD}@db/qcai\n"
                         f"uses: docker://alpine:v2.7.19-alpine3.21-rootless-k8z@sha256:{hashlib.sha256(b'x').hexdigest()}\n"),
    }
    scan, report = _content_scan(tmp_path, files)
    assert scan["secret_findings"] == [] and scan["personal_data_findings"] == [], _rules(scan["secret_findings"])
    assert report["content_scan_result"] == "pass"


def test_the_secret_name_rule_is_linear_on_long_lines():
    # The secret name is one run of word characters per match start, so a long underscore-heavy line is read in linear time.
    import time

    for line in ("a_" * 500_000, "_" * 1_000_000, "password_" * 120_000, "a-" * 500_000, "aB" * 500_000, "a" * 1_000_000,
                 "x:" * 500_000, "+1" * 500_000):
        start = time.perf_counter()
        assert scanner.line_findings(line, config=True) in ([], ["phone_number"])
        assert time.perf_counter() - start < 5, line[:20]


def test_a_key_file_fails_by_its_name_unopened_or_by_its_first_bytes(tmp_path, monkeypatch):
    opened: list[str] = []
    real_open = zipfile.ZipFile.open

    def recording_open(self, name, mode="r", *args, **kwargs):
        if mode == "r":  # building the bundle opens each member for writing
            opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return real_open(self, name, mode, *args, **kwargs)

    names = ["infra/keys/deploy.p12", "infra/keys/service.key", "infra/certs/server.pem", "infra/keys/store.jks",
             "infra/keys/app.keystore", "infra/keys/client.pfx", "home/.ssh/id_rsa", "home/.ssh/id_ed25519.pub",
             "home/.ssh/id_ecdsa"]
    files = {name: b"synthetic" for name in names}
    files.update({
        "data/pkcs8.bin": b"\x30\x82\x04\xbe\x02\x01\x00\x30\x0d\x06\x09" + b"\x00" * 32,   # a DER PKCS#8 key
        "data/ec.bin": b"\x30\x77\x02\x01\x01\x04\x20" + b"\x01" * 32,                       # a DER SEC1 EC key
        "data/store.bin": b"\x30\x82\x0a\x1c\x02\x01\x03\x30\x82" + b"\x00" * 32,           # a PKCS#12 store
        "data/java": b"\xfe\xed\xfe\xed\x00\x00\x00\x02" + b"\x00" * 32,                     # a Java keystore
        "data/cert.der": b"\x30\x82\x03\x0b\x30\x82\x01\xf3" + b"\x00" * 32,               # a certificate: no key
        "app/ok.py": b"x = 1\n",
    })
    monkeypatch.setattr(zipfile.ZipFile, "open", recording_open)
    scan, report = _content_scan(tmp_path, files)
    assert _rules(scan["secret_findings"]) == sorted(
        [(name, None, "key_file") for name in names]
        + [(name, None, "key_file") for name in ("data/pkcs8.bin", "data/ec.bin", "data/store.bin", "data/java")])
    assert not set(names) & set(opened) and "data/cert.der" in opened
    assert report["content_scan_result"] == "fail"


# Text that is not NUL-interleaved ASCII: only its byte-order mark says the member is UTF-16.
_HAN_LINE = "\u6ce8\u610f" * 1500 + "\n"


@pytest.mark.parametrize("encoding, member, first", [("utf-16", "x/dump.txt", _HAN_LINE), ("utf-16-le", "x/dump.txt", ""),
                                                     ("utf-16-be", "x/dump.txt", ""), ("utf-8-sig", "infra/Dockerfile", "")])
def test_a_utf16_or_bom_member_is_read(tmp_path, encoding, member, first):
    token = "gh" + "p_" + "A1b2" * 9
    person = "learner.one" + "@" + "mail-provider.net"
    text = f"{first}ENV API_TOKEN {_high_entropy(40)}\nGITHUB_TOKEN={token}\nWrite to {person}\n"
    scan, report = _content_scan(tmp_path, {member: text.encode(encoding)})
    line = first.count("\n")
    secret = [(member, line + 2, "github_token")]
    if member.endswith("Dockerfile"):
        # A configuration member: the anchored ENV rule needs the UTF-8 mark dropped from line 1, and an unquoted value
        # is a literal (the token's characters are all hex).
        secret += [(member, line + 1, "high_entropy_assignment"), (member, line + 2, "hex_assignment")]
    assert _rules(scan["secret_findings"]) == sorted(secret)
    assert _rules(scan["personal_data_findings"]) == [(member, line + 3, "email_address")]
    assert token not in json.dumps(report) and person not in json.dumps(report)


def test_reserved_addresses_are_the_rfc_names_and_more_forms_are_personal_data(tmp_path):
    flagged = ["someone" + "@" + domain for domain in ("example.io", "example.edu", "example.realcorp.com",
                                                        "domain.xn--p1ai")]
    allowed = ["someone" + "@" + domain for domain in ("example.com", "mail.example.org", "example.net", "site.example")]
    phones = ["+" + "44 (20) 7946 0958", "+" + "1.415.555.0100"]
    lines = [*flagged, *allowed, *phones,
             "see ssh://git" + "@" + "github.com/owner/repo.git",               # a URL's userinfo is no address
             "postgresql://qcai:" + _high_entropy(32) + "@cache.internal:5432/qcai"]
    tokens = ["xo" + "xe-" + "1-abcdefghij1234", "xa" + "pp-" + "1-ABCDEFGHIJ-1234"]
    files = {"docs/contacts.md": "\n".join(lines) + "\n", "app/slack.py": "\n".join(f"T = {t!r}" for t in tokens) + "\n",
             "docs/people/" + "learner.two" + "@" + "mail-provider.net" + ".md": "x\n", "docs/call/" + "+" + "442079460958.txt": "x\n"}
    scan, report = _content_scan(tmp_path, files)
    assert _rules(scan["personal_data_findings"]) == sorted(
        [("docs/contacts.md", number, "email_address") for number in (1, 2, 3, 4)]
        + [("docs/contacts.md", number, "phone_number") for number in (9, 10)]
        + [("docs/people/" + "learner.two" + "@" + "mail-provider.net" + ".md", None, "email_address"),
           ("docs/call/" + "+" + "442079460958.txt", None, "phone_number")])
    assert _rules(scan["secret_findings"]) == [("app/slack.py", 1, "slack_token"), ("app/slack.py", 2, "slack_token"),
                                               ("docs/contacts.md", 12, "url_credentials")]
    text = json.dumps(report)
    assert not any(value in text for value in [*flagged, *phones, *tokens])


def test_the_cli_never_prints_a_planted_value(tmp_path, capfd):
    # The CLI's stdout, its stderr and its report hold paths, lines and rules only.
    planted = [_high_entropy(40), "gh" + "p_" + "A1b2" * 9, "learner.one" + "@" + "mail-provider.net",
               "+" + "44 20 7946 0958", hashlib.sha1(b"synthetic deploy token").hexdigest()]
    files = {member: line + "\n" for member, line, _ in _planted_forms()}
    files["docs/contacts.md"] = f"Write to {planted[2]}.\nCall {planted[3]}.\nTOKEN = {planted[1]!r}\n"
    bundle = _zip(tmp_path / "bundle.zip", {name: value.encode("utf-8") for name, value in files.items()})
    out = tmp_path / "report.json"
    assert scanner.main(["--release-zip", str(bundle), "--report", str(out)]) == 1
    captured = capfd.readouterr()
    text = captured.out + captured.err + out.read_text(encoding="utf-8")
    assert '"content_scan_result": "fail"' in captured.out
    assert not any(value in text for value in planted)


# --- PD-121 as amended after the verification of c65ffb1: every name, typed and acronym forms, URL passwords, phones ---


def _hidden_and_typed_forms() -> list[tuple[str, str]]:
    """(member, line) for each form the verification of c65ffb1 found unseen: a secret assignment after a name that is
    not a secret's (each caught at 187af46), typed forms with no space before `=`, a TypeScript optional field, Go
    declarations, acronym-final camelCase names and run-together names. Every value is assembled at run time."""
    value = _high_entropy(40)
    return [
        ("infra/deploy.sh", f'gcloud run deploy api --set-env-vars=API_KEY="{value}"'),
        ("infra/run.sh", f'docker run --env=API_KEY="{value}" image'),
        ("scripts/setup.ps1", f'$env:API_KEY = "{value}"'),
        ("app/chain.py", f'default = API_KEY = "{value}"'),
        ("infra/supervisord.conf", f'environment=API_KEY="{value}",OTHER="x"'),
        ("app/client.py", f'client = Client(api_key="{value}")'),
        ("app/typed.py", f'api_key: str="{value}"'),
        ("web/src/typed.ts", f'const API_KEY:string="{value}";'),
        ("web/src/optional.ts", f'  apiKey?: string = "{value}";'),
        ("tools/var.go", f'var apiKey string = "{value}"'),
        ("tools/block.go", f'\tapiKey string = "{value}"'),
        ("web/src/acronym.ts", f'const APIKey = "{value}";'),
        ("web/src/openai.ts", f'const openAIKey = "{value}";'),
        ("app/jwt.py", f'JWTSecret = "{value}"'),
        ("app/aws.py", f'AWSSecret = "{value}"'),
        ("web/src/github.ts", f'const githubPAToken = "{value}";'),
        ("web/src/stripe.ts", f'const stripeAPIKey = "{value}";'),
        ("app/apikey.py", f'apikey = "{value}"'),
        ("app/upper.py", f'APIKEY = "{value}"'),
        ("app/auth.py", f'authtoken = "{value}"'),
    ]


@pytest.mark.parametrize("index", range(len(_hidden_and_typed_forms())))
def test_each_hidden_typed_or_acronym_secret_form_fails_in_a_release(tmp_path, index):
    member, line = _hidden_and_typed_forms()[index]
    scan, report = _content_scan(tmp_path, {member: line + "\n", "app/clean.py": "x = 1\n"})
    assert _rules(scan["secret_findings"]) == [(member, 1, "high_entropy_assignment")], line
    assert report["content_scan_result"] == "fail" and _high_entropy(40) not in json.dumps(report)


def test_a_name_that_is_not_a_secret_still_passes_in_the_new_forms(tmp_path):
    value = _high_entropy(40)
    files = {
        "app/names.py": f'hockey: str="{value}"\nTURKEY = "{value}"\nmonkeys = Client(donkey="{value}")\nKEYS = "{value}"\n',
        "tools/var.go": f'var monkey string = "{value}"\n\tjockey string = "{value}"\n',
        "web/src/names.ts": f'const keyboard?: string = "{value}";\nconst MYAPIKEY = "{value}";\n',
        "app/compare.py": "if api_key == other_value:\n    pass\n",
    }
    scan, report = _content_scan(tmp_path, files)
    assert scan["secret_findings"] == [] and report["content_scan_result"] == "pass", _rules(scan["secret_findings"])


def test_a_url_password_holding_a_slash_query_fragment_or_at_sign_fails():
    import base64
    import random

    rng = random.Random(20261205)
    missed = 0
    for _ in range(2000):
        password = base64.b64encode(rng.randbytes(30)).decode("ascii")
        line = f'DATABASE_URL = "postgresql+psycopg://qcai:{password}@10.20.30.40:5432/qcai"'
        missed += "url_credentials" not in scanner.line_findings(line)
    assert missed == 0
    value = _high_entropy(40)
    for password in (value[:20] + "/?#" + value[20:], value[:20] + "@" + value[20:], value[:20] + "%2F" + value[20:]):
        for line in (f"postgresql://qcai:{password}@10.20.30.40:5432/qcai", f"url: redis://:{password}@cache.internal:6379/0"):
            assert "url_credentials" in scanner.line_findings(line, config=True), line
    # A port, a path's @, a userinfo with no password and a short password are no URL credential, and no address.
    for line in ("https://cdn.example.com:8443/assets/app.js", "https://host.example.com/path/@handle",
                 "see ssh://git" + "@" + "github.com/owner/repo.git", "postgresql://qcai:short@db/qcai"):
        assert scanner.line_findings(line) == [], line
    # An address in a URL's path is no userinfo: it still counts as personal data.
    path_address = "https://host.example.com/contact/" + "learner.one" + "@" + "mail-provider.net"
    assert scanner.line_findings(path_address) == ["email_address"]


def test_a_signed_decimal_or_a_coordinate_is_no_phone_number():
    for line in ("assert delta == +1.2345678", "location = '+40.6894-074.0447/'", "ratio = +3.14159265358979",
                 "value = +12345.6789", "build = '+2026.12.0512345'"):
        assert scanner.line_findings(line) == [], line
    for phone in ("+" + "1.415.555.0100", "+" + "44.20.7946.0958", "+" + "44 (20) 7946 0958", "+" + "44-20-7946-0958",
                  "+" + "442079460958"):
        assert scanner.line_findings(f"Call {phone}.") == ["phone_number"], phone


def test_the_amended_rules_stay_linear_on_long_lines():
    # Every name is tested, so each run of a line must still be read a bounded number of times.
    import time

    for line in ("password=" * 120_000, "key:" * 250_000, "apiKey = " * 110_000, 'key="' * 200_000, "key='a " * 140_000,
                 "var key T = " * 80_000, "key?: T = " * 100_000, "a://b:" * 160_000 + "@", "a://" * 250_000,
                 "x://u:" + "p" * 1_000_000, "x://u:p@" * 120_000, "+1." * 330_000):
        start = time.perf_counter()
        scanner.line_findings(line, config=True)
        assert time.perf_counter() - start < 5, line[:20]


def test_the_scanner_states_its_remaining_content_limits():
    doc = " ".join((scanner.__doc__ or "").split())
    for limit in ("a run-together name other than those above (`dbkey`, `mytoken`) and an all-capital one with no "
                  "separator before its last word (`MYAPIKEY`) are not secret names",
                  "in a configuration member an unquoted value holding `,` (in an INI, CFG or CONF member also `;`) is "
                  "read up to it, outside a `${...}` that starts it",
                  "a type annotation nested more than three deep that holds a `,`, `&`, `'`, `;`, `(` or `)` "
                  "(`Dict[str, List[List[List[str]]]]`) is not read as one, so its literal is not read",
                  "in a configuration member a substitution default that holds a `{`, `}`, whitespace, a quote or a "
                  "backtick (`${A:-${B:-...}}`, `${A:-...${B}}`, `${A:-... x}`) is not read",
                  "a `scheme://` is read from the start of the run of letters, digits, `+`, `.` and `-` before its "
                  "`://`, so when that run starts with a digit, `+`, `.` or `-` (`.../+redis://`, `img:3.21+mysql://`, "
                  "`/9redis://`, `%2Fredis://`) it is no URL of its own (after a URL-encoded list separator it is "
                  "one), since those are scheme characters (`git+ssh`), so its password is read only as part of the "
                  "URL before it, if any",
                  "after a user part that is a host name (one holding a `.`, or `localhost`), a URL password of 1 to 5 "
                  "digits and then `/`, `?` or `#` (`user.name:1234/...@host`) is read as a port, so it is not read "
                  "unless a `://` comes before its `@`",
                  "a URL password holding an `@` and, after it, a `,`, `;` or `|` (`user:ab@cd,ef@host`) is read only "
                  "to the last `@` before that field break",
                  "a single `=` comparison (`[ \"$API_TOKEN\" = \"...\" ]`, `test`, SQL `WHERE api_key = '...'`) "
                  "is read as an assignment, so its literal counts as one (it is in the file either way)",
                  "a URL password that holds `://` after its start (`user:ab+cd://...@host`) starts a new URL at the "
                  "scheme-shaped text before that `://`, so it is not read (one that starts with `//` is read whole)",
                  "a BOM-less UTF-16 member is decoded as UTF-8, or as UTF-16 in the other byte order, when, in its "
                  "first 4096 bytes, fewer than half of the bytes at its high-byte offsets (odd ones for UTF-16LE, "
                  "even ones for UTF-16BE) are zero, or more than a tenth of those at its other offsets are, so its "
                  "text is not read"):
        assert limit in doc, limit
    assert "is read up to it; a BOM-less" not in doc and "holding `=` or `:`" not in doc
    assert "is read up to the scheme before it" not in doc and "fewer than half of the code units" not in doc
    # How types, lists and userinfos are read, as the rules now say.
    for rule in ("bracket pairs (`[...]`, `<...>` or `(...)`, three deep)",
                 "inside a bracket pair `,`, `&`, `'` and `;` are type text too (`Dict[str, Any]`, "
                 "`Record<string, string>`, `[&str; 2]`), a `#`, `!`, `/` or a quote ends it, and so does a `;` or a "
                 "`,` outside brackets",
                 "after an optional `&` or `&&` and Rust lifetime (`&str`, `&&[u8]`, `&'static str`, "
                 "`&'static[u8]`), and may start with a bracket pair (`&[u8]`, `[string, string]`)",
                 "a type nested deeper is read in the flat form: from a letter, `_`, `[` or `<` (`[[[[string]]]]`, "
                 "`&[[[[u8]]]]`), up to 60 letters, digits, spaces and `_.|?*[]<>`",
                 "it runs to the next whitespace, quote or `,`",
                 "or, when it starts with a `${...}` that holds no `{`, `}`, whitespace, quote or backtick, to that "
                 "substitution's `}` first",
                 "`${NAME=default}` default counts (it may hold `,` and `;`, never `{`, `}`, whitespace, a quote or a "
                 "backtick)",
                 "a `scheme://` starts a URL after a character that cannot be in a scheme, and after a URL-encoded "
                 "list separator, `%2C`, `%3B` or `%7C`",
                 "A Secret Manager resource name (`projects/<project>/secrets/<name>`, with an optional "
                 "`:<version>` or `/versions/<version>`, the version a number or `latest`) is a reference, never a "
                 "value, quoted or not",
                 "only when the user part holds no `,`, `;`, `|`, `#`, `?` or `/` and the URL is no `docker://` "
                 "reference, so the item after a list separator, and every `scheme://` after a `docker://` reference, "
                 "is a URL of its own",
                 "The user part runs to the first `:` or `/`, or to an `@` directly before a `[` (`user@[::1]`, an "
                 "IPv6 host), and may hold any other `@` (`user@server:password@host`); an authority that starts "
                 "with `[` (an IPv6 host) has no user part",
                 "none when the user part is a host name, one holding a `.` or `localhost`, followed by a port of 1 to "
                 "5 digits and a `/`, `?` or `#`, unless a `://` comes before that `@`",
                 "inside a URL's userinfo, which runs to the last `@` before the first `/`, `?` or `#` and ends "
                 "before a `,`, `;` or `|` outside its SQLAlchemy password (a port before one, a host name and port as "
                 "above, and a `docker://` reference have no password)",
                 "at least half of the bytes at odd offsets and at most a tenth of those at even offsets are zero, and "
                 "UTF-16BE when the same holds with odd and even swapped"):
        assert rule in doc, rule
    assert "as either password reading takes it" not in doc
    assert "two deep" not in doc and "The user part runs to the first `:`, `/` or `[`" not in doc
    assert "the item after a `docker://` reference in a list is a URL of its own" not in doc
    assert "The user part runs to the first `:` or `/` and may hold `@`" not in doc
    assert "read in the flat form, up to 60" not in doc and "when it starts with `${`, to" not in doc
    assert "joined by a `+` to text that cannot start a scheme" not in doc
    assert "after an optional `&` and Rust lifetime" not in doc and "that holds no `{` or `}`, to" not in doc


# PD-121's regression corpus: one line per assignment, URL, token and personal-data form seen over the 11-D reviews, with
# the rules each must give (apps/api/tests/data/scan_boundary_corpus_v1.tsv), so a scanner change that loses a form, or
# gains a false one, fails here. The values are generated from a fixed seed at run time and never written down.
CORPUS = REPO_ROOT / "apps" / "api" / "tests" / "data" / "scan_boundary_corpus_v1.tsv"
_CORPUS_PLACEHOLDER = re.compile(r"<<(\w+)>>")


def _corpus_values() -> dict[str, str]:
    """Every <<name>> of the corpus: synthetic values from a fixed seed, and the at sign, plus sign and tab."""
    import base64
    import random
    import string

    rng = random.Random(20261205)
    alnum = string.ascii_letters + string.digits

    def text(length: int, alphabet: str = alnum) -> str:
        return "".join(rng.choice(alphabet) for _ in range(length))

    values = {f"alnum{length}": text(length) for length in (40, 32, 30)}
    values.update({
        "hex40": text(40, "0123456789abcdef"), "hex64": text(64, "0123456789abcdef"),
        "b64pad": base64.b64encode(rng.randbytes(31)).decode("ascii"),
        "urlsafe": base64.urlsafe_b64encode(rng.randbytes(30)).decode("ascii").rstrip("="),
        "jwtish": text(20) + "." + text(20) + "." + text(12),
        "colon": "base64:" + base64.b64encode(rng.randbytes(32)).decode("ascii"),
        "idcolon": text(12) + ":" + text(30), "eqmid": text(20) + "=" + text(20),
        "pwslash": text(20) + "/?#" + text(20), "pwat": text(20) + "@" + text(20), "pwpct": text(20) + "%2F" + text(20),
        "ghp": "gh" + "p_" + text(36), "akia": "AK" + "IA" + text(16, string.ascii_uppercase + string.digits),
        "aiza": "AI" + "za" + text(35, alnum + "_-"), "skant": "sk-" + "ant-" + "api03-" + text(24),
        "xoxb": "xo" + "xb-" + text(10, string.digits) + "-" + text(16), "xoxe": "xo" + "xe-1-" + text(16),
        "xapp": "xa" + "pp-1-" + text(16), "rsablock": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "pkcs8block": "-----BEGIN " + "PRIVATE KEY-----", "at": "@", "plus": "+", "tab": "\t",
    })
    return values


def _corpus_rows() -> list[tuple[int, str, str, str]]:
    """(line number, member, expected rules, line template) of every corpus line that is not a comment."""
    rows = []
    for number, raw in enumerate(CORPUS.read_text(encoding="utf-8").splitlines(), start=1):
        if raw.startswith("#"):
            continue
        member, expected, template, _note = raw.split("\t")
        rows.append((number, member, expected, template))
    return rows


def test_the_regression_corpus_gives_every_form_its_expected_rules():
    # Each line is scanned as the only line of a member of its name (so a configuration or INI-list member is read as
    # one) and must give exactly its expected rules; every mismatch is reported, by template, never by value.
    values, rows = _corpus_values(), _corpus_rows()
    assert len(rows) == 1098
    mismatches = []
    for number, member, expected, template in rows:
        line = _CORPUS_PLACEHOLDER.sub(lambda match: values[match.group(1)], template)
        found = ",".join(sorted(rule for _, rule, _ in scanner.content_findings(member, (line + "\n").encode("utf-8"))))
        if (found or "-") != expected:
            mismatches.append(f"line {number} {member}: expected {expected}, found {found or '-'}: {template}")
    assert mismatches == [], f"{len(mismatches)} corpus line(s) changed:\n" + "\n".join(mismatches[:60])
    # The corpus file itself holds no finding: its values exist at run time only.
    assert scanner.content_findings(CORPUS.relative_to(REPO_ROOT).as_posix(), CORPUS.read_bytes()) == []


def _distinct_characters(count: int) -> str:
    """count different characters from U+4E00 upward, surrogates skipped: a literal in which every character is new."""
    characters = (chr(code) for code in range(0x4E00, 0x4E00 + count + 0x800) if not 0xD800 <= code <= 0xDFFF)
    return "".join(characters)[:count]


def test_userinfo_addresses_distinct_literals_and_unquoted_values_stay_linear():
    # An address inside each of many URL userinfos, a literal of 333,333 distinct characters (its entropy counted in one
    # pass), unquoted values holding `=`, `:` or a substitution, list values, comparisons, annotation-shaped text,
    # failover lists and user parts holding `@`: each line of about 1 MB is read in linear time.
    import time

    distinct = _distinct_characters(333_333)
    start = time.perf_counter()
    assert scanner.shannon_bits(distinct) > 18
    assert time.perf_counter() - start < 5
    for line, lists in (("a://u@b.cc " * 90_909, False), (f'api_key = "{distinct}"', False), (f"api_key={distinct}", False),
                        ("key=" * 250_000, False), ("key=a:" * 166_666, False), ('key="' + "key=" * 250_000, False),
                        ("key=${a:-" * 111_111, False), ("key=a," * 166_666, True), ("key: a <=" * 111_111, False),
                        ("key: a b c d e f " * 58_823, False), ("a://:p@h," * 111_111, False), ("a://u@h:" * 125_000, False),
                        ("a://" + "u@" * 500_000 + ":p@h", False), ("a://u:p@h;" * 100_000, False),
                        ("a://h:1," * 125_000, False), (("docker://i:1,x" + "@" + "y.zz ") * 50_000, False),
                        (("a://u:p" + "@" + "h,b" + "@" + "c.dd,") * 60_000, False), ("a://[" * 200_000, False),
                        ("a://u," * 160_000, False), ("a://u|b://" * 100_000, False), ("key: T[a, b] " * 70_000, False),
                        ("key: D[" + "[a]," * 250_000, False), ("key: &'a T<" * 90_000, False),
                        ("key: A[[" * 120_000, False), ("key: A[a, " * 100_000, False), ("key=a,b " * 125_000, False),
                        ("key: &[" * 140_000, False), ("key: A[[[a; " * 80_000, False), ("key: A[[[[" * 100_000, False),
                        ("key: A[B[C[d]]] " * 60_000, False), ("key: L[L[L[" + "a," * 500_000, False),
                        ("key=${a," * 125_000, False), ("key=${" + "a" * 1_000_000, False),
                        ("key=${a}," * 110_000, True),
                        ("a://h.io:1/x+b://" * 60_000, False), (("a://h.io:1/" + "x" * 50 + "@") * 16_000, False),
                        ("docker://i&" * 90_000, False), ("a://u[" * 160_000, False),
                        ("key=projects/a/secrets/b:" * 40_000, False), ("a://" + "h." * 500_000 + ":1/x@", False),
                        ("key: [[[[" * 110_000, False), ("key: &[[[[" * 100_000, False), ("key: <<<<" * 110_000, False),
                        ("key: [[[[a]]]] # " * 60_000, False), ("a://u@[" * 140_000, False),
                        ("a://u@[::1:" * 90_000, False), ("key=${A:-${" * 90_000, False),
                        ("key: &&'a[" * 100_000, False), ("key: &'a[[[[" * 80_000, False),
                        ("x%2Ca://" * 125_000, False), ("%3Ba://u:" * 110_000, False),
                        ("key=${a:-b c" * 80_000, False), ("key=${a:-b'" * 90_000, False)):
        start = time.perf_counter()
        scanner.line_findings(line, config=True, lists=lists)
        assert time.perf_counter() - start < 5, line[:20]


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_a_bom_less_utf16_member_is_read_while_half_its_code_units_are_latin_1(tmp_path, encoding):
    # A mostly-ASCII member with a Han comment is still read as UTF-16; once fewer than half of the code units of its
    # first 4096 bytes are at most U+00FF it is decoded as UTF-8 (a stated limit), so its text is not read.
    for share, read in ((0.4, True), (0.6, False)):
        comment = "".join("\u4e2d" if index < int(2000 * share) else "a" for index in range(2000))
        data = f'# {comment}\nAPI_KEY = "{_high_entropy(40)}"\n'.encode(encoding)
        rules = [(number, rule) for number, rule, _ in scanner.content_findings("app/notes.py", data)]
        assert rules == ([(2, "high_entropy_assignment")] if read else []), (encoding, share)


def test_a_bom_less_utf16le_member_whose_low_bytes_are_mostly_zero_is_decoded_as_utf16be():
    # The stated limit, exactly: the test reads the bytes at odd and even offsets, so a UTF-16LE member whose code units
    # mostly have a zero low byte (U+4E00, U+4F00, ...) meets the mirrored condition and is decoded as UTF-16BE (so its
    # text is not read), not as UTF-8.
    text = "".join(chr(0x4E00 + 0x100 * (index % 16)) for index in range(1500)) + f'\nAPI_KEY = "{_high_entropy(40)}"\n'
    data = text.encode("utf-16-le")
    assert scanner.decode_member(data) == data.decode("utf-16-be", errors="replace")
    assert scanner.content_findings("app/notes.py", data) == []
    # Mirrored: its UTF-16BE twin is decoded as UTF-16LE.
    twin = text.encode("utf-16-be")
    assert scanner.decode_member(twin) == twin.decode("utf-16-le", errors="replace")
    assert scanner.content_findings("app/notes.py", twin) == []


# --- C8: the code-only packager (PD-120; SC-11D-12, SC-11D-13, SC-11D-22, SC-11D-26) over temporary git repositories ---

_packager_spec = importlib.util.spec_from_file_location("phase11_package_release", REPO_ROOT / "tools" / "package_release.py")
packager = importlib.util.module_from_spec(_packager_spec)
_packager_spec.loader.exec_module(packager)

# A synthetic repository: every file is under the PD-120 allow-list, and its imports and named paths resolve.
CODE_TREE = {
    "README.md": b"# A synthetic release\n",
    "LICENSE": b"Synthetic licence text.\n",
    "apps/api/app/__init__.py": b"",
    "apps/api/app/main.py": b"from app.core import settings\n",
    "apps/api/app/core/__init__.py": b"",
    "apps/api/app/core/settings.py": b"NAME = 'synthetic'\n",
    "scripts/helper.py": b"VALUE = 1\n",
    "scripts/tool.py": (b"from pathlib import Path\n\nimport helper\nfrom app.core.settings import NAME\n\n"
                        b"REPO_ROOT = Path(__file__).resolve().parents[1]\nGUIDE = REPO_ROOT / \"docs\" / \"guide.md\"\n"
                        b"RECORDS = REPO_ROOT / \"deploy\" / \"records\"\n"),
    "docs/guide.md": b"A guide.\n",
    "corpus/public/manifest.json": b"{}\n",
    "corpus/license-register.csv": b"id\n",
    "evaluation/qcai_eval/__init__.py": b"",
}


def _git(root: Path, *arguments: str) -> str:
    """git in a temporary repository: a local identity that is no address, no signing and no hooks."""
    return subprocess.run(["git", "-c", "user.name=qcai-test", "-c", "user.email=qcai-test", "-c", "commit.gpgsign=false",
                           "-c", "tag.gpgsign=false", "-c", f"core.hooksPath={root / '.no-hooks'}", *arguments],
                          cwd=root, check=True, capture_output=True, text=True).stdout


def _repo(tmp_path: Path, tracked: dict[str, bytes] | None = None, untracked: dict[str, bytes] | None = None,
          ignore: str = "*.log\n") -> Path:
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    files = {**CODE_TREE, **(tracked or {}), ".gitignore": ignore.encode("utf-8")}
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    _git(root, "add", "--", *files)
    _git(root, "commit", "-q", "-m", "synthetic")
    for rel, data in (untracked or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root


def test_untracked_ignored_unlisted_and_env_like_files_are_excluded(tmp_path):
    root = _repo(tmp_path, tracked={
        "lqs/notes.md": b"research\n",                              # a prefix outside the allow-list
        "PROJECT_SUMMARY.md": b"summary\n",                         # a root file outside the allow-list
        "corpus/private/volume.txt": b"private\n",                  # corpus/ outside corpus/public/
        "deploy/records/2026-12-05T000000Z.json": b"{}\n",
        "apps/frontend/.env.example": b"NAME=value\n",              # tracked, env-like: never opened, never packaged
        "apps/api/app/__pycache__/main.cpython-314.pyc": b"\x00",   # a tracked build leftover
    }, untracked={"apps/new.py": b"x = 1\n", "apps/debug.log": b"log\n", "apps/frontend/.env.local": b"NAME=value\n"})
    tracked = packager.tracked_files(root)
    assert "apps/new.py" not in tracked and "apps/debug.log" not in tracked and "apps/frontend/.env.local" not in tracked
    assert packager.bundle_paths(tracked, packager._boundary(), root) == sorted(CODE_TREE)


@pytest.mark.parametrize("name, data", [("docs/lecture.mp4", b"synthetic"), ("docs/notes.bin", PDF_HEAD),
                                        ("apps/assets/clip", MP4_HEAD), ("tools/bundle.zip", b"PK\x03\x04"),
                                        ("docs/data.bin", b"\x1f\x8b\x08\x00" + b"\x00" * 16),
                                        ("seeds/Handout.DOCX", b"synthetic")])
def test_a_tracked_media_or_archive_file_under_an_allowed_prefix_refuses_the_build(tmp_path, name, data):
    root = _repo(tmp_path, tracked={name: data})
    out = tmp_path / "out"
    with pytest.raises(packager.PackagingRefused, match=r"1 tracked media or archive file\(s\) under the allow-list"):
        packager.build(root, out, "v1.2.3")
    assert not out.exists()  # refused before anything is written


def test_the_packager_refuses_a_legacy_office_file_and_a_binary_cpio_by_their_bytes(tmp_path):
    ole2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 24
    for case, (name, data) in enumerate((("docs/legacy.bin", ole2), ("docs/bundle.bin", _binary_cpio("big")))):
        root = _repo(tmp_path / str(case), tracked={name: data})
        refusal = r"1 tracked media or archive file\(s\) under the allow-list"
        with pytest.raises(packager.PackagingRefused, match=refusal):
            packager.build(root, tmp_path / str(case) / "out", "v1.2.3")
        assert packager.media_refusals({name: (len(data), data)}) == [name]
    doc = " ".join((packager.media_refusals.__doc__ or "").split())
    assert ("first bytes are media's (MP4, QuickTime, Matroska or WebM, AVI, PDF or a legacy Office file's OLE2 "
            "bytes) or an archive's (a renamed DOCX, and a binary or ASCII cpio, among them)") in doc


def test_every_copy_source_of_both_dockerfiles_is_in_the_allow_list():
    # Build contexts: the repository root for the API image, apps/frontend for the frontend image (ci.yml).
    contexts = {"apps/api/Dockerfile": "", "apps/frontend/Dockerfile": "apps/frontend"}
    sources = []
    for dockerfile, context in contexts.items():
        for line in (REPO_ROOT / dockerfile).read_text(encoding="utf-8").splitlines():
            words = line.split()
            if not words or words[0] not in ("COPY", "ADD") or any(word.startswith("--from=") for word in words):
                continue
            sources += ["/".join(part for part in (context, source.rstrip("/")) if part and part != ".")
                        for source in words[1:-1] if not source.startswith("--")]
    assert len(sources) >= 9 and "transcripts" in sources and "corpus/public" in sources
    assert [source for source in sources if not (packager.is_allowed(source) or packager.is_allowed(source + "/"))] == []


def test_the_tag_comes_from_the_ref_and_a_branch_or_non_semver_tag_is_refused(tmp_path, monkeypatch):
    assert packager.release_tag(None, {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v2.3.4"}) == "v2.3.4"
    assert packager.release_tag("v2.3.4", {}) == "v2.3.4"
    refused = [(None, {}), (None, {"GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "v2.3.4"}), ("2.3.4", {}), ("v2.3", {}),
               ("v2.3.4-rc1", {}), (None, {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "release-1"}),
               ("v2.3.5", {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v2.3.4"})]
    for tag, environ in refused:
        with pytest.raises(packager.PackagingRefused):
            packager.release_tag(tag, environ)
    calls = []
    monkeypatch.setattr(packager, "assert_clean_checkout", lambda root: calls.append("clean"))
    monkeypatch.setattr(packager, "_assert_public_register", lambda: calls.append("register"))
    monkeypatch.setattr(packager, "build", lambda root, out, tag, **options: calls.append((tag, options)) or [])
    out = ["--out", str(tmp_path / "out")]
    # A branch build is refused before anything runs.
    monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    assert packager.main(out) == 1 and calls == []
    # --check names ci-<commit>, after the clean-checkout check and the register precondition (SC-11D-13).
    commit = "a" * 40
    assert packager.main(["--check", "--commit", commit, *out]) == 0
    assert calls == ["clean", "register", (f"ci-{commit}", {"commit": commit, "check": True})]
    assert packager.main(["--check", "--commit", "abc1234", *out]) == 1
    assert packager.main(["--check", "--tag", "v1.0.0", "--commit", commit, *out]) == 2
    assert packager.main(["--commit", commit, *out]) == 2
    # A tag ref names the release.
    calls.clear()
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "v2.3.4")
    assert packager.main(out) == 0 and calls == ["clean", "register", ("v2.3.4", {"commit": None, "check": False})]
    # A dirty checkout is refused before the register precondition runs (PD-120).
    calls.clear()

    def dirty(root):
        raise packager.PackagingRefused("the checkout has uncommitted changes to 1 tracked path(s)")

    monkeypatch.setattr(packager, "assert_clean_checkout", dirty)
    assert packager.main(out) == 1 and calls == []


def test_a_bundle_has_its_sbom_statement_and_checksums(tmp_path):
    root = _repo(tmp_path)
    head = _git(root, "rev-parse", "HEAD").strip()
    # PD-120: an unstaged edit or a staged removal of a tracked file is refused before anything is written, since the
    # scanner, the boundary policy and the register check read the checkout while the bytes come from HEAD.
    (root / "README.md").write_bytes(b"# edited in the working tree, not committed\n")
    with pytest.raises(packager.PackagingRefused, match=r"uncommitted changes to 1 tracked path\(s\), for example README\.md"):
        packager.build(root, tmp_path / "dirty", "v1.2.3")
    _git(root, "checkout", "--", "README.md")
    _git(root, "rm", "-q", "--cached", "docs/guide.md")
    with pytest.raises(packager.PackagingRefused, match=r"uncommitted changes to 1 tracked path\(s\), for example docs/guide\.md"):
        packager.build(root, tmp_path / "dirty", "v1.2.3")
    _git(root, "add", "docs/guide.md")
    # A staged rename is one change, named by its new path (its source path is no second entry).
    _git(root, "mv", "docs/guide.md", "docs/moved.md")
    with pytest.raises(packager.PackagingRefused, match=r"uncommitted changes to 1 tracked path\(s\), for example docs/moved\.md"):
        packager.build(root, tmp_path / "dirty", "v1.2.3")
    _git(root, "mv", "docs/moved.md", "docs/guide.md")
    assert not (tmp_path / "dirty").exists()
    (root / "scratch.txt").write_bytes(b"an untracked file is no change\n")
    outputs = packager.build(root, tmp_path / "out", "v1.2.3")
    assert [path.name for path in outputs] == ["qcai-studio-v1.2.3-code.zip", "qcai-studio-v1.2.3-code.cdx.json",
                                               "qcai-studio-v1.2.3-provenance.intoto.json", "RELEASE_NOTES_v1.2.3.md", "SHA256SUMS.txt"]
    with zipfile.ZipFile(outputs[0]) as archive:
        members = {name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist()}
        assert archive.read("README.md") == CODE_TREE["README.md"]
    assert sorted(members) == sorted(CODE_TREE)
    bom = json.loads(outputs[1].read_text(encoding="utf-8"))
    assert (bom["bomFormat"], bom["specVersion"], bom["metadata"]["component"]["version"]) == ("CycloneDX", "1.5", "v1.2.3")
    assert all(component["type"] == "file" and [hash_["alg"] for hash_ in component["hashes"]] == ["SHA-256"] for component in bom["components"])
    assert {component["name"]: component["hashes"][0]["content"] for component in bom["components"]} == members
    assert len(bom["components"]) == len(members)
    zip_sha256 = hashlib.sha256(outputs[0].read_bytes()).hexdigest()
    statement = json.loads(outputs[2].read_text(encoding="utf-8"))
    assert (statement["_type"], statement["predicateType"]) == ("https://in-toto.io/Statement/v1", "https://slsa.dev/provenance/v1")
    assert statement["subject"] == [{"name": outputs[0].name, "digest": {"sha256": zip_sha256}}]
    assert statement["predicate"]["buildDefinition"]["resolvedDependencies"] == [{"name": "source", "digest": {"gitCommit": head}}]
    assert statement["predicate"]["extension"]["unsigned"] is True
    sums = {name: digest for digest, name in (line.split("  ", 1) for line in outputs[4].read_text(encoding="utf-8").splitlines())}
    assert sums == {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in outputs[:4]}
    notes = outputs[3].read_text(encoding="utf-8")
    assert "Code only; media are not released." in notes and head in notes
    # DI-196: the packager supplies no fingerprint file, so the notes say the licensed-passage scan was not run.
    assert ("passed the boundary scan (private-plane and licensed-volume paths, media, secrets and personal data) before "
            "these notes were written; licensed-passage scan: not run (needs the private fingerprint file; DI-196).") in notes
    assert "licensed passages" not in notes and "licensed-passage scan: passed" not in notes
    assert "licensed-passage scan: passed" in packager.scan_sentence({"passage_scan_result": "pass"})
    assert "not run" in packager.scan_sentence({"passage_scan_result": "not_run"})
    assert "Seeded demo activity" in notes and "fictional audit personas" in notes and "hydrate-assets.sh" not in notes
    # The same commit gives the same zip bytes.
    assert packager.build(root, tmp_path / "again", "v1.2.3")[0].read_bytes() == outputs[0].read_bytes()
    # --commit must be HEAD, and an existing tag must name HEAD.
    with pytest.raises(packager.PackagingRefused, match="not the checkout's HEAD"):
        packager.build(root, tmp_path / "check", "ci-" + "0" * 40, commit="0" * 40, check=True)
    _git(root, "tag", "v1.2.4")
    _git(root, "commit", "-q", "--allow-empty", "-m", "later")
    with pytest.raises(packager.PackagingRefused, match="names another commit than HEAD"):
        packager.build(root, tmp_path / "tagged", "v1.2.4")


def test_a_planted_secret_in_a_tracked_fixture_file_fails_the_build_and_removes_the_bundle(tmp_path):
    token = "gh" + "p_" + "A1b2" * 9
    root = _repo(tmp_path, tracked={"apps/api/tests/fixtures/sample.py": f"VALUE = {token!r}\n".encode("utf-8")})
    out = tmp_path / "out"
    with pytest.raises(RuntimeError, match="failed the boundary scan"):
        packager.build(root, out, "v1.2.3")
    assert sorted(path.name for path in out.iterdir()) == ["boundary-scan.json"]  # no bundle, SBOM, statement or notes
    report = (out / "boundary-scan.json").read_text(encoding="utf-8")
    (scan,) = json.loads(report)["scans"]
    assert _rules(scan["secret_findings"]) == [("apps/api/tests/fixtures/sample.py", 1, "github_token")]
    assert token not in report


def test_the_import_check_and_the_outside_path_list_fail_on_an_unbundled_package(tmp_path):
    root = _repo(tmp_path, tracked={
        "lqs/__init__.py": b"", "lqs/core.py": b"X = 1\n",
        "scripts/uses_lqs.py": b"from lqs.core import X\n",
        "research/data.json": b"{}\n",
        "scripts/names_research.py": (b"from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parents[1]\n"
                                      b"DATA = REPO_ROOT / \"research\" / \"data.json\"\n"),
        # A root variable imported from a sibling module is followed.
        "apps/api/tests/roots.py": b"from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parents[3]\n",
        "apps/api/tests/test_research.py": b"from roots import REPO_ROOT\nOUT = REPO_ROOT / \"research\"\n",
    })
    with pytest.raises(packager.PackagingRefused) as refused:
        packager.build(root, tmp_path / "out", "v1.2.3")
    message = str(refused.value)
    assert message.startswith("3 import or path problem(s)")
    assert "scripts/uses_lqs.py:1: import lqs.core does not resolve inside the bundle" in message
    assert "scripts/names_research.py:3: names 'research/data.json', outside the bundle and not in OUTSIDE_PATHS" in message
    assert "apps/api/tests/test_research.py:2: names 'research'" in message
    # Pinned paths (each with its reason) pass: CODE_TREE's tool names deploy/records.
    assert packager.OUTSIDE_PATHS["deploy"] and all(reason for reason in packager.OUTSIDE_PATHS.values())


def test_a_bare_import_of_a_tracked_module_outside_the_bundle_is_refused(tmp_path):
    # PD-120: a module outside the bundle reached through a sys.path insert would not ship; a standard-library name held by
    # an outside file is not such an import.
    root = _repo(tmp_path, tracked={
        "lqs/ulqs_util.py": b"VALUE = 1\n",
        "lqs/ulqs_pkg/__init__.py": b"VALUE = 3\n",
        "lqs/json.py": b"VALUE = 2\n",
        "scripts/uses_util.py": (b"import sys\nfrom pathlib import Path\n\n"
                                 b"sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lqs'))\nimport ulqs_util\n"
                                 b"from ulqs_pkg import VALUE\n"),
        "scripts/reads_json.py": b"import json\n",
    })
    with pytest.raises(packager.PackagingRefused) as refused:
        packager.build(root, tmp_path / "out", "v1.2.3")
    # A package is named by its directory; the outside lqs/json.py shadows no standard-library import.
    assert str(refused.value) == ("2 import or path problem(s): scripts/uses_util.py:5: import ulqs_util names "
                                  "lqs/ulqs_util.py, a tracked module outside the bundle; scripts/uses_util.py:6: import "
                                  "ulqs_pkg names lqs/ulqs_pkg/__init__.py, a tracked module outside the bundle")


def test_a_worktree_rename_an_r_named_source_and_a_hidden_edit_are_refused(tmp_path):
    root = _repo(tmp_path)
    # An intent-to-add rename is reported in the worktree column (" R", the new path, then its source): one change, by its
    # new path.
    (root / "docs" / "guide.md").rename(root / "docs" / "g2.md")
    _git(root, "add", "-N", "docs/g2.md")
    assert packager.uncommitted_changes(root) == ["docs/g2.md"]
    with pytest.raises(packager.PackagingRefused, match=r"uncommitted changes to 1 tracked path\(s\), for example docs/g2\.md"):
        packager.build(root, tmp_path / "dirty", "v1.2.3")
    _git(root, "rm", "-q", "--cached", "docs/g2.md")
    (root / "docs" / "g2.md").rename(root / "docs" / "guide.md")
    # A source path that starts with R or C (README.md) is the rename's, never an entry of its own, so the entry after it
    # is still read.
    (root / "README.md").rename(root / "README2.md")
    _git(root, "add", "-N", "README2.md")
    (root / "docs" / "guide.md").write_bytes(b"edited\n")
    assert packager.uncommitted_changes(root) == ["README2.md", "docs/guide.md"]
    _git(root, "rm", "-q", "--cached", "README2.md")
    (root / "README2.md").rename(root / "README.md")
    _git(root, "checkout", "--", "docs/guide.md")
    assert packager.uncommitted_changes(root) == [] and packager.hidden_paths(root) == []
    # A tracked file marked assume-unchanged or skip-worktree hides its edits from git status: refused all the same.
    for mark in ("--assume-unchanged", "--skip-worktree"):
        _git(root, "update-index", mark, "docs/guide.md")
        (root / "docs" / "guide.md").write_bytes(b"edited behind the mark\n")
        assert packager.uncommitted_changes(root) == []
        with pytest.raises(packager.PackagingRefused, match=r"marks 1 tracked path\(s\) assume-unchanged or skip-worktree, "
                                                             r"for example docs/guide\.md"):
            packager.build(root, tmp_path / "dirty", "v1.2.3")
        _git(root, "update-index", mark.replace("--", "--no-", 1), "docs/guide.md")
        _git(root, "checkout", "--", "docs/guide.md")
    assert packager.hidden_paths(root) == [] and not (tmp_path / "dirty").exists()


def test_a_sparse_checkout_is_refused_and_the_refusal_names_how_to_end_it(tmp_path):
    # A sparse checkout marks every path it leaves out skip-worktree; clearing one mark (--no-skip-worktree) leaves that
    # file missing, an uncommitted change. `git sparse-checkout disable` restores the files and clears every mark, so
    # the refusal names it, and following it lets the build run. An assume-unchanged mark alone names its own command.
    root = _repo(tmp_path)
    _git(root, "sparse-checkout", "set", "--no-cone", "/apps/")
    assert not (root / "docs" / "guide.md").exists()
    with pytest.raises(packager.PackagingRefused) as refused:
        packager.build(root, tmp_path / "sparse", "v1.2.3")
    message = str(refused.value)
    assert "tracked path(s) assume-unchanged or skip-worktree, for example" in message
    assert "run git sparse-checkout disable" in message
    assert "--no-skip-worktree" not in message and "--no-assume-unchanged" not in message
    _git(root, "sparse-checkout", "disable")
    assert packager.hidden_paths(root) == [] and packager.uncommitted_changes(root) == []
    _git(root, "update-index", "--assume-unchanged", "docs/guide.md")
    with pytest.raises(packager.PackagingRefused) as refused:
        packager.build(root, tmp_path / "assumed", "v1.2.3")
    message = str(refused.value)
    assert "git update-index --no-assume-unchanged" in message and "sparse-checkout" not in message
    # Both marks on one path: both commands, since disabling the sparse checkout leaves the assume-unchanged mark.
    _git(root, "update-index", "--skip-worktree", "docs/guide.md")
    with pytest.raises(packager.PackagingRefused) as refused:
        packager.build(root, tmp_path / "both", "v1.2.3")
    assert "run git sparse-checkout disable" in str(refused.value) and "--no-assume-unchanged" in str(refused.value)
    _git(root, "sparse-checkout", "disable")
    _git(root, "update-index", "--no-assume-unchanged", "docs/guide.md")
    assert packager.hidden_paths(root) == []
    doc = " ".join((packager.__doc__ or "").split())
    assert ("A sparse checkout marks every path it leaves out skip-worktree, so it is refused (`git sparse-checkout "
            "disable` ends it); the refusal names that command for a skip-worktree mark and `git update-index "
            "--no-assume-unchanged` for an assume-unchanged one.") in doc
    assert [path.name for path in packager.build(root, tmp_path / "out", "v1.2.3")][0] == "qcai-studio-v1.2.3-code.zip"


def test_a_bare_import_of_a_namespace_package_outside_the_bundle_is_refused(tmp_path):
    # PEP 420: a directory with no __init__.py outside the bundle is importable by its name through a sys.path insert.
    root = _repo(tmp_path, tracked={
        "lqs/nspkg/mod.py": b"VALUE = 1\n",
        "scripts/uses_ns.py": (b"import sys\nfrom pathlib import Path\n\n"
                               b"sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lqs'))\nimport nspkg.mod\n"),
    })
    with pytest.raises(packager.PackagingRefused) as refused:
        packager.build(root, tmp_path / "out", "v1.2.3")
    assert str(refused.value) == ("1 import or path problem(s): scripts/uses_ns.py:5: import nspkg.mod names "
                                  "lqs/nspkg/mod.py, a tracked module outside the bundle")
    assert "or of a directory that holds one (a PEP 420 namespace package)" in " ".join(packager.__doc__.split())


def test_the_zip_bytes_do_not_depend_on_the_build_platform(tmp_path, monkeypatch):
    # PD-120: zipfile writes create_system 0 on Windows and 3 elsewhere; the packager writes 3 on both.
    blobs = {"README.md": (0o644, b"# synthetic\n"), "scripts/run.sh": (0o755, b"#!/bin/sh\n")}
    for platform in ("win32", "linux"):
        with monkeypatch.context() as patch:
            patch.setattr(sys, "platform", platform)
            packager.write_zip(tmp_path / f"{platform}.zip", blobs)
    assert (tmp_path / "win32.zip").read_bytes() == (tmp_path / "linux.zip").read_bytes()
    with zipfile.ZipFile(tmp_path / "win32.zip") as archive:
        assert [(info.filename, info.create_system, info.external_attr >> 16) for info in archive.infolist()] == [
            ("README.md", 3, 0o100644), ("scripts/run.sh", 3, 0o100755)]


def test_the_code_only_packager_ships_no_media_and_needs_no_media_approval(tmp_path, monkeypatch):
    # SC-11D-26 (replaces test_corpus_catalogue.py's curated-asset refusal): media outside the allow-list are never shipped,
    # and no approval of any media item is needed to build.
    root = _repo(tmp_path, tracked={"Lecture One.mp4": b"synthetic video bytes", "Handout.docx": b"synthetic",
                                    "update_data/Module2.mp4": b"synthetic", "Cover.png": b"\x89PNG\r\n\x1a\n"})
    outputs = packager.build(root, tmp_path / "out", "v1.2.3")
    with zipfile.ZipFile(outputs[0]) as archive:
        names = archive.namelist()
    assert names == sorted(CODE_TREE) and not any(scanner.is_media_name(name, archives=True) for name in names)
    for gone in ("CURATED_VIDEOS", "CURATED_DOCX", "_unapproved_curated_assets", "_assert_public_release_assets_are_approved",
                 "_assert_videos_are_hydrated"):
        assert not hasattr(packager, gone), gone
    source = (REPO_ROOT / "tools" / "package_release.py").read_text(encoding="utf-8")
    assert '"lfs"' not in source and "is_public_asset" not in source
    # The register precondition stays (SC-11D-13): validate_corpus.py --check-public-assets, refused when it fails.
    seen = []
    with monkeypatch.context() as patch:
        patch.setattr(packager.subprocess, "run", lambda argv, **options: seen.append(argv) or SimpleNamespace(returncode=1))
        with pytest.raises(packager.PackagingRefused, match="check-public-assets"):
            packager._assert_public_register()
    assert seen and seen[0][1:] == ["scripts/validate_corpus.py", "--check-public-assets"]
