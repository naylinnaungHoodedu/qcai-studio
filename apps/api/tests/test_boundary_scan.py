"""Boundary-scan units (plan Phase 2 task 2.8; spec 3.13; scripts/scan_boundary.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace
import zipfile

import pytest

from app.core.data_planes import glob_match, is_private_plane_path, is_secret_like_name, path_suffixes

REPO_ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("phase2_scan_boundary_units", REPO_ROOT / "scripts" / "scan_boundary.py")
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)


def test_glob_semantics():
    assert glob_match("corpus/private/a/b.txt", "corpus/private/**")
    assert glob_match("x/y/z.private.json", "**/*.private.json") and glob_match("z.private.json", "**/*.private.json")
    assert glob_match("lqs/ratings/r.private.jsonl", "lqs/ratings/*.private.jsonl")
    assert not glob_match("lqs/ratings/deep/r.private.jsonl", "lqs/ratings/*.private.jsonl")
    assert glob_match("dist/release/a.zip", "dist/") and not glob_match("distx/a", "dist/")
    assert not glob_match("update_data/a.docx", "*.docx")  # Docker: "*" stays within one segment


def test_private_plane_paths_are_found_through_every_suffix(tmp_path):
    assert path_suffixes(Path("/app/corpus/private/x"))[-3:] == ["corpus/private/x", "private/x", "x"]
    assert is_private_plane_path("/app/corpus/private/x", Path("/"))
    assert is_private_plane_path(tmp_path / "elsewhere" / "lqs" / "private" / "items.jsonl", tmp_path)
    assert is_private_plane_path(REPO_ROOT / "evaluation" / "reports" / "run.private.json", REPO_ROOT)
    assert not is_private_plane_path(REPO_ROOT / "corpus" / "private" / "README.md", REPO_ROOT)
    assert is_private_plane_path(Path("/srv/copy/corpus/private/README.md"), Path("/srv/other"))  # the exception names one path


def test_dockerignore_is_read_per_context_with_docker_semantics(tmp_path):
    (tmp_path / "update_data").mkdir()
    (tmp_path / "update_data" / "a.docx").write_text("x")
    (tmp_path / "root.docx").write_text("x")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("x")
    (tmp_path / "keep.py").write_text("x")
    (tmp_path / ".dockerignore").write_text("# comment\n/*.docx\n**/node_modules\n", encoding="utf-8")
    files = scanner.walk_context(tmp_path, scanner.dockerignore_patterns(tmp_path / ".dockerignore"))
    assert files == [".dockerignore", "keep.py", "update_data/a.docx"]
    (tmp_path / ".dockerignore").write_text("*.docx\n!root.docx\n", encoding="utf-8")
    with pytest.raises(scanner.DockerIgnoreError):
        scanner.dockerignore_patterns(tmp_path / ".dockerignore")
    # The repository's own ignore files never re-include anything.
    for ignore in (REPO_ROOT / ".dockerignore", REPO_ROOT / "apps" / "frontend" / ".dockerignore"):
        assert scanner.dockerignore_patterns(ignore)


def test_copy_sources_skip_other_stages_and_expand_globs(tmp_path):
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM node AS deps\nCOPY package*.json ./\nCOPY --from=deps /app/node_modules ./node_modules\nCOPY --chown=a:b ./src ./src\nADD app app\n",
        encoding="utf-8",
    )
    sources = scanner.dockerfile_sources(dockerfile)
    assert sources == ["package*.json", "src", "app"]
    files = ["package.json", "package-lock.json", "src/a.ts", "app/b.py", "README.md"]
    assert scanner.image_source_files(files, sources) == ["package.json", "package-lock.json", "src/a.ts", "app/b.py"]
    assert scanner.dockerfile_sources(REPO_ROOT / "apps" / "api" / "Dockerfile") == [
        "apps/api/requirements.lock", "apps/api/app", "corpus/public", "transcripts", "docs/evaluation/phase7/golden_set_v1.json",
        "apps/api/alembic", "apps/api/alembic.ini"]


def test_secret_like_names_are_matched_by_name_and_never_opened(tmp_path):
    for name in (".env", "apps/x/.env.local", "infra/cloudrun/api-production.env.yaml", "deep/dir/.env.production", "service.env"):
        assert is_secret_like_name(name), name
    for name in ("apps/api/app/core/config.py", "next-env.d.ts", "infra/cloudrun/api-production.env.example.yaml"):
        assert not is_secret_like_name(name), name

    def explode():
        raise AssertionError("a secret-like file was opened")

    fingerprints = {"salt": b"s" * 32, "n": 12, "set": frozenset(), "id": "t"}
    hits, scanned, skipped = scanner.passage_hits([(".env", explode), ("ok.md", lambda: b"hello")], fingerprints, scanner.policy())
    assert (hits, scanned, skipped) == ([], 1, 1)


def test_release_zip_namelists_and_the_not_run_wording(tmp_path):
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("apps/api/app/main.py", "x")
        archive.writestr("volumes/book.pdf", "x")
    report = scanner.run(SimpleNamespace(root=str(REPO_ROOT), repo=False, working_tree=False, docker_context=[], release_zip=[str(bundle)], fingerprints=None))
    (scan,) = report["scans"]
    assert scan["entries"] == 2 and scan["licensed_volume_paths"] == ["volumes/book.pdf"]
    assert report["passage_scan"] == {"status": "not_run", "reason": scanner.NOT_RUN_REASON}
    assert "passed" not in scanner.NOT_RUN_REASON and report["passage_scan_result"] == "not_run"
    assert report["path_scan_result"] == "fail"


def _tar_bytes(files: dict[str, bytes]) -> bytes:
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _docker_save(path: Path, layers: list[dict[str, bytes]]) -> Path:
    """A minimal `docker save` archive: manifest.json naming each layer tar, each layer a filesystem tar."""
    import json
    import tarfile
    import io

    files = {f"blobs/sha256/{index:064x}": _tar_bytes(layer) for index, layer in enumerate(layers)}
    manifest = json.dumps([{"Config": "config.json", "RepoTags": ["qcai-api:test"], "Layers": list(files)}]).encode()
    with tarfile.open(path, "w") as archive:
        for name, data in {"manifest.json": manifest, "config.json": b"{}", **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def _args(**extra) -> SimpleNamespace:
    base = dict(root=str(REPO_ROOT), repo=False, working_tree=False, docker_context=[], image_tar=[], release_zip=[], fingerprints=None)
    return SimpleNamespace(**{**base, **extra})


def test_a_built_image_is_scanned_layer_by_layer_including_files_a_later_layer_deletes(tmp_path):
    # Task 2.8 "licensed-passage scans of images and releases": the image itself, not only its build context.
    image = _docker_save(tmp_path / "image.tar", [
        {"app/app/main.py": b"x", "app/corpus/private/volume.txt": b"private", "app/.env": b"NAME=value"},
        {"app/docs/book.pdf": b"%PDF-1.4", "app/corpus/private/.wh.volume.txt": b""},  # deleted later, still shipped
    ])
    report = scanner.run(_args(image_tar=[str(image)]))
    (scan,) = report["scans"]
    assert (scan["target"], scan["format"], scan["layers"]) == ("image", "docker-save", 2)
    assert scan["private_plane_paths"] == ["app/corpus/private/volume.txt"]
    assert scan["licensed_volume_paths"] == ["app/docs/book.pdf"] and scan["secret_like_paths"] == ["app/.env"]
    assert report["path_scan_result"] == "fail" and report["ac_2_7"]["status"] == "fail"

    flat = tmp_path / "export.tar"
    flat.write_bytes(_tar_bytes({"app/app/main.py": b"x", "usr/lib/python3/site.py": b"y"}))
    clean = scanner.run(_args(image_tar=[str(flat)]))
    assert clean["scans"][0]["format"] == "filesystem-tar" and clean["path_scan_result"] == "pass"


def test_the_ac_2_7_block_is_met_only_with_both_halves_over_an_image_and_a_release(tmp_path):
    passage = " ".join(f"licensedword{index}" for index in range(30))
    salt = bytes(range(32))
    fingerprints = tmp_path / "fingerprints.json"
    import json

    fingerprints.write_text(json.dumps({
        "format": scanner.FINGERPRINT_FORMAT, "fingerprint_set_id": "synthetic", "hash": "hmac-sha256-trunc32",
        "salt_hex": salt.hex(), "shingle_words": 12, "fingerprints": sorted(scanner.fingerprint_shingles(passage, salt, 12))}), encoding="utf-8")
    image = tmp_path / "image.tar"
    image.write_bytes(_tar_bytes({"app/app/main.py": b"print('clean')"}))
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("README.md", "A clean readme.")

    partial = scanner.run(_args(release_zip=[str(bundle)]))
    assert partial["ac_2_7"]["status"] == "partial" and partial["passage_scan_result"] == "not_run"
    assert any("D-14" in reason for reason in partial["ac_2_7"]["missing"])
    assert any("--image-tar" in reason for reason in partial["ac_2_7"]["missing"])
    met = scanner.run(_args(image_tar=[str(image)], release_zip=[str(bundle)], fingerprints=str(fingerprints)))
    assert (met["ac_2_7"]["status"], met["ac_2_7"]["missing"]) == ("met", [])
    assert met["ac_2_7"]["targets"] == {"image": 1, "release-zip": 1}

    planted = tmp_path / "planted.tar"
    planted.write_bytes(_tar_bytes({"app/docs/notes.md": f"Intro. {passage} Outro.".encode()}))
    caught = scanner.run(_args(image_tar=[str(planted)], release_zip=[str(bundle)], fingerprints=str(fingerprints)))
    assert caught["passage_scan_result"] == "fail" and caught["ac_2_7"]["status"] == "fail"
    assert [hit["path"] for hit in caught["passage_scan"]["files_with_hits"]] == ["planted.tar:app/docs/notes.md"]
    assert "licensedword" not in json.dumps(caught)


def test_require_flags_turn_a_missing_half_into_a_failure(tmp_path, capsys):
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("README.md", "A clean readme.")
    assert scanner.main(["--release-zip", str(bundle)]) == 0  # nothing found; the report says not_run and partial
    assert scanner.main(["--release-zip", str(bundle), "--require-passage-scan"]) == 1
    assert scanner.main(["--release-zip", str(bundle), "--require-ac-2-7"]) == 1
    assert "AC-2-7 is partial" in capsys.readouterr().err


def _packager():
    spec_ = importlib.util.spec_from_file_location("phase2_package_release", REPO_ROOT / "tools" / "package_release.py")
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    return module


def test_the_release_packager_never_packages_secret_like_private_or_licensed_paths(tmp_path, monkeypatch):
    packager = _packager()
    boundary = packager._boundary()
    for rel in ("apps/frontend/.env.local", "infra/cloudrun/api-production.env.yaml", "apps/frontend/.env.example", ".env",
                "corpus/private/volume.txt", "evaluation/reports/run.private.json", "docs/book.pdf"):
        assert packager._excluded(Path(rel), boundary), rel
    for rel in ("apps/api/app/main.py", "infra/cloudrun/api-production.env.example.yaml", "corpus/private/README.md", "docs/README.md"):
        assert not packager._excluded(Path(rel), boundary), rel

    # Slice 11-D (PD-120): the packager lists tracked files only (git ls-files), then applies the same exclusions: a
    # tracked secret-like file is not packaged, and an untracked .env.local is never even listed.
    tree = tmp_path / "repo"
    tree.mkdir()
    git = ["git", "-c", "user.name=qcai-test", "-c", "user.email=qcai-test", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={tree / '.no-hooks'}"]
    subprocess.run([*git, "init", "-q"], cwd=tree, check=True)
    for rel in ("apps/api/app/main.py", "apps/frontend/.env.local", "infra/cloudrun/web.env.yaml", "infra/cloudrun/deployment.md"):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text("x", encoding="utf-8")
    subprocess.run([*git, "add", "--", "apps/api/app/main.py", "infra/cloudrun/web.env.yaml", "infra/cloudrun/deployment.md"], cwd=tree, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "synthetic"], cwd=tree, check=True)
    monkeypatch.setattr(packager, "REPO_ROOT", tree)
    tracked = packager.tracked_files()
    assert "apps/frontend/.env.local" not in tracked and "infra/cloudrun/web.env.yaml" in tracked
    assert packager.bundle_paths(tracked, boundary) == ["apps/api/app/main.py", "infra/cloudrun/deployment.md"]


def test_the_release_packager_removes_bundles_that_fail_the_boundary_scan(tmp_path):
    packager = _packager()
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("apps/frontend/.env.local", "NAME=value")
    with pytest.raises(RuntimeError, match="failed the boundary scan"):
        packager._scan_bundles([bad], tmp_path / "scan.json")
    assert not bad.exists()
    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("README.md", "clean")
    packager._scan_bundles([good], tmp_path / "scan.json")
    assert good.exists()


def _synthetic_scan(tmp_path):
    import json

    passage = " ".join(f"syntheticword{i}" for i in range(40)).encode()
    salt = bytes(range(32))
    path = tmp_path / "sample.json"
    path.write_text(json.dumps({
        "format": scanner.FINGERPRINT_FORMAT, "hash": "hmac-sha256-trunc32", "fingerprint_set_id": "synthetic",
        "salt_hex": salt.hex(), "shingle_words": 12,
        "fingerprints": sorted(scanner.fingerprint_shingles(passage.decode(), salt, 12)),
    }), encoding="utf-8")
    return str(path), passage


def _assert_partition(counts, expected):
    assert counts["files_listed"] == expected
    assert sum(counts[key] for key in (
        "files_scanned", "skipped_secret_like_files", "files_not_text", "files_not_read",
    )) == expected
    assert counts["files_not_text"] == sum(counts["not_text_by_rule"].values())
    assert counts["files_not_read"] == sum(counts["not_read_by_reason"].values())


def test_every_passage_input_is_counted_once_and_no_unread_input_can_pass(tmp_path, monkeypatch, capsys):
    import json

    fingerprints, _ = _synthetic_scan(tmp_path)

    def unreadable():
        raise OSError("synthetic-private-detail")

    def forbidden():
        pytest.fail("protected member opened")

    entries = [
        ("first.md", lambda: b"clean"), ("empty", lambda: b""), ("lib.so", lambda: b"\x7fELF\x02\x01\x01\x00"),
        ("never-open.key", forbidden), ("private.env", forbidden), ("missing.txt", lambda: None),
        ("error.py", unreadable), ("too-large.txt", lambda: b"x" * 129),
        ("broken.docx", lambda: b"bad"), ("broken.md", lambda: b"\xff\xff"),
        ("unknown.bin", lambda: b"\x00\xfe\x01\xff"),
    ]
    monkeypatch.setattr(scanner, "MAX_SCAN_BYTES", 128)
    monkeypatch.setattr(scanner, "scan_repository", lambda *a: ({
        "target": "repository", "files": len(entries), "private_plane_paths": [], "licensed_volume_paths": [],
        "secret_like_paths": ["private.env"], "fails_on_secret_like": False,
    }, entries))
    output = tmp_path / "report.json"
    assert scanner.main(["--repo", "--fingerprints", fingerprints, "--report", str(output)]) == 1
    captured = capsys.readouterr()
    saved = output.read_text(encoding="utf-8")
    assert all(value not in captured.out + captured.err + saved for value in
               ("never-open.key", "private.env", "synthetic-private-detail", "syntheticword"))
    report = json.loads(saved)
    counts = report["passage_scan"]
    _assert_partition(counts, 11)
    assert counts["files_scanned"] == 2 and counts["skipped_secret_like_files"] == 2
    assert counts["not_text_by_rule"] == {"elf": 1}
    assert counts["not_read_by_reason"] == {"unreadable": 2, "too_large": 1, "extraction_failed": 1, "undecodable": 2}
    assert report["passage_scan_result"] == report["ac_2_7"]["status"] == "fail"


@pytest.mark.parametrize("name,data,reason", [
    ("ordinary.txt", b"\xff", "undecodable"), ("novel", b"\x00\x01\xff", "undecodable"),
    ("broken.docx", b"broken", "extraction_failed"), ("report.gif", b"%PDF-1.4", "unsupported_document"),
    ("report.png", scanner.OLE2_MAGIC, "unsupported_document"), ("report.bmp", b"PK\x03\x04", "archive"),
    ("report.exe", b"SQLite format 3\x00", "database"), ("report.jpg", b"\x1f\x8b", "archive"),
    ("paper.pdf", b"\x7fELF\x02\x01\x01\x00", "unsupported_document"),
    ("nested.zip", b"\x89PNG\r\n\x1a\n", "archive"), ("database.sqlite", b"\x7fELF\x02\x01\x01\x00", "database"),
])
def test_a_single_unread_member_prevents_pass_even_beside_a_clean_file(tmp_path, name, data, reason):
    fingerprints, _ = _synthetic_scan(tmp_path)
    image = tmp_path / "sample.tar"
    image.write_bytes(_tar_bytes({name: data, "other.md": b"clean"}))
    report = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    assert report["passage_scan_result"] == "fail"
    counts = report["passage_scan"]
    _assert_partition(counts, 2)
    assert counts["files_scanned"] == counts["files_not_read"] == 1
    assert counts["not_read_by_reason"] == {reason: 1}


def test_only_reviewed_binary_signatures_are_exempt_and_other_names_cannot_hide_text(tmp_path):
    import importlib.util

    fingerprints, passage = _synthetic_scan(tmp_path)
    image = tmp_path / "things.tar"
    members = {
        "bin/tool": b"\x7fELF\x02\x01\x01\x00", "data": b"\x89PNG\r\n\x1a\n",
        "cache": importlib.util.MAGIC_NUMBER + bytes(12), "font": b"wOF2" + bytes(24),
        "America/Test": b"TZif2" + bytes(39), "pkg/METADATA": b"some text",
    }
    image.write_bytes(_tar_bytes(members))
    clean = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    _assert_partition(clean["passage_scan"], 6)
    assert clean["passage_scan_result"] == "pass"
    assert clean["passage_scan"]["not_text_by_rule"] == {"elf": 1, "png": 1, "python_bytecode": 1, "woff2": 1, "tzif": 1}
    masks = {"README": passage, "foo.so": passage, "text.png": passage, "thing.new": passage,
             "font.woff": passage, "utf16": passage.decode().encode("utf-16")}
    image.write_bytes(_tar_bytes(masks))
    planted = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    assert planted["passage_scan_result"] == "fail"
    assert planted["passage_scan"]["files_scanned"] == len(masks)
    assert [hit["path"] for hit in planted["passage_scan"]["files_with_hits"]] == ["things.tar:" + n for n in masks]


def test_duplicate_zip_and_repeated_layer_members_use_each_members_bytes(tmp_path):
    import io
    import json
    import tarfile

    fingerprints, passage = _synthetic_scan(tmp_path)
    bundle = tmp_path / "two.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("same.txt", passage)
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("same.txt", "clean")
    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode="w") as archive:
        for data in (passage, b"clean"):
            member = tarfile.TarInfo("same.txt")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    image = tmp_path / "two.tar"
    image.write_bytes(_tar_bytes({"manifest.json": json.dumps([{"Layers": ["one", "two"]}]).encode(),
                                  "one": layer.getvalue(), "two": _tar_bytes({"same.txt": b"also clean"})}))
    report = scanner.run(_args(image_tar=[str(image)], release_zip=[str(bundle)], fingerprints=fingerprints))
    assert report["passage_scan_result"] == "fail"
    assert [hit["path"] for hit in report["passage_scan"]["files_with_hits"]] == ["two.tar:same.txt", "same.txt"]
    _assert_partition(report["passage_scan"], 5)
    for scan, total in zip(report["scans"], (3, 2), strict=True):
        _assert_partition(scan["passage_counts"], total)
        assert scan.get("files", scan.get("entries")) == total


def test_secret_locations_are_bounded_and_public_outputs_disclose_no_names(tmp_path, capsys):
    import json

    fingerprints, _ = _synthetic_scan(tmp_path)
    image = tmp_path / "safe.tar"
    names = [f"hidden-{i}.env" for i in range(25)]
    image.write_bytes(_tar_bytes({"first.txt": b"clean", **dict.fromkeys(names, b"private-marker")}))
    for enabled in (False, True):
        output = tmp_path / "report.json"
        extra = ["--fingerprints", fingerprints] if enabled else []
        assert scanner.main(["--image-tar", str(image), "--report", str(output), *extra]) == 1
        captured = capsys.readouterr()
        saved = output.read_text(encoding="utf-8")
        assert "hidden-" not in captured.out + captured.err + saved and "private-marker" not in captured.out + saved
        for report in (json.loads(saved), json.loads(captured.out)):
            counts = report["passage_counts"]
            _assert_partition(counts, 26)
            assert counts["skipped_secret_like_files"] == 25
            assert counts["secret_like_positions"] == [{"kind": "secret_like", "target": 1, "position": i} for i in range(2, 22)]
            assert counts["secret_like_positions_omitted"] == 5
            assert counts["files_scanned"] == int(enabled)
        if not enabled:
            assert json.loads(saved)["passage_scan"] == {"status": "not_run", "reason": scanner.NOT_RUN_REASON}


def test_unreadable_target_never_echoes_its_path(tmp_path, capsys):
    assert scanner.main(["--image-tar", str(tmp_path / "private-marker.env")]) == 2
    captured = capsys.readouterr()
    assert "private-marker" not in captured.err + captured.out


def test_file_reader_bounds_apply_to_real_members_and_do_not_treat_links_as_text(tmp_path, monkeypatch):
    fingerprints, _ = _synthetic_scan(tmp_path)
    context = tmp_path / "context"
    context.mkdir()
    (context / "oversize.txt").write_bytes(b"b" * 33)
    (context / "exact.txt").write_bytes(b"a" * 32)
    (context / "link.txt").write_bytes(b"text")
    real_is_link = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path.name == "link.txt" or real_is_link(path))
    bundle = tmp_path / "sample.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("large.py", b"x" * 33)
    image = tmp_path / "sample.tar"
    image.write_bytes(_tar_bytes({"big": b"y" * 33}))
    monkeypatch.setattr(scanner, "MAX_SCAN_BYTES", 32)
    report = scanner.run(_args(root=str(tmp_path), docker_context=["context/Dockerfile:context"],
                               image_tar=[str(image)], release_zip=[str(bundle)], fingerprints=fingerprints))
    _assert_partition(report["passage_counts"], 5)
    assert report["passage_counts"]["not_read_by_reason"] == {"unreadable": 1, "too_large": 3}
    assert report["passage_counts"]["files_scanned"] == 1
    assert report["passage_scan_result"] == "fail"


def test_a_valid_word_document_is_scanned_and_a_renamed_one_is_never_exempt(tmp_path):
    import io
    from docx import Document

    fingerprints, passage = _synthetic_scan(tmp_path)
    doc = Document()
    doc.add_paragraph("A short preface")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = passage.decode()
    buf = io.BytesIO()
    doc.save(buf)
    image = tmp_path / "archive.tar"
    image.write_bytes(_tar_bytes({"one.docx": buf.getvalue(), "two.jpg": buf.getvalue()}))
    report = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    _assert_partition(report["passage_scan"], 2)
    assert report["passage_scan"]["files_with_hits"][0]["path"] == "archive.tar:one.docx"
    assert report["passage_scan"]["not_read_by_reason"] == {"archive": 1}


def test_sensitive_outer_layer_is_refused_without_printing_or_opening_its_name(tmp_path, monkeypatch, capsys):
    import json
    import tarfile

    hidden = "private-marker.env"
    image = tmp_path / "image.tar"
    image.write_bytes(_tar_bytes({"manifest.json": json.dumps([{"Layers": [hidden]}]).encode(),
                                  hidden: _tar_bytes({"inside.txt": b"not read"})}))
    real = tarfile.TarFile.extractfile

    def watched(archive, member):
        assert getattr(member, "name", member) != hidden
        return real(archive, member)

    monkeypatch.setattr(tarfile.TarFile, "extractfile", watched)
    assert scanner.main(["--image-tar", str(image)]) == 2
    assert hidden not in capsys.readouterr().err


def test_each_layer_and_each_target_has_a_stable_neutral_position(tmp_path, capsys):
    import json

    fingerprints, _ = _synthetic_scan(tmp_path)
    image = _docker_save(tmp_path / "image.tar", [{"clean": b"one", "hidden-a.env": b"skip"},
                                                  {"clean": b"two", "hidden-b.env": b"skip"}])
    bundle = tmp_path / "files.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("hidden-c.env", b"skip")
        archive.writestr("last.txt", b"three")
    out = tmp_path / "out.json"
    assert scanner.main(["--image-tar", str(image), "--release-zip", str(bundle),
                         "--fingerprints", fingerprints, "--report", str(out)]) == 1
    saved = out.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "hidden-" not in saved + captured.out + captured.err
    counts = json.loads(saved)["passage_counts"]
    _assert_partition(counts, 6)
    assert counts["secret_like_positions"] == [
        {"kind": "secret_like", "target": 1, "position": 2},
        {"kind": "secret_like", "target": 1, "position": 4},
        {"kind": "secret_like", "target": 2, "position": 1},
    ]
    assert counts["files_scanned"] == counts["skipped_secret_like_files"] == 3


@pytest.mark.parametrize("target", ["context", "image"])
def test_media_headers_are_checked_under_key_like_names_without_fingerprints(tmp_path, monkeypatch, target):
    name = "lecture.key"
    mp4 = b"\x00\x00\x00\x18ftypisom"
    if target == "context":
        # A virtual directory entry and a stubbed header, never an actual key file.
        monkeypatch.setattr(scanner, "walk_context", lambda *_: [name])
        monkeypatch.setattr(scanner, "_head_of_file", lambda path: mp4 if path.name == name else None)
        args = _args(root=str(tmp_path), docker_context=["Dockerfile:."])
    else:
        image = tmp_path / "media.tar"
        image.write_bytes(_tar_bytes({name: mp4}))
        args = _args(image_tar=[str(image)])
    result = scanner.run(args)
    assert result["media_scan_result"] == "fail"
    assert result["scans"][0]["media_content"] == [{"path": name, "kind": "mp4"}]
    assert result["passage_counts"]["skipped_secret_like_files"] == 1


@pytest.mark.parametrize("name,header,reason", [
    ("a.mdb", b"", "database"), ("a.accdb", b"", "database"),
    ("binary.mdb", b"\x00\x01\x00\x00Standard Jet DB", "database"),
    ("binary.accdb", b"\x00\x01\x00\x00Standard ACE DB", "database"),
    ("jet", b"\x00\x01\x00\x00Standard Jet DB", "database"),
    ("ace", b"\x00\x01\x00\x00Standard ACE DB", "database"),
    ("x.md", b"\x89PNG\r\n\x1a\n", "undecodable"),
    ("x.exe", b"MZ", "undecodable"),
    ("x.pyc", b"\xf3\r\r\n\x07" + bytes(11), "undecodable"),
    ("x.audio", b"RIFF\xff\0\0\0WAVE", "undecodable"),
    ("x", b"{\\rtf1 ", "unsupported_document"),
    ("x.br", b"", "archive"), ("x.npz", b"", "archive"),
    ("latin.txt", b"", "undecodable"), ("esc.txt", b"", "undecodable"),
])
def test_an_unread_member_has_the_exact_reason_and_keeps_any_recoverable_hit(tmp_path, name, header, reason):
    fingerprints, passage = _synthetic_scan(tmp_path)
    suffix = {"x.exe": b"\xff", "latin.txt": b"\xe9", "esc.txt": b"\x1b[0m"}.get(name, b"")
    image = tmp_path / "input.tar"
    image.write_bytes(_tar_bytes({name: header + passage + suffix}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    assert result["passage_scan_result"] == "fail"
    counts = result["passage_scan"]
    _assert_partition(counts, 1)
    assert counts["not_read_by_reason"] == {reason: 1} and counts["files_scanned"] == 0
    assert len(counts["files_with_hits"]) == int(reason == "undecodable" or name in {"a.mdb", "a.accdb"})


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_unmarked_utf16_in_either_order_is_text(tmp_path, encoding):
    fingerprints, passage = _synthetic_scan(tmp_path)
    image = tmp_path / "unicode.tar"
    image.write_bytes(_tar_bytes({"message": passage.decode().encode(encoding)}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    counts = result["passage_scan"]
    _assert_partition(counts, 1)
    assert result["passage_scan_result"] == "fail"
    assert counts["files_scanned"] == 1 and len(counts["files_with_hits"]) == 1


def _zip_data(parts):
    import io

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name, data in parts.items():
            bundle.writestr(name, data)
    return stream.getvalue()


@pytest.mark.parametrize("signature", [b"\x7fELF\x02\x01\x01\x00", b"\x89PNG\r\n\x1a\n"])
def test_an_attached_zip_defeats_the_binary_exemption(tmp_path, signature):
    fingerprints, passage = _synthetic_scan(tmp_path)
    image = tmp_path / "binary.tar"
    image.write_bytes(_tar_bytes({"program": signature + _zip_data({"block": passage})}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    assert result["passage_scan_result"] == "fail"
    assert result["passage_scan"]["not_read_by_reason"] == {"archive": 1}


@pytest.mark.parametrize("two_targets", [False, True])
def test_failing_names_take_priority_with_one_limit_across_targets(tmp_path, two_targets):
    data = {f"simulated-{n}.pem": b"placeholder" for n in range(25)}
    image = tmp_path / "priority.tar"
    failure = {"app/prod.env": b"placeholder"}
    if two_targets:
        second = tmp_path / "next.tar"
        second.write_bytes(_tar_bytes(failure))
        targets = [str(image), str(second)]
    else:
        data.update(failure)
        targets = [str(image)]
    image.write_bytes(_tar_bytes(data))
    report = scanner.run(_args(image_tar=targets))
    assert report["path_scan_result"] == "fail"
    counts = report["passage_counts"]
    _assert_partition(counts, 26)
    assert counts["secret_like_positions_omitted"] == 6
    assert counts["secret_like_positions"] == [
        {"kind": "secret_like", "target": 2 if two_targets else 1, "position": 1 if two_targets else 26},
        *({"kind": "key_file", "target": 1, "position": i} for i in range(1, 20)),
    ]


def test_the_console_summary_discloses_the_unbound_tar_and_counts_repeat_paths(tmp_path, capsys):
    import json

    image = _docker_save(tmp_path / "layers.tar", [{"same": b"first"}, {"same": b"second"}])
    result = scanner.run(_args(image_tar=[str(image)]))
    scan, = result["scans"]
    assert scan["files"] == 2 and scan["unique_files"] == 1
    assert scanner.main(["--image-tar", str(image)]) == 0
    report = json.loads(capsys.readouterr().out)
    target, = report["targets"].values()
    assert target["image_digest"] == "not bound" and isinstance(report["ac_2_7"], str)


def _linked_image(tmp_path, *, links, layers, extra=(), link_manifest=False):
    import io
    import json
    import tarfile

    image = tmp_path / "linked.tar"
    raw = json.dumps([{"Layers": layers}]).encode()
    with tarfile.open(image, "w") as archive:
        files = [("source.json" if link_manifest else "manifest.json", raw),
                 ("base/layer.tar", _tar_bytes({"one": b"first"})), *extra]
        for name, data in files:
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        if link_manifest:
            links = [*links, ("manifest.json", "source.json", "symlink")]
        for name, target, kind in links:
            entry = tarfile.TarInfo(name)
            entry.type = {"symlink": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE, "folder": tarfile.DIRTYPE}[kind]
            entry.linkname = target
            archive.addfile(entry)
    return image


@pytest.mark.parametrize("kind", ["symlink", "hard"])
def test_manifest_layer_links_resolve_in_archive_once(tmp_path, kind):
    destination = "../base/layer.tar" if kind == "symlink" else "base/layer.tar"
    image = _linked_image(tmp_path, links=[("copies/alias", destination, kind)],
                          layers=["copies/alias", "base/layer.tar"])
    result = scanner.run(_args(image_tar=[str(image)]))
    scan, = result["scans"]
    assert (scan["layers"], scan["files"], scan["unique_files"]) == (1, 1, 1)


@pytest.mark.parametrize("kind,target", [
    ("symlink", "../../escape"), ("symlink", "/base/layer.tar"), ("symlink", "../missing"),
    ("symlink", "../copies/alias"), ("symlink", "../restricted.env"), ("folder", ""),
    ("hard", "copies/alias"), ("hard", "../escape"), ("hard", "restricted.env"),
])
def test_manifest_layer_refuses_an_unsafe_or_unreadable_link(tmp_path, capsys, monkeypatch, kind, target):
    import tarfile

    image = _linked_image(tmp_path, links=[("copies/alias", target, kind)], layers=["copies/alias"],
                          extra=[("restricted.env", _tar_bytes({"one": b"first"}))])
    original = tarfile.TarFile.extractfile

    def checked(self, member):
        assert getattr(member, "name", member) != "restricted.env"
        return original(self, member)

    monkeypatch.setattr(tarfile.TarFile, "extractfile", checked)
    assert scanner.main(["--image-tar", str(image)]) == 2
    captured = capsys.readouterr()
    assert "restricted.env" not in captured.err + captured.out


def test_linked_manifest_and_duplicate_normalized_names_fail_without_echo(tmp_path, capsys):
    image = _linked_image(tmp_path, links=[], layers=["base/layer.tar"], link_manifest=True)
    assert scanner.main(["--image-tar", str(image)]) == 2
    capsys.readouterr()
    image.write_bytes(_tar_bytes({"unprinted-marker": b"abc", "./unprinted-marker": b"def"}))
    assert scanner.main(["--image-tar", str(image)]) == 2
    captured = capsys.readouterr()
    assert "unprinted-marker" not in captured.err + captured.out


def test_protected_outer_input_and_report_are_refused_before_io(tmp_path, monkeypatch, capsys):
    # Model a valid ZIP under a protected name without creating or opening such a file.
    import io

    safe = tmp_path / "public.zip"
    data = _zip_data({"example.txt": b"example"})
    safe.write_bytes(data)
    dest = tmp_path / "x.env"
    attempted = []
    real_zip = zipfile.ZipFile
    real_write = Path.write_text

    def virtual_zip(path, *args, **kwargs):
        if path == dest:
            attempted.append("input")
            return real_zip(io.BytesIO(data), *args, **kwargs)
        return real_zip(path, *args, **kwargs)

    def deny_output(self, *args, **kwargs):
        if self == dest:
            attempted.append("output")
            raise ValueError("refused")
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(zipfile, "ZipFile", virtual_zip)
    monkeypatch.setattr(Path, "write_text", deny_output)
    assert scanner.main(["--release-zip", str(safe), "--report", str(dest)]) == 2
    assert scanner.main(["--release-zip", str(dest)]) == 2
    captured = capsys.readouterr()
    assert attempted == [] and not dest.exists() and dest.name not in captured.err + captured.out


def test_a_release_zip_has_one_open_and_is_closed_after_passage_reads(tmp_path, monkeypatch):
    fingerprints, _ = _synthetic_scan(tmp_path)
    path = tmp_path / "bundle.zip"
    path.write_bytes(_zip_data({f"block{i}.js": b"text" for i in range(12)}))
    opened = []
    original = zipfile.ZipFile

    def checked(source, *args, **kwargs):
        obj = original(source, *args, **kwargs)
        if source == path:
            opened.append(obj)
        return obj

    monkeypatch.setattr(zipfile, "ZipFile", checked)
    result = scanner.run(_args(release_zip=[str(path)], fingerprints=fingerprints))
    assert result["passage_counts"]["files_scanned"] == 12
    assert len(opened) == 1 and opened[0].fp is None


def _word_xml(body):
    return ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>").encode()


@pytest.mark.parametrize("part,tag", [
    ("header1", "r"), ("footer1", "r"), ("footnotes", "r"), ("comments", "r"), ("endnotes", "r"),
    ("document", "ins"), ("document", "sdt"), ("document", "moveTo"), ("document", "moveFrom"),
    ("document", "del"), ("document", "txbxContent"),
])
def test_all_word_parts_and_nested_paragraphs_reach_the_scan(tmp_path, part, tag):
    fingerprints, passage = _synthetic_scan(tmp_path)
    paragraph = "<w:p><w:r><w:t>Clean.</w:t></w:r></w:p>"
    text = passage.decode()
    element = "delText" if tag == "del" else "t"
    node = f"<w:{element}>{text}</w:{element}>"
    if tag == "txbxContent":
        node = f"<w:p><w:r>{node}</w:r></w:p>"
    parts = {"word/document.xml": _word_xml(paragraph)}
    parts[f"word/{part}.xml"] = _word_xml(f"<w:p><w:{tag}>{node}</w:{tag}></w:p>")
    image = tmp_path / "document.tar"
    image.write_bytes(_tar_bytes({"example.docx": _zip_data(parts)}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    counts = result["passage_scan"]
    assert result["passage_scan_result"] == "fail"
    assert counts["files_scanned"] == len(counts["files_with_hits"]) == 1


def test_word_revisions_are_separate_readings_and_box_text_is_not_duplicated():
    xml = _word_xml(
        "<w:p><w:r><w:t>One</w:t><w:tab/></w:r>"
        "<w:del><w:r><w:delText>old</w:delText></w:r></w:del>"
        "<w:ins><w:r><w:t>new</w:t></w:r></w:ins>"
        "<w:txbxContent><w:p><w:r><w:t>box</w:t></w:r></w:p></w:txbxContent>"
        "<w:r><w:br/><w:t>two</w:t><w:cr/><w:t>three</w:t></w:r></w:p>"
    )
    text = scanner._text_of("sample.docx", _zip_data({"word/document.xml": xml}))
    assert text.splitlines() == ["One new two three", "box", "One old two three", "box"]


@pytest.mark.parametrize("fault", ["empty", "embedded", "oversized", "altChunk", "malformed", "doctype", "clean"])
def test_word_coverage_refuses_unexamined_parts_and_bounds_unpacked_size(tmp_path, monkeypatch, fault):
    fingerprints, _ = _synthetic_scan(tmp_path)
    body = "" if fault == "empty" else "<w:p><w:r><w:t>" + "a" * 4096 + "</w:t></w:r></w:p>"
    parts = {"word/document.xml": _word_xml(body)}
    if fault == "embedded":
        parts["word/embeddings/object.bin"] = b"unknown"
    elif fault == "altChunk":
        parts["word/alternative.html"] = b"unknown"
    elif fault == "malformed":
        parts["word/footnotes.xml"] = b"<invalid"
    elif fault == "doctype":
        parts["word/document.xml"] = b'<!DOCTYPE w [<!ENTITY a "x">]>' + parts["word/document.xml"]
    elif fault == "clean":
        parts.update({"word/media/image1.png": b"\x89PNG\r\n\x1a\n\xff", "word/fonts/font1.odttf": b"\xff\x00",
                      "word/_rels/document.xml.rels": b"<Relationships/>"})
    data = _zip_data(parts)
    if fault == "oversized":
        assert len(data) < sum(len(value) for value in parts.values())
        monkeypatch.setattr(scanner, "MAX_SCAN_BYTES", len(data) + 1)
    image = tmp_path / "word.tar"
    image.write_bytes(_tar_bytes({"sample.docx": data}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    counts = result["passage_scan"]
    _assert_partition(counts, 1)
    if fault == "clean":
        assert result["passage_scan_result"] == "pass" and counts["files_scanned"] == 1
    else:
        assert result["passage_scan_result"] == "fail" and counts["not_read_by_reason"] == {"extraction_failed": 1}


@pytest.mark.parametrize("version", ["current", "previous"])
def test_only_one_side_of_a_tracked_replacement_contains_the_whole_passage(tmp_path, version):
    fingerprints, passage = _synthetic_scan(tmp_path)
    words = passage.decode().split()
    # Each fragment is shorter than the 12-word shingle. Only one complete reading reconstructs it.
    fragments = []
    for i in range(0, len(words), 4):
        text = " ".join(words[i:i+4])
        if i % 8 == 0:
            fragments.append(f"<w:r><w:t>{text} </w:t></w:r>")
        else:
            new, old = (text, "changed") if version == "current" else ("changed", text)
            fragments.append(f"<w:del><w:r><w:delText>{old} </w:delText></w:r></w:del>"
                             f"<w:ins><w:r><w:t>{new} </w:t></w:r></w:ins>")
    xml = _word_xml("<w:p>" + "".join(fragments) + "</w:p>")
    image = tmp_path / "tracked.tar"
    image.write_bytes(_tar_bytes({"revised.docx": _zip_data({"word/document.xml": xml})}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    counts = result["passage_scan"]
    assert result["passage_scan_result"] == "fail" and counts["files_scanned"] == 1
    assert len(counts["files_with_hits"]) == 1


def _word_scan(tmp_path, parts, fingerprints):
    image = tmp_path / "parts.tar"
    image.write_bytes(_tar_bytes({"sample.docx": _zip_data(parts)}))
    result = scanner.run(_args(image_tar=[str(image)], fingerprints=fingerprints))
    counts = result["passage_scan"]
    _assert_partition(counts, 1)
    assert counts["files_scanned"] == 1 and counts["files_not_read"] == 0
    assert len(counts["files_with_hits"]) == int(result["passage_scan_result"] == "fail")
    return result["passage_scan_result"]


@pytest.mark.parametrize("edit", ["<w:ins><w:r><w:t> zz</w:t></w:r></w:ins>",
                                  "<w:del><w:r><w:delText> zz</w:delText></w:r></w:del>"])
def test_a_passage_across_short_edited_paragraphs_is_found(tmp_path, edit):
    fingerprints, passage = _synthetic_scan(tmp_path)
    words = passage.decode().split()
    body = "".join(f"<w:p><w:r><w:t>{' '.join(words[i:i + 4])}</w:t></w:r>{edit}</w:p>"
                   for i in range(0, len(words), 4))
    assert _word_scan(tmp_path, {"word/document.xml": _word_xml(body)}, fingerprints) == "fail"


def test_an_insertion_that_was_later_deleted_is_read(tmp_path):
    fingerprints, passage = _synthetic_scan(tmp_path)
    body = ("<w:p><w:r><w:t>Clean.</w:t></w:r></w:p><w:p><w:ins><w:del><w:r><w:delText>" + passage.decode()
            + "</w:delText></w:r></w:del></w:ins></w:p>")
    assert _word_scan(tmp_path, {"word/document.xml": _word_xml(body)}, fingerprints) == "fail"


@pytest.mark.parametrize("name", ["document.xml", "document2.xml"])
@pytest.mark.parametrize("contains_passage", [False, True])
def test_the_main_part_may_be_numbered(tmp_path, name, contains_passage):
    fingerprints, passage = _synthetic_scan(tmp_path)
    text = passage.decode() if contains_passage else "Clean."
    body = _word_xml(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>")
    assert _word_scan(tmp_path, {"word/" + name: body}, fingerprints) == ("fail" if contains_passage else "pass")


def test_moved_text_and_word_separators_are_read():
    xml = _word_xml("<w:p><w:moveFrom><w:r><w:t>gone</w:t></w:r></w:moveFrom><w:moveTo><w:r><w:t>came</w:t></w:r></w:moveTo>"
                    "<w:r><w:noBreakHyphen/><w:t>a</w:t><w:ptab/><w:t>b</w:t></w:r></w:p>")
    text = scanner._text_of("sample.docx", _zip_data({"word/document.xml": xml}))
    assert text.splitlines() == ["came a b", "gone a b"]


def test_an_input_error_never_prints_the_exception_text(tmp_path, capsys):
    image = _linked_image(tmp_path, links=[], layers=["unprinted-marker"])
    assert scanner.main(["--image-tar", str(image)]) == 2
    captured = capsys.readouterr()
    assert "unprinted-marker" not in captured.err + captured.out
