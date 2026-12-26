"""scripts/check_image_build_sha.py and the CI steps that check the built images and the release bundle (Phase 11 slice
11-D, build plan C9; SC-11D-14, SC-11D-15, SC-11D-25). Mechanism only: no test here is evidence for an AC.

The script's tests build synthetic `docker save` archives laid out as apps/frontend/Dockerfile lays out the image. The CI
tests read ci.yml, and package temporary git repositories checked out as actions/checkout checks out a pull request and a
tag. None builds an image or packages the real tree: CI's own steps do (SC-11D-27).
"""

from __future__ import annotations

import bz2
import gzip
import importlib.util
import io
import json
import lzma
from pathlib import Path
import random
import re
import subprocess
import sys
import tarfile
import zlib

import pytest
import yaml

from app.schemas import VITAL_BUILD_SHA
from test_phase11_releases import _docker_save, _git, _link, _outer_tar, _repo, _tar_bytes, packager

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "check_image_build_sha.py"
_spec = importlib.util.spec_from_file_location("check_image_build_sha", SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER = "89abcdef0123456789abcdef0123456789abcdef"
RECORDED = "fedcba9876543210fedcba9876543210fedcba98"
BROWSER = "app/.next/static/chunks/app/layout-1a2b.js"
SERVER = "app/.next/server/app/status/page.js"
RECORD = "app/.next/server/app/accessibility/page.js"
FILES = {
    "app/server.js": b"server",
    "app/.next/BUILD_ID": b"OW-ckdDAucBxXc76qRQlF",
    SERVER: f'let u="{COMMIT}",v=1;'.encode(),
    RECORD: f'{{commit:"{RECORDED}",buildSha:"{COMMIT}"}}'.encode(),
    BROWSER: f'let p="{COMMIT}";'.encode(),
}


def _config(*stamps: str) -> bytes:
    return json.dumps({"config": {"Env": ["NODE_ENV=production", *stamps]}}).encode()


def _image(tmp_path: Path, files: dict[str, bytes] | None = None, *, config: bytes = _config(f"GIT_SHA={COMMIT}"),
           later: tuple = (), base: tuple = ()) -> Path:
    """A `docker save` archive: the layers below, then one layer with the image's files, then the later layers."""
    layers = [*base, list({**FILES, **(files or {})}.items()), *later]
    return _docker_save(tmp_path / "image.tar", layers, {"config.json": config})


def _record(tmp_path: Path) -> Path:
    # As the generated record is written, with a commit that it names but does not cite as one.
    record = tmp_path / "accessibility-audits.ts"
    record.write_text(f'export const R = {{\n  "commit": "{RECORDED}",\n  "checkout": "{RECORDED}",\n  "note": "{OTHER}"\n}};\n',
                      encoding="utf-8")
    return record


def _directory(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    return info


def _check(tmp_path: Path, image: Path, capsys, commit: str = COMMIT) -> tuple[int, str]:
    """(exit code, what it printed) of the script's main over one archive."""
    code = checker.main(["--image-tar", str(image), "--commit", commit, "--record", str(_record(tmp_path))])
    printed = capsys.readouterr()
    assert (printed.err == "") == (code == 0) and "Traceback" not in printed.err
    return code, printed.out + printed.err


def test_an_image_stamped_with_the_commit_passes_with_the_standard_library_alone(tmp_path):
    # In a process of its own, isolated and without site-packages: exit 0, and the line names each file that holds the
    # commit and each that cites a commit of the accessibility record, whose citations are no build ids in a server file.
    completed = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "--image-tar", str(_image(tmp_path)), "--commit", COMMIT,
                                "--record", str(_record(tmp_path))], capture_output=True, text=True, timeout=120)
    assert (completed.returncode, completed.stderr) == (0, "")
    assert completed.stdout.strip() == (f"image build id: {COMMIT} in GIT_SHA and in {RECORD}, {SERVER}, {BROWSER}; no other build "
                                        f"id in 4 files under app/.next/; commits the accessibility record cites: in {RECORD}")


@pytest.mark.parametrize("files, config, finding", [
    ({}, _config(), f"the image configuration's GIT_SHA is not set, not {COMMIT}"),
    ({}, _config("GIT_SHA=unknown"), f"the image configuration's GIT_SHA is unknown, not {COMMIT}"),
    ({}, _config(f"GIT_SHA=ci-{COMMIT}"), f"the image configuration's GIT_SHA is ci-{COMMIT}, not {COMMIT}"),
    ({}, _config(f"GIT_SHA={COMMIT}", f"GIT_SHA={OTHER}"), f"the image configuration's GIT_SHA is {COMMIT}, {OTHER}, not {COMMIT}"),
    ({BROWSER: b'let p="unknown";'}, None, f"no browser file under app/.next/static/ holds {COMMIT}"),
    ({SERVER: b"", RECORD: b""}, None, f"no server file under app/.next/server/ holds {COMMIT}"),
    ({SERVER: f'{{commit:"{COMMIT}"}}'.encode(), RECORD: b""}, None, f"no server file under app/.next/server/ holds {COMMIT}"),
    ({SERVER: f'let u="{RECORDED}",v=1;'.encode()}, None, f"{SERVER} holds another build id: {RECORDED}"),
    ({SERVER: f'const n=1,commit="new",u=n?commit:"{RECORDED}";'.encode()}, None, f"{SERVER} holds another build id: {RECORDED}"),
    ({SERVER: f'const u = n ? commit : "{RECORDED}";'.encode()}, None, f"{SERVER} holds another build id: {RECORDED}"),
    ({RECORD: FILES[RECORD].replace(COMMIT.encode(), RECORDED.encode())}, None, f"{RECORD} holds another build id: {RECORDED}"),
    ({RECORD: f'{{lastcommit:"{RECORDED}",buildSha:"{COMMIT}"}}'.encode()}, None, f"{RECORD} holds another build id: {RECORDED}"),
    ({RECORD: f'{{commit:"{OTHER}",buildSha:"{COMMIT}"}}'.encode()}, None, f"{RECORD} holds another build id: {OTHER}"),
    ({"app/.next/static/chunks/a.js": f'{{commit:"{RECORDED}"}}'.encode()}, None,
     f"app/.next/static/chunks/a.js holds another build id: {RECORDED}"),
    ({"app/.next/static/chunks/a.js": f"`{OTHER}`".encode()}, None, f"app/.next/static/chunks/a.js holds another build id: {OTHER}"),
    ({"app/.next/static/chunks/a.js": f'"ci-{COMMIT}"'.encode()}, None,
     f"app/.next/static/chunks/a.js holds another build id: ci-{COMMIT}"),
    ({"app/.next/static/chunks/a.js": f'"{RECORDED}"'.encode()}, None, f"app/.next/static/chunks/a.js holds another build id: {RECORDED}"),
    ({"app/.next/server/chunks/1.js": f'"{OTHER}"'.encode()}, None, f"app/.next/server/chunks/1.js holds another build id: {OTHER}"),
    ({"app/.next/routes-manifest.json": f'{{"x":"{OTHER}"}}'.encode()}, None,
     f"app/.next/routes-manifest.json holds another build id: {OTHER}"),
    ({"app/.next/routes-manifest.json": f'{{"x":"{RECORDED}"}}'.encode()}, None,
     f"app/.next/routes-manifest.json holds another build id: {RECORDED}"),
    ({"app/.next/routes-manifest.json": f'{{"commit":"{RECORDED}"}}'.encode()}, None,
     f"app/.next/routes-manifest.json holds another build id: {RECORDED}"),
])
def test_a_missing_or_another_build_id_is_one_finding_and_exit_1(tmp_path, capsys, files, config, finding):
    # Each image breaks one rule and gives exactly that finding: GIT_SHA absent, the Dockerfile's default, prefixed or set
    # twice; no browser or no server file with the commit; another id, the ci- form of the commit included, in a browser, a
    # server or another built file. A commit of the accessibility record is excused only where a server file cites it: not
    # as the build of a page, on the page with the citation included, not as an arm of a conditional, not under another
    # property name, and not in a browser or another built file. A citation is no stamp either, and a cited commit that the record does not hold is a finding.
    image = _image(tmp_path, files, **({"config": config} if config else {}))
    assert _check(tmp_path, image, capsys) == (1, f"image build id: {finding}\n")


def test_only_a_whole_word_of_a_build_id_s_form_counts(tmp_path, capsys):
    # The form is the one the web-vitals API accepts. A server action id (42 hex), a sha256, upper-case hex and a longer
    # word are no build ids: they are no finding, and a longer word that holds the commit does not stand for it.
    assert VITAL_BUILD_SHA.pattern == f"^{checker.BUILD_ID.pattern.decode()}$".replace("(?:", "(")
    words = " ".join((f"00{OTHER}", "ab" * 32, OTHER.upper(), f"x{OTHER}", f"sha-{OTHER}", f"{OTHER}_1", OTHER[:39]))
    assert _check(tmp_path, _image(tmp_path, {"app/.next/static/chunks/a.js": words.encode()}), capsys)[0] == 0
    assert _check(tmp_path, _image(tmp_path, {BROWSER: f'"x{COMMIT}"'.encode()}), capsys) == (
        1, f"image build id: no browser file under app/.next/static/ holds {COMMIT}\n")


def test_the_layers_are_read_as_a_container_sees_them(tmp_path, capsys):
    # A later layer's file or link takes the place of an earlier one, and a whiteout deletes a file, a directory or (the
    # opaque form) what a directory held, so a stale id below is no finding and a commit deleted above is missing. A
    # whiteout never deletes a file of its own layer. A hard link is read; a gzip layer and ./ names are read alike.
    stale = f'"{OTHER}"'.encode()
    chunk = "app/.next/static/chunks/old.js"
    missing = f"image build id: no browser file under app/.next/static/ holds {COMMIT}\n"
    for later in ([(chunk, b"new")], [(chunk + "/a.js", b""), ("app/.next/static/chunks/.wh.old.js", b"")],
                  [("app/.next/static/.wh.chunks", b""), (BROWSER, FILES[BROWSER])],
                  [(BROWSER, FILES[BROWSER]), ("app/.next/static/chunks/.wh..wh..opq", b"")],
                  [_link(chunk, "/dev/null", hard=False)]):
        assert _check(tmp_path, _image(tmp_path, {chunk: stale}, later=(later,)), capsys)[0] == 0, later
    assert _check(tmp_path, _image(tmp_path, base=([(chunk, stale)],), later=([(".wh..wh..opq", b""), *FILES.items()],)), capsys)[0] == 0
    for later in ([(BROWSER, b"")], [("app/.next/static/chunks/app/.wh.layout-1a2b.js", b"")], [("app/.next/.wh.static", b"")]):
        assert _check(tmp_path, _image(tmp_path, later=(later,)), capsys) == (1, missing), later
    linked = [("app/public/old.js", stale), _link(chunk, "app/public/old.js", hard=True)]
    assert _check(tmp_path, _image(tmp_path, later=(linked,)), capsys) == (1, f"image build id: {chunk} holds another build id: {OTHER}\n")
    dotted = [(f"./{name}", data) for name, data in FILES.items()]
    manifest = json.dumps([{"Config": "config.json", "Layers": ["layer.tar"]}]).encode()
    image = _outer_tar(tmp_path / "gzip.tar", {"./manifest.json": manifest, "./config.json": _config(f"GIT_SHA={COMMIT}"),
                                               "./layer.tar": gzip.compress(_tar_bytes(dotted))})
    assert _check(tmp_path, image, capsys)[0] == 0


def test_a_directory_takes_the_place_of_a_file_and_keeps_what_an_earlier_directory_held(tmp_path, capsys):
    # A directory entry, or an entry below the path, makes a file of an earlier layer a directory: the only browser or
    # server stamp there is gone, and so is a stale id. A directory entry over a directory only changes its attributes.
    lone = {RECORD: f'{{commit:"{RECORDED}"}}'.encode()}
    for stamp, kind, folder in ((BROWSER, "browser", "static"), (SERVER, "server", "server")):
        missing = f"image build id: no {kind} file under app/.next/{folder}/ holds {COMMIT}\n"
        for later in ([_directory(stamp + "/")], [_directory(f"./{stamp}")], [(f"{stamp}/a.txt", b"")],
                      [_directory(f"{stamp}/below/")], [(f"{stamp}/.wh.a.txt", b"")]):
            assert _check(tmp_path, _image(tmp_path, lone, later=(later,)), capsys) == (1, missing), (stamp, later)
    chunk = "app/.next/static/chunks/old.js"
    stale = {chunk: f'"{OTHER}"'.encode()}
    assert _check(tmp_path, _image(tmp_path, stale), capsys)[0] == 1
    assert _check(tmp_path, _image(tmp_path, stale, later=([_directory(chunk)],)), capsys)[0] == 0
    refreshed = [_directory(name) for name in ("app", "app/.next/", "app/.next/static", "app/.next/static/chunks/app", "app/.next/server/app/status")]
    assert _check(tmp_path, _image(tmp_path, later=(refreshed,)), capsys)[0] == 0
    assert _check(tmp_path, _image(tmp_path, stale, later=(refreshed,)), capsys)[0] == 1
    assert _check(tmp_path, _image(tmp_path, later=([(BROWSER, FILES[BROWSER]), *refreshed],)), capsys)[0] == 0


def test_the_generated_record_and_the_pages_form_of_a_citation_are_the_ones_the_script_reads():
    # The committed record cites its commits as "commit" and "checkout", and `next build` writes them as minified
    # properties, with or without quotation marks.
    record = (REPO_ROOT / checker.RECORD).read_text(encoding="utf-8")
    cited = set(re.findall(r'^ *"(?:commit|checkout)": "([0-9a-f]{40})",?\r?$', record, re.MULTILINE))
    assert cited and checker.recorded_ids(REPO_ROOT / checker.RECORD) == cited
    for text, citation in ((f'commit:"{COMMIT}"', True), (f'checkout:"{COMMIT}"', True), (f'"commit":"{COMMIT}"', True),
                           (f"'checkout' : '{COMMIT}'", True), (f'buildSha:"{COMMIT}"', False), (f'e.commit:"{COMMIT}"', False),
                           (f'b:n?commit:"{COMMIT}"', False), (f"b:n ? 'checkout' : '{COMMIT}'", False), (f'"commit:"{COMMIT}"', False), (f'commit="{COMMIT}"', False), (f'commit:e,b="{COMMIT}"', False)):
        assert checker.build_ids(f"{{a:1,{text}}}".encode()) == {(COMMIT, citation)}, text


def test_a_stale_file_in_a_later_gzip_stream_is_found_or_the_damaged_layer_refused(tmp_path, capsys):
    # The upper layer replaces the good status page by one of another build, in the second gzip stream of the layer. Read
    # in full it is a finding; with a wrong checksum there the layer is refused, never read as if that file were absent.
    upper = _tar_bytes([("app/r1", b"x"), (SERVER, f'let u="{OTHER}";'.encode())])[:3072]
    streams = gzip.compress(upper[:1024]) + gzip.compress(upper[1024:])
    wrong = streams[:-8] + bytes(byte ^ 0xFF for byte in streams[-8:-4]) + streams[-4:]
    manifest = json.dumps([{"Config": "config.json", "Layers": ["lower.tar", "upper.tar"]}]).encode()
    for data, code, message in ((streams, 1, f"image build id: {SERVER} holds another build id: {OTHER}\n"),
                                (wrong, 2, "image build id error: an input cannot be read (")):
        for pack in (bytes, gzip.compress):
            image = _outer_tar(tmp_path / "image.tar", {"manifest.json": manifest, "config.json": _config(f"GIT_SHA={COMMIT}"),
                                                        "lower.tar": _tar_bytes(list(FILES.items())), "upper.tar": data})
            image.write_bytes(pack(image.read_bytes()))
            result = _check(tmp_path, image, capsys)
            assert result[0] == code and result[1].startswith(message), (code, result)


def test_an_input_that_cannot_be_read_and_a_usage_error_exit_2(tmp_path, capsys):
    # Each damaged compressed layer opens as a tar and fails later, with an error of its own type: EOFError, zlib.error (a
    # deflate block of the invalid type 3), and gzip.BadGzipFile, which only a read to the end raises. bzip2 and xz are
    # refused as they are, because Python drops their damaged later streams without an error.
    layer = _tar_bytes(list(FILES.items()))
    large = _tar_bytes([*FILES.items(), ("app/.next/server/large.js", random.Random(0).randbytes(1 << 20))])
    gzipped = zlib.compressobj(wbits=31)
    gzipped = gzipped.compress(large[:len(large) // 2]) + gzipped.flush(zlib.Z_FULL_FLUSH)
    entry = {"Config": "config.json", "Layers": ["layer.tar"]}
    good = {"manifest.json": json.dumps([entry]).encode(), "config.json": _config(f"GIT_SHA={COMMIT}"), "layer.tar": layer}
    assert _check(tmp_path, _outer_tar(tmp_path / "good.tar", good), capsys)[0] == 0
    broken = {
        "a flat filesystem tar": {"app/server.js": b"x"},
        "an OCI-only layout": {"index.json": b"{}", "oci-layout": b"{}"},
        "two images": {**good, "manifest.json": json.dumps([entry, entry]).encode()},
        "no layer": {**good, "manifest.json": json.dumps([{**entry, "Layers": []}]).encode()},
        "a manifest that is no JSON": {**good, "manifest.json": b"{"},
        "a missing layer": {**good, "manifest.json": json.dumps([{**entry, "Layers": ["other.tar"]}]).encode()},
        "a missing configuration": {**good, "manifest.json": json.dumps([{**entry, "Config": "other.json"}]).encode()},
        "a configuration without Env": {**good, "config.json": b'{"config": {}}'},
        "a layer that is no tar": {**good, "layer.tar": b"not a tar"},
        "a layer cut short by a bad header": {**good, "layer.tar": layer[:1024] + b"\x01" * 512 + layer[1536:]},
        "a gzip layer cut short": {**good, "layer.tar": gzipped},
        "a damaged gzip layer": {**good, "layer.tar": gzipped + b"\xff" * 16},
        "a gzip layer with a wrong checksum": {**good, "layer.tar": gzip.compress(layer)[:-8] + b"\xff" * 8},
        "a bzip2 layer": {**good, "layer.tar": bz2.compress(layer)},
        "an xz layer": {**good, "layer.tar": lzma.compress(layer)},
    }
    for case, files in broken.items():
        code, printed = _check(tmp_path, _outer_tar(tmp_path / "broken.tar", files), capsys)
        assert code == 2 and printed.startswith("image build id error: an input cannot be read (") and printed.count("\n") == 1, case
    image = _outer_tar(tmp_path / "good.tar", {**good, "last.json": b"{}"})
    assert _check(tmp_path, image, capsys)[0] == 0
    with tarfile.open(image) as archive:
        header = archive.getmember("last.json").offset
    outer = image.read_bytes()
    for pack, expected in ((gzip.compress, 0), (bz2.compress, 2), (lzma.compress, 2)):
        image.write_bytes(pack(outer))
        assert _check(tmp_path, image, capsys)[0] == expected, pack
    image.write_bytes(outer[:header] + b"\x01" * 512 + outer[header + 512:])  # the archive itself, after the members it needs
    code, printed = _check(tmp_path, image, capsys)
    assert code == 2 and "the tar was not read to its end" in printed
    assert _check(tmp_path, tmp_path / "absent.tar", capsys)[0] == 2
    assert checker.main(["--image-tar", str(_image(tmp_path)), "--commit", COMMIT, "--record", str(tmp_path / "absent")]) == 2
    for commit in (f"ci-{COMMIT}", COMMIT[:7], COMMIT.upper(), "unknown", ""):
        with pytest.raises(SystemExit) as refused:
            checker.main(["--image-tar", str(image), "--commit", commit])
        assert refused.value.code == 2, commit


def test_the_paths_and_stamps_the_script_reads_are_the_frontend_dockerfile_s():
    # The runner stage puts the standalone server and .next/static under /app and sets GIT_SHA; the builder stage gives the
    # same argument to next build. The default record lies in the source the Dockerfile builds.
    stages = (REPO_ROOT / "apps" / "frontend" / "Dockerfile").read_text(encoding="utf-8").split("\nFROM ")
    builder, runner = stages[-2].splitlines(), stages[-1].splitlines()
    assert "WORKDIR /app" in runner and "ENV GIT_SHA=$GIT_SHA" in runner and "ENV NEXT_PUBLIC_BUILD_SHA=$GIT_SHA" in builder
    assert "COPY --from=builder --chown=qcai:qcai /app/.next/standalone ./" in runner
    assert "COPY --from=builder --chown=qcai:qcai /app/.next/static ./.next/static" in runner
    assert (checker.BUILT, checker.BROWSER, checker.SERVER) == ("app/.next/", "app/.next/static/", "app/.next/server/")
    assert checker.RECORD.as_posix().startswith("apps/frontend/src/") and (REPO_ROOT / checker.RECORD).is_file()


# --- C9: the CI steps ---


def _ci() -> dict[str, dict]:
    return yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]


def test_ci_scans_every_layer_of_both_built_images_and_checks_the_frontend_s_build_id():
    # SC-11D-14, SC-11D-25: in the existing job, the API and the frontend image are built from the Dockerfiles and contexts
    # Cloud Build uses, each stamped with github.sha and no ci- prefix, both archives are scanned in one run, and the
    # frontend archive's build id is compared with the same commit. Nothing in the job may fail unnoticed.
    job = _ci()["api-image-boundary-scan"]
    assert set(job) == {"runs-on", "timeout-minutes", "steps"} and all(set(step) <= {"uses", "with", "run", "if"} for step in job["steps"])
    runs = [step["run"] for step in job["steps"] if "run" in step]
    assert runs[-7:] == [
        "docker build -f apps/api/Dockerfile --build-arg GIT_SHA=${{ github.sha }} -t qcai-api-scan:ci .",
        "docker save qcai-api-scan:ci -o api-image.tar",
        "docker build -f apps/frontend/Dockerfile --build-arg GIT_SHA=${{ github.sha }} -t qcai-frontend-scan:ci apps/frontend",
        "docker save qcai-frontend-scan:ci -o frontend-image.tar",
        "python scripts/scan_boundary.py --image-tar api-image.tar --image-tar frontend-image.tar --report image-boundary-scan.json",
        "cat image-boundary-scan.json || true",
        'python scripts/check_image_build_sha.py --image-tar frontend-image.tar --commit "$GITHUB_SHA"',
    ]
    assert [step["run"] for step in job["steps"] if "if" in step] == ["cat image-boundary-scan.json || true"]


def test_ci_packages_every_pull_request_in_the_required_job_and_the_tag_in_the_release_job():
    # SC-11D-14: one step of api-and-evaluation packages the pull request's merge commit (GITHUB_SHA, which the checkout
    # without a ref checks out) outside the checkout; a refusal fails the step with the packager's code after the report is
    # printed. release-artifacts packages the pushed tag, scans the zip the tag names, then runs the marked test; its
    # checkout uses the action's defaults.
    jobs = _ci()
    packaging = {name: [step for step in job.get("steps", []) if "package_release.py" in str(step.get("run", ""))]
                 for name, job in jobs.items()}
    assert {name: len(steps) for name, steps in packaging.items() if steps} == {"api-and-evaluation": 1, "release-artifacts": 1}
    assert packaging["api-and-evaluation"] == [{"if": "github.event_name == 'pull_request'", "run": (
        'python tools/package_release.py --check --commit "$GITHUB_SHA" --out "$RUNNER_TEMP/release-check" || {\n'
        '  code=$?\n  cat "$RUNNER_TEMP/release-check/boundary-scan.json" || true\n  exit "$code"\n}\n')}]
    checkouts = {name: [step for step in jobs[name]["steps"] if str(step.get("uses", "")).startswith("actions/checkout@")]
                 for name in ("api-and-evaluation", "release-artifacts")}
    assert [step["with"] for step in checkouts["api-and-evaluation"]] == [{"fetch-depth": 0}]
    assert ["with" in step for step in checkouts["release-artifacts"]] == [False]
    assert jobs["release-artifacts"]["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert [step["run"] for step in jobs["release-artifacts"]["steps"][-4:]] == [
        "python tools/package_release.py",
        'python scripts/scan_boundary.py --release-zip "dist/release/qcai-studio-${GITHUB_REF_NAME}-code.zip" '
        "--report release-boundary-scan.json",
        "cat release-boundary-scan.json || true",
        "python -m pytest -q -m release_artifacts apps/api/tests/test_deployment_artifacts.py"]


def _checkout(root: Path, origin: Path, refspec: str, ref: str) -> Path:
    """A depth-1 checkout of one ref, as actions/checkout makes it with its defaults."""
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "fetch", "-q", "--no-tags", "--depth=1", origin.as_uri(), refspec)
    _git(root, "checkout", "-q", "--force", ref)
    return root


def test_the_packager_takes_the_checkouts_that_ci_makes(tmp_path):
    # A pull request: HEAD is the merge commit, so GITHUB_SHA packages it and the head commit of the branch is refused. A
    # tag push, lightweight or annotated, fetched by its commit or by its name: the tag names HEAD, and the zip has the
    # name the release job scans.
    origin = _repo(tmp_path)
    base = _git(origin, "rev-parse", "HEAD").strip()
    _git(origin, "commit", "-q", "--allow-empty", "-m", "head")
    head = _git(origin, "rev-parse", "HEAD").strip()
    merge = _git(origin, "commit-tree", "-p", base, "-p", head, "-m", "merge", "HEAD^{tree}").strip()
    _git(origin, "update-ref", "refs/pull/7/merge", merge)
    root = _checkout(tmp_path / "pull", origin, f"+{merge}:refs/remotes/pull/7/merge", "refs/remotes/pull/7/merge")
    outputs = packager.build(root, tmp_path / "out", f"ci-{merge}", commit=merge, check=True)
    assert outputs[0].name == f"qcai-studio-ci-{merge}-code.zip"
    with pytest.raises(packager.PackagingRefused, match="not the checkout's HEAD"):
        packager.build(root, tmp_path / "out", f"ci-{head}", commit=head, check=True)
    (scan,) = [step["run"] for step in _ci()["release-artifacts"]["steps"] if "--release-zip" in str(step.get("run", ""))]
    scanned = re.search(r'--release-zip "dist/release/([^"/]+)"', scan)[1]
    _git(origin, "tag", "v1.2.3")
    _git(origin, "tag", "-a", "v1.2.4", "-m", "synthetic")
    for number, (tag, refspec) in enumerate((("v1.2.3", f"+{head}:refs/tags/v1.2.3"), ("v1.2.4", f"+{head}:refs/tags/v1.2.4"),
                                             ("v1.2.4", "+refs/tags/v1.2.4:refs/tags/v1.2.4"))):
        root = _checkout(tmp_path / f"tag{number}", origin, refspec, f"refs/tags/{tag}")
        named = packager.release_tag(None, {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": tag})
        assert packager.build(root, tmp_path / "out", named)[0].name == scanned.replace("${GITHUB_REF_NAME}", tag)
