"""Phase 11 slice 11-D: the media category of the boundary scan and code-only releases (design E15, E16, E25; AC-11-5
mechanism only, never evidence that AC-11-5 is met; PD-119, PD-122; SC-11D-21, SC-11D-27).

Every test builds a synthetic tree, image tar or zip, or reads the repository's real ignore files; none walks or scans
the real tree (SC-11D-27): CI scans the real build contexts (api-and-evaluation) and the built API image
(api-image-boundary-scan) as steps.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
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


def test_a_release_zip_with_a_nested_archive_fails(tmp_path):
    nested = ("dist/inner.zip", "backup/site.tar", "backup/site.tgz", "backup/site.tar.gz", "backup/site.7z", "x/y.GZ")
    report = scanner.run(_args(release_zip=[str(_zip(tmp_path / "bundle.zip", {"README.md": b"x", **{n: b"x" for n in nested}}))]))
    (scan,) = report["scans"]
    assert scan["media_paths"] == sorted(nested) and report["media_scan_result"] == "fail"
    # Archives fail in a release bundle only: an image legitimately holds compressed files (PD-119).
    image = _docker_save(tmp_path / "image.tar", [[("usr/share/doc/pkg/changelog.gz", b"x")]])
    assert scanner.run(_args(image_tar=[str(image)]))["media_scan_result"] == "pass"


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


def test_third_party_media_passes_only_at_its_exact_path_with_its_hash(tmp_path):
    # SC-11D-21: exactly one pinned entry, the locked python-docx package's own template, by path suffix and sha256.
    (entry,) = scanner.THIRD_PARTY_MEDIA
    assert entry["path_suffix"] == "site-packages/docx/templates/default.docx" and "SC-11D-21" in entry["reason"]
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
        ([("app/site-packages/docx/templates/default.docx.mp4", template)], "app/site-packages/docx/templates/default.docx.mp4"),
    ):
        scan, report = image_scan(files)
        assert scan["media_paths"] == [failing] and scan["allowed_third_party_media"] == []
        assert report["media_scan_result"] == "fail"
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
