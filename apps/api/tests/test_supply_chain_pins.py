"""The supply-chain pin checker (Phase 11 design E17a, E17h; AC-11-6, plan task 5): scripts/check_supply_chain_pins.py.

Planted fixture trees under tmp_path prove each rule fails (a tag pin, a SHA pin without its version comment, a floating
FROM, service image or Cloud Build step image, a docker:// reference without a digest, a :latest image reference under
infra/) and that what the rules allow passes (a reusable workflow of the repository, a stage alias and scratch, Cloud Build `images:` outputs,
Markdown, comments, secret version aliases, the quarantined infra/k8s/). The checker never opens an environment or secret
file. The real tree passes with an empty exemption list (slice 11-E's pin rewrite, E17h), each action and tag has one
SHA in every workflow, no Cloud Build step image carries `:latest` text, CI runs the check in a required job, every
tracked Dockerfile is checked, and every workflow's `docker run` runs its job's service image, digest included.
Engineering default (not E17a coverage): no workflow, not only ci.yml, names a path outside the checkout or a narrative
phrase.

--prove and --discover (E17b, E17g) run against recorded `git ls-remote` and `docker buildx imagetools inspect` output
(the process call replaced; no test touches the network): the proof accepts the peeled commit of an annotated tag and
fails on another commit, a missing tag or a missing digest, and inspects every digest-pinned image; discovery reports
named references with no exemption list and writes no file; every process argv is on the two-prefix allow-list and
--check starts none; the cloud-write gate classes the script as execute-capable with no cloud write; CI runs the proof
after the pin check, and no workflow keeps the one-off discovery job or any other `--discover` run.
"""

import ast
import builtins
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

from test_cloud_write_gate import Script, classify, gate, is_cloud_write, text_write_commands
from test_phase3_docs import NARRATIVE
from test_python_sources import OUTSIDE_NAMES, SKIPPED_PARTS, _names_a_path_outside

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("check_supply_chain_pins", REPO_ROOT / "scripts" / "check_supply_chain_pins.py")
checker = importlib.util.module_from_spec(_spec)
sys.modules["check_supply_chain_pins"] = checker  # dataclasses looks the module up while building its classes
_spec.loader.exec_module(checker)

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOWS / "ci.yml"
SHA = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "ab" * 32
README = "# quarantined\n\nThese manifests are not a deploy path.\n"
# Slice 11-E's pin rewrite (values from CI run 46641387439) pinned every reference present at its base (pre-build checks
# P-3 and P-4: 16 `uses:` lines, the postgres service image, four FROM lines and four Cloud Build step images) and deleted
# the one-off supply-chain-discovery job; nothing floats, and no later slice adds an entry (E17h).
EXPECTED_EXEMPTIONS = ()


def _tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _problems(root: Path, exemptions=(), dockerfiles=()) -> list[str]:
    return checker.check(root, exemptions=exemptions, dockerfiles=dockerfiles)


def _workflow(steps: str, extra: str = "") -> str:
    return f"name: sample\non:\n  push:\njobs:\n  build:\n    runs-on: ubuntu-latest\n{extra}    steps:\n{steps}"


STEP_TAG = "us-central1-docker.pkg.dev/$PROJECT_ID/qcai-repo/qcai-api:${_GIT_SHA}"


def _cloud_build(step_name: str, images: str = "", args: tuple[str, ...] | None = None) -> str:
    if args is None:
        args = ("build", "-f", "apps/api/Dockerfile", "-t", STEP_TAG, ".") if "docker" in step_name else ("-c", "'true'")
    items = "".join(f"      - {item}\n" for item in args)
    return (f"# a comment\nsteps:\n  - id: build\n    name: {step_name}\n    args:\n{items}{images}"
            "options:\n  substitutionOption: MUST_MATCH\n")


@pytest.fixture(autouse=True)
def _reviewed_fixture_lines(monkeypatch):
    # The reviewed lines of the real Cloud Build config, in the fixture's file as well.
    reviewed = tuple(("infra/cloudbuild/x.yaml", line) for line in ("- apps/api/Dockerfile", f"- {STEP_TAG}"))
    monkeypatch.setattr(checker, "CONTAINER_LINES", (*checker.CONTAINER_LINES, *reviewed))
    return reviewed


# --- workflows -------------------------------------------------------------------------------------------------------


def test_checker_fails_on_a_planted_tag_pin(tmp_path):
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow("      - uses: actions/checkout@v7\n")})
    assert _problems(root) == [f".github/workflows/x.yml:8: {checker.RULE_USES_TAG}"]


def test_checker_fails_on_a_sha_pin_without_a_version_comment(tmp_path):
    for line, expected in ((f"      - uses: actions/checkout@{SHA}\n", [f".github/workflows/x.yml:8: {checker.RULE_USES_COMMENT}"]),
                           (f"      - uses: actions/checkout@{SHA} # main\n", [f".github/workflows/x.yml:8: {checker.RULE_USES_COMMENT}"]),
                           (f"      - uses: actions/checkout@{SHA.upper()} # v7.0.0\n", [f".github/workflows/x.yml:8: {checker.RULE_USES_TAG}"]),
                           (f"      - uses: actions/checkout@{SHA} # v7.0.0\n", []),
                           (f"      - uses: \"github/codeql-action/init@{SHA}\" # v3.29.1\n", [])):
        root = _tree(tmp_path / str(abs(hash(line))), {".github/workflows/x.yml": _workflow(line)})
        assert _problems(root) == expected, line


def test_checker_fails_on_a_docker_ref_without_a_digest(tmp_path):
    root = _tree(tmp_path / "tag", {".github/workflows/x.yml": _workflow("      - uses: docker://alpine:3.20\n")})
    assert _problems(root) == [f".github/workflows/x.yml:8: {checker.RULE_USES_DOCKER}"]
    root = _tree(tmp_path / "digest", {".github/workflows/x.yml": _workflow(f"      - uses: docker://alpine:3.20@{DIGEST}\n")})
    assert _problems(root) == []


def test_checker_allows_a_local_workflow_and_refuses_a_local_action(tmp_path):
    # A reusable workflow's file is in the checked set; a local action's files are not read, so it is refused.
    root = _tree(tmp_path / "workflow", {".github/workflows/x.yml": _workflow("      - uses: ./.github/workflows/y.yml\n")})
    assert _problems(root) == []
    for value in ("./.github/actions/setup", "./", "./.github/workflows/../actions/x.yml"):
        root = _tree(tmp_path / str(len(value)), {".github/workflows/x.yml": _workflow(f"      - uses: {value}\n")})
        assert _problems(root) == [f".github/workflows/x.yml:8: {checker.RULE_USES_LOCAL}"], value


def test_checker_fails_on_a_floating_service_image(tmp_path):
    services = "    services:\n      postgres:\n        image: postgres:16\n        env:\n          POSTGRES_DB: x\n"
    container = "    container:\n      image: node:24-alpine\n"
    inline = "    container: node:24-alpine\n"
    steps = "      - run: echo ok\n"
    for extra, line in ((services, 9), (container, 8), (inline, 7)):
        root = _tree(tmp_path / str(line), {".github/workflows/x.yml": _workflow(steps, extra)})
        assert _problems(root) == [f".github/workflows/x.yml:{line}: {checker.RULE_SERVICE_IMAGE}"], extra
        pinned = extra.replace("postgres:16", f"postgres:16@{DIGEST}").replace("node:24-alpine", f"node:24-alpine@{DIGEST}")
        root = _tree(tmp_path / f"{line}-pinned", {".github/workflows/x.yml": _workflow(steps, pinned)})
        assert _problems(root) == [], pinned


def test_checker_reads_no_key_inside_a_run_block(tmp_path):
    # Lines a run block writes (a heredoc, for example) may look like keys; they are content, not workflow keys.
    steps = ("      - run: |\n          cat > action.yml <<'EOF'\n          uses: actions/checkout@v7\n          image: postgres:16\n"
             "          EOF\n      - run: >-\n          uses: actions/checkout@main\n      - run: echo done\n")
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow(steps, "    services:\n      db:\n        image: postgres:16@" + DIGEST + "\n")})
    assert _problems(root) == []


# --- Dockerfiles -----------------------------------------------------------------------------------------------------


def test_checker_fails_on_a_floating_from(tmp_path):
    root = _tree(tmp_path, {"Dockerfile": "FROM python:3.13-slim\nRUN true\n", "pinned/Dockerfile": f"FROM python:3.13-slim@{DIGEST}\n"})
    assert _problems(root, dockerfiles=("Dockerfile", "pinned/Dockerfile")) == [f"Dockerfile:1: {checker.RULE_FROM}"]


def test_checker_allows_stage_alias_and_scratch_from(tmp_path):
    text = (f"FROM node:24-alpine@{DIGEST} AS deps\nRUN true\nFROM deps AS builder\n"
            "FROM builder\nFROM scratch\n")
    root = _tree(tmp_path, {"Dockerfile": text})
    assert _problems(root, dockerfiles=("Dockerfile",)) == []
    # A stage alias counts only once defined: an alias used before its stage is a floating image.
    root = _tree(tmp_path / "early", {"Dockerfile": f"FROM later\nFROM node:24-alpine@{DIGEST} AS later\n"})
    assert _problems(root, dockerfiles=("Dockerfile",)) == [f"Dockerfile:1: {checker.RULE_FROM}"]


def test_checker_refuses_an_arg_substituted_from(tmp_path):
    for text in ("ARG BASE=python:3.13-slim\nFROM ${BASE}\n", f"ARG BASE=python\nFROM $BASE@{DIGEST}\n"):
        root = _tree(tmp_path / str(len(text)), {"Dockerfile": text})
        assert _problems(root, dockerfiles=("Dockerfile",)) == [f"Dockerfile:2: {checker.RULE_FROM_ARG}"], text


def test_checker_fails_on_a_missing_listed_dockerfile(tmp_path):
    assert _problems(tmp_path, dockerfiles=("apps/x/Dockerfile",)) == [f"apps/x/Dockerfile:0: {checker.RULE_MISSING}"]


def _tracked_dockerfiles() -> list[str]:
    found = []
    for directory, names, files in os.walk(REPO_ROOT):
        names[:] = [name for name in names if name not in SKIPPED_PARTS]
        for name in files:
            if name == "Dockerfile" or name.startswith("Dockerfile.") or name.endswith(".Dockerfile"):
                found.append((Path(directory) / name).relative_to(REPO_ROOT).as_posix())
    return sorted(found)


def test_every_tracked_dockerfile_is_in_the_checked_tuple():
    assert _tracked_dockerfiles() == sorted(checker.DOCKERFILES)


def _is_build_file(name: str) -> bool:
    """A file name an image build reads by convention: a Dockerfile, a Containerfile or a Cloud Build config."""
    name = name.lower()
    return any(name == word or name.startswith((word + ".", word + "-")) or name.endswith("." + word)
               for word in ("dockerfile", "containerfile")) or ("cloudbuild" in name and name.endswith((".yaml", ".yml", ".json")))


def _unchecked_build_files(root: Path) -> list[str]:
    found = []
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if name not in SKIPPED_PARTS]
        found += [(Path(directory) / name).relative_to(root).as_posix() for name in files if _is_build_file(name)]
    return sorted(name for name in found if name not in checker.DOCKERFILES and not name.startswith("infra/cloudbuild/"))


def test_no_build_file_lies_outside_the_checked_set(tmp_path):
    # W4: infra/cloudbuild/ is checked whole (its other file names are violations), so a config anywhere else is not.
    assert _unchecked_build_files(REPO_ROOT) == []
    planted = ("Containerfile", "apps/api/Containerfile.dev", "apps/x/api.Dockerfile", "cloudbuild.json", "cloudbuild.yaml",
               "infra/cloudrun/cloudbuild.yaml", "tools/api-cloudbuild.yml")
    _tree(tmp_path, {name: "x\n" for name in (*planted, "infra/cloudbuild/x.yaml", "apps/api/Dockerfile", "docs/cloudbuild.md",
                                              "scripts/containerfile_notes.py")})
    assert _unchecked_build_files(tmp_path) == sorted(planted)


# --- Cloud Build -----------------------------------------------------------------------------------------------------


def test_checker_fails_on_a_tagless_cloud_build_step(tmp_path):
    for name, expected in (("bash", [checker.RULE_STEP_IMAGE]), ("bash:5.2", [checker.RULE_STEP_IMAGE]),
                           ("gcr.io/cloud-builders/docker", [checker.RULE_STEP_IMAGE]), (f"bash@{DIGEST}", [])):
        root = _tree(tmp_path / str(abs(hash(name))), {"infra/cloudbuild/x.yaml": _cloud_build(name)})
        assert _problems(root) == [f"infra/cloudbuild/x.yaml:4: {rule}" for rule in expected], name


def test_checker_ignores_cloud_build_images_outputs(tmp_path):
    images = "images:\n  - registry.example.test/$PROJECT_ID/repo/app:${_GIT_SHA}\n"
    root = _tree(tmp_path, {"infra/cloudbuild/x.yaml": _cloud_build(f"gcr.io/cloud-builders/docker@{DIGEST}", images)})
    assert _problems(root) == []


DOCKER_STEP = f"gcr.io/cloud-builders/docker@{DIGEST}"
BUILD_ARGS = ("build", "-f", "apps/api/Dockerfile", "-t", STEP_TAG)


@pytest.mark.parametrize("name, args", [
    (DOCKER_STEP, ("run", "--rm", "postgres:16")), (DOCKER_STEP, ("pull", "python:3.13-slim")), (DOCKER_STEP, ("build", ".")),
    (DOCKER_STEP, ("-c", "'true'")), (DOCKER_STEP, ("push", "x/y:1")), (DOCKER_STEP, ("buildx", *BUILD_ARGS, ".")),
    (DOCKER_STEP, BUILD_ARGS), (DOCKER_STEP, (*BUILD_ARGS, "--pull", ".")), (DOCKER_STEP, (*BUILD_ARGS, ".", ".")),
    (DOCKER_STEP, (*BUILD_ARGS, "https://example.test/x.git")), (DOCKER_STEP, (*BUILD_ARGS, "--cache-from", "x/y:1", ".")),
    (DOCKER_STEP, (*BUILD_ARGS, "--build-context", "a=b", ".")), (DOCKER_STEP, (*BUILD_ARGS, "--build-arg=GIT_SHA=1", ".")),
    (DOCKER_STEP, (*BUILD_ARGS, "--build-arg", "BUILDKIT_SYNTAX=x/y:1", ".")), (DOCKER_STEP, (*BUILD_ARGS, "--build-arg", "GIT_SHA", ".")),
    (DOCKER_STEP, ("build", "-f", "apps/x/Containerfile", "-t", STEP_TAG, ".")), (DOCKER_STEP, ("build", "-t", STEP_TAG, ".")),
    (DOCKER_STEP, ("build", "-f", "apps/api/Dockerfile", "-t", "x/y:1", ".")), (DOCKER_STEP, (*BUILD_ARGS, "|")),
    (DOCKER_STEP, (*BUILD_ARGS, "a: .")), (DOCKER_STEP, (*BUILD_ARGS, "- .")), (DOCKER_STEP, (*BUILD_ARGS, "[.]")),
    (DOCKER_STEP, ("push", *BUILD_ARGS[1:], ".")), (DOCKER_STEP, (*BUILD_ARGS, "--build-arg", ".")),
    (DOCKER_STEP, (*BUILD_ARGS, "--cache-from", "GIT_SHA=x/y:1", ".")),
    (f"bash@{DIGEST}", ("-c", "'true'", "x")), (f"bash@{DIGEST}", ("-c",)), (f"bash@{DIGEST}", ("script.sh",)),
    (f"bash@{DIGEST}", ("-c", "[x]")), (f"gcr.io/kaniko-project/executor@{DIGEST}", ("--dockerfile=Dockerfile",)),
    (f"gcr.io/x/pack@{DIGEST}", ("build", "x", "--builder", "y/z:1")), (f"gcr.io/x/pack@{DIGEST}", ("-c", "'true'")),
])
def test_a_cloud_build_step_takes_only_the_argument_forms_in_use(tmp_path, name, args):
    # W2: a pinned step image can run or pull another image through its arguments, so those are an accepted form or refused.
    root = _tree(tmp_path, {"infra/cloudbuild/x.yaml": _cloud_build(name, args=args)})
    rules = {problem.split(": ", 1)[1] for problem in _problems(root)}
    assert checker.RULE_STEP_FORM in rules or checker.RULE_UNPARSED in rules, rules


@pytest.mark.parametrize("old, new", [
    ("    args:\n", "    args:\n      - run\n    args:\n"), ("  - id: build\n", "  - id: build\n    entrypoint: bash\n"),
    ("  - id: build\n", "  - id: build\n    script: echo ok\n"), ("  - id: build\n", "  - id: build\n    env:\n      - A=b\n"),
    ("  - id: build\n", "  - id: build\n    dir: apps/frontend\n"), ("steps:\n", "steps:\nsteps:\n"), ("steps:\n", "other:\n"),
    ("steps:\n", "steps: x\n"), (f"    name: {DOCKER_STEP}\n", ""),
    (f"    name: {DOCKER_STEP}\n", f"    name: x/y@{DIGEST}\n    name: {DOCKER_STEP}\n"), ("  - id", "  -  id"), ("    args:\n", "    args: run\n"),
    ("options:\n", "  - name: bash\noptions:\n"), ("options:\n", "  - name: bash@" + DIGEST + "\noptions:\n"),
    ("options:\n", "- name: bash@" + DIGEST + "\noptions:\n"), ("options:\n", "  -\n    name: bash@" + DIGEST + "\noptions:\n"),
])
def test_a_cloud_build_step_is_laid_out_as_the_real_ones(tmp_path, old, new):
    text = _cloud_build(DOCKER_STEP, args=(*BUILD_ARGS, "--build-arg", "GIT_SHA=${_GIT_SHA}", "."))
    assert _problems(_tree(tmp_path / "ok", {"infra/cloudbuild/x.yaml": text})) == []
    assert text.count(old) == 1
    problems = _problems(_tree(tmp_path / "bad", {"infra/cloudbuild/x.yaml": text.replace(old, new)}))
    assert any(problem.endswith(checker.RULE_STEP_FORM) for problem in problems), problems


# --- :latest under infra/ --------------------------------------------------------------------------------------------


def test_checker_fails_on_a_latest_image_in_an_infra_yaml(tmp_path):
    files = {
        "infra/other/a.yaml": "spec:\n  containers:\n    - name: app\n      image: x/y:latest\n",
        "infra/other/b.yml": "spec:\n  image: nginx:latest\n",
        "infra/other/c.yaml": "args:\n  - --image=registry.example.test/team/app:latest\n",
        "infra/cloudbuild/d.yaml": _cloud_build("bash:latest"),
    }
    root = _tree(tmp_path, files)
    assert _problems(root) == [f"infra/cloudbuild/d.yaml:4: {checker.RULE_STEP_IMAGE}", f"infra/cloudbuild/d.yaml:4: {checker.RULE_LATEST}",
                               f"infra/other/a.yaml:4: {checker.RULE_LATEST}", f"infra/other/b.yml:2: {checker.RULE_LATEST}",
                               f"infra/other/c.yaml:2: {checker.RULE_LATEST}"]


def test_checker_ignores_latest_in_markdown_and_comments(tmp_path):
    files = {
        "infra/cloudrun/notes.md": "Images are tagged by commit, never `:latest` (registry.example.test/team/app:latest).\n",
        "infra/other/a.yaml": ("# never registry.example.test/team/app:latest\nspec:\n  image: registry.example.test/team/app:1.0"
                               "  # not registry.example.test/team/app:latest\n"),
    }
    root = _tree(tmp_path, files)
    assert _problems(root) == []


def test_checker_ignores_a_secret_latest_binding(tmp_path):
    files = {"infra/other/job.yaml": ("args:\n  - --set-secrets\n  - DATABASE_URL=db-url:latest\nenv:\n"
                                      "  value: DATABASE_URL=db-url:latest\n")}
    root = _tree(tmp_path, files)
    assert _problems(root) == []


def test_checker_allows_latest_only_under_the_quarantined_k8s_path(tmp_path):
    manifest = "spec:\n  template:\n    spec:\n      containers:\n        - image: registry.example.test/team/app:latest\n"
    root = _tree(tmp_path, {"infra/k8s/README.md": README, "infra/k8s/app.yaml": manifest, "infra/k8s/nested/job.yaml": manifest,
                            "infra/k8s-old/app.yaml": manifest, "infra/k8s.yaml": manifest})
    assert _problems(root) == [f"infra/k8s-old/app.yaml:5: {checker.RULE_LATEST}", f"infra/k8s.yaml:5: {checker.RULE_LATEST}"]


def test_checker_requires_the_k8s_readme(tmp_path):
    manifest = "spec:\n  image: registry.example.test/team/app:latest\n"
    root = _tree(tmp_path / "none", {"infra/k8s/app.yaml": manifest})
    assert _problems(root) == [f"infra/k8s/README.md:0: {checker.RULE_README}", f"infra/k8s/app.yaml:2: {checker.RULE_LATEST}"]
    root = _tree(tmp_path / "silent", {"infra/k8s/app.yaml": manifest, "infra/k8s/README.md": "# k8s\n\nManifests.\n"})
    assert _problems(root) == [f"infra/k8s/README.md:0: {checker.RULE_README}", f"infra/k8s/app.yaml:2: {checker.RULE_LATEST}"]


# --- the file walk ---------------------------------------------------------------------------------------------------


def test_checker_never_opens_an_env_file(tmp_path, monkeypatch):
    planted = ("infra/cloudrun/x.env.yaml", "infra/cloudrun/x.env.example.yaml", "infra/k8s/secret.example.yaml",
               "infra/other/secret.yaml", ".github/workflows/deploy.env.yml", "apps/api/.env")
    root = _tree(tmp_path, {**{name: "image: registry.example.test/team/app:latest\n" for name in planted},
                            "infra/k8s/README.md": README, ".github/workflows/x.yml": _workflow("      - run: echo ok\n")})
    opened = []

    def guard(original):
        def read(self, *args, **kwargs):
            if checker.never_opened(self.name):
                raise AssertionError(f"opened {self.name}")
            opened.append(self.relative_to(root).as_posix())
            return original(self, *args, **kwargs)
        return read

    for method in ("read_text", "read_bytes", "open"):
        monkeypatch.setattr(Path, method, guard(getattr(Path, method)))
    assert _problems(root, dockerfiles=("apps/api/.env",)) == [f".github/workflows/deploy.env.yml:0: {checker.RULE_NOT_READ}"]
    assert sorted(set(opened)) == [".github/workflows/x.yml", "infra/k8s/README.md"]
    for name in planted:
        assert checker.never_opened(Path(name).name), name
    for name in ("ci.yml", "api-image.yaml", "Dockerfile", "README.md", "environment.yaml"):
        assert not checker.never_opened(name), name


def test_a_build_file_the_checker_cannot_read_is_a_violation(tmp_path, monkeypatch):
    # W1, W4: a workflow or Cloud Build file with a name never opened, or a Cloud Build file that is not YAML, is reported
    # by name and stays unopened.
    planted = {".github/workflows/secret-scan.yml": _workflow("      - uses: gitleaks/gitleaks-action@v2\n"),
               ".github/workflows/Secrets.yaml": "x\n", ".github/workflows/check.env-drift.yml": "x\n",
               "infra/cloudbuild/secret-rotate.yaml": _cloud_build("gcr.io/x"), "infra/cloudbuild/a.env.yml": "x\n",
               "infra/cloudbuild/x.json": "{}\n", "infra/cloudbuild/nested/secret.yml": "x\n"}
    allowed = {".github/workflows/local.yml": _workflow("      - run: echo ok\n"), ".github/workflows/README.md": "x\n",
               ".github/workflows/secret-notes.md": "x\n", "infra/cloudrun/secret.yaml": "x\n",
               "infra/cloudbuild/ok.yaml": _cloud_build(f"bash@{DIGEST}")}
    root = _tree(tmp_path, {**planted, **allowed})
    original = Path.read_text

    def read(self, *args, **kwargs):
        assert self.relative_to(root).as_posix() not in planted, self
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert sorted(_problems(root)) == sorted(f"{name}:0: {checker.RULE_NOT_READ}" for name in planted)
    checker.pins(root, dockerfiles=())


def test_the_real_tree_check_reads_only_the_fixed_file_set(monkeypatch):
    opened = []
    original = Path.read_text

    def read(self, *args, **kwargs):
        opened.append(self.resolve().relative_to(REPO_ROOT).as_posix())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert checker.check() == []
    workflows = sorted(f".github/workflows/{path.name}" for path in WORKFLOWS.iterdir() if path.suffix in {".yml", ".yaml"})
    cloud_build = sorted(f"infra/cloudbuild/{path.name}" for path in (REPO_ROOT / "infra" / "cloudbuild").glob("*.yaml"))
    assert sorted(opened) == sorted([*workflows, *checker.DOCKERFILES, "infra/k8s/README.md", *cloud_build])


def test_checker_prints_posix_paths(tmp_path, monkeypatch, capsys):
    root = _tree(tmp_path, {"infra/other/deep/x.yaml": "spec:\n  image: nginx:latest\n"})
    monkeypatch.setattr(checker, "REPO_ROOT", root)
    monkeypatch.setattr(checker, "EXEMPTIONS", ())
    monkeypatch.setattr(checker, "DOCKERFILES", ())
    assert checker.main(["--check"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"infra/other/deep/x.yaml:2: {checker.RULE_LATEST}"
    assert not any("\\" in line for line in lines)


# --- exemptions ------------------------------------------------------------------------------------------------------


def _two_tag_pins(tmp_path):
    steps = "      - uses: actions/checkout@v7\n      - uses: actions/checkout@v7\n"
    return _tree(tmp_path, {".github/workflows/x.yml": _workflow(steps)})


def test_checker_fails_on_a_stale_exemption(tmp_path):
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow(f"      - uses: actions/checkout@{SHA} # v7.0.0\n")})
    entry = (".github/workflows/x.yml", "build", "- uses: actions/checkout@v7", 1, "test")
    (problem,) = _problems(root, exemptions=(entry,))
    assert problem.startswith(".github/workflows/x.yml: stale exemption (build)") and "count 1, 0 floating" in problem


def test_checker_fails_when_an_exempted_line_occurs_more_often_than_its_count(tmp_path):
    root = _two_tag_pins(tmp_path)
    entry = (".github/workflows/x.yml", "build", "- uses: actions/checkout@v7", 1, "test")
    problems = _problems(root, exemptions=(entry,))
    assert "has count 1, but 2 floating lines match" in problems[0]
    assert problems[1:] == [f".github/workflows/x.yml:8: {checker.RULE_USES_TAG}", f".github/workflows/x.yml:9: {checker.RULE_USES_TAG}"]
    # Another job's identical line is another entry: the count is per file, job and text.
    other = (".github/workflows/x.yml", "other", "- uses: actions/checkout@v7", 2, "test")
    assert len(_problems(root, exemptions=(other,))) == 3
    assert _problems(root, exemptions=((*entry[:3], 2, "test"),)) == []


def test_checker_fails_when_an_exempted_line_occurs_less_often_than_its_count(tmp_path):
    root = _two_tag_pins(tmp_path)
    entry = (".github/workflows/x.yml", "build", "- uses: actions/checkout@v7", 3, "test")
    problems = _problems(root, exemptions=(entry,))
    assert "stale exemption (build)" in problems[0] and "count 3, 2 floating" in problems[0]
    # An entry whose count is wrong exempts nothing: both lines still fail.
    assert problems[1:] == [f".github/workflows/x.yml:8: {checker.RULE_USES_TAG}", f".github/workflows/x.yml:9: {checker.RULE_USES_TAG}"]


def test_checker_passes_on_a_fully_pinned_fixture(tmp_path):
    steps = (f"      - uses: actions/checkout@{SHA} # v7.0.0\n      - uses: ./.github/workflows/local.yml\n"
             f"      - uses: docker://alpine:3.20@{DIGEST}\n      - run: echo ok\n")
    services = f"    services:\n      postgres:\n        image: postgres:16@{DIGEST}\n"
    files = {
        ".github/workflows/x.yml": _workflow(steps, services),
        "apps/api/Dockerfile": f"FROM python:3.13-slim@{DIGEST}\nRUN true\n",
        "apps/frontend/Dockerfile": f"FROM node:24-alpine@{DIGEST} AS deps\nFROM deps AS builder\nFROM scratch\n",
        "infra/cloudbuild/x.yaml": _cloud_build(f"gcr.io/cloud-builders/docker@{DIGEST}"),
        "infra/k8s/README.md": README,
        "infra/k8s/app.yaml": "spec:\n  image: registry.example.test/team/app:latest\n",
    }
    root = _tree(tmp_path, files)
    assert checker.check(root, exemptions=()) == []
    assert checker.check(root, exemptions=((".github/workflows/x.yml", "build", "- uses: actions/checkout@v7", 1, "test"),)) != []


# --- the real tree and CI --------------------------------------------------------------------------------------------


def test_the_real_tree_passes_the_checker(capsys):
    assert checker.check() == []
    assert checker.main([]) == 0
    assert "0 problem(s)" in capsys.readouterr().out


def test_the_exemption_list_is_exactly_the_pinned_list(capsys):
    assert checker.EXEMPTIONS == EXPECTED_EXEMPTIONS == ()
    # With nothing exempted, every reference is pinned: the summary counts no floating line.
    assert checker.main(["--check"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "supply-chain pins: 0 problem(s); 0 floating line(s) exempted in 0 entries"


def _shas_by_action_and_tag(pins) -> dict[tuple[str, str], set[str]]:
    shas: dict[tuple[str, str], set[str]] = {}
    for pin in pins:
        if pin.kind == "action":
            name, _, sha = pin.reference.partition("@")
            shas.setdefault((name, pin.version), set()).add(sha)
    return shas


def test_every_use_of_one_action_and_tag_has_one_sha(tmp_path):
    pins = checker.pins(REPO_ROOT)
    shas = _shas_by_action_and_tag(pins)
    assert {action for action, _tag in shas} >= {"actions/checkout", "actions/setup-python", "actions/setup-node",
                                                 "actions/upload-artifact"}
    assert {key: sorted(found) for key, found in shas.items() if len(found) != 1} == {}
    # Every workflow `uses:` is a pinned action (no local or docker:// action at the base), so all of them were counted.
    uses = sum(1 for path in WORKFLOWS.glob("*.y*ml") for entry, _section, kind in checker._workflow_references(
        path.read_text(encoding="utf-8")) if kind == "uses")
    assert uses == sum(1 for pin in pins if pin.kind == "action")
    # Control: the same action and tag at another SHA, in another job, is found.
    steps = f"      - uses: actions/checkout@{SHA} # v7.0.1\n"
    other = f"  other:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@{SHA_B} # v7.0.1\n"
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow(steps) + other})
    assert checker.check(root, exemptions=(), dockerfiles=()) == []
    assert _shas_by_action_and_tag(checker.pins(root, dockerfiles=())) == {("actions/checkout", "v7.0.1"): {SHA, SHA_B}}


def test_cloud_build_step_images_carry_no_latest_text():
    configs = sorted((REPO_ROOT / "infra" / "cloudbuild").glob("*.yaml"))
    assert len(configs) == 2
    digests: dict[str, set[str]] = {}
    for path in configs:
        steps = [entry for entry in checker.yaml_entries(path.read_text(encoding="utf-8"))
                 if entry.key == "name" and entry.parents == ("steps",)]
        assert len(steps) == 2, path.name
        for entry in steps:
            repository, tag, digest = checker.split_image(entry.value)
            # Pinned by digest alone: no tag at all, so never `...:latest@sha256:...` (and no other moving tag).
            assert tag is None and digest and re.fullmatch(r"sha256:[0-9a-f]{64}", digest), entry.text
            assert "latest" not in entry.text, entry.text
            digests.setdefault(repository, set()).add(digest)
    # One digest per step image across both configs.
    assert sorted(digests) == ["bash", "gcr.io/cloud-builders/docker"]
    assert all(len(found) == 1 for found in digests.values()), digests
    # Control: a `:latest` tag in front of the digest is refused by this test's own reading.
    assert checker.split_image(f"bash:latest@{DIGEST}") == ("bash", "latest", DIGEST)


def _digests_by_image(pins) -> dict[tuple[str, str | None], set[str]]:
    digests: dict[tuple[str, str | None], set[str]] = {}
    for pin in pins:
        if pin.kind == "image":
            repository, tag, digest = checker.split_image(pin.reference)
            digests.setdefault((repository, tag), set()).add(digest)
    return digests


def test_every_image_and_tag_has_one_digest(tmp_path):
    pins = checker.pins(REPO_ROOT)
    digests = _digests_by_image(pins)
    # Plan section 3 C3: the three frontend stages are node:24-alpine at one digest, so the build-time `npm ci` runs on the
    # runtime stage's Node; the API FROM, the Postgres service and the Cloud Build step images hold the same rule.
    frontend = [pin for pin in pins if pin.path == "apps/frontend/Dockerfile"]
    assert len(frontend) == 3 and {checker.split_image(pin.reference)[:2] for pin in frontend} == {("node", "24-alpine")}
    assert {("node", "24-alpine"), ("python", "3.13-slim"), ("postgres", "16"), ("bash", None),
            ("gcr.io/cloud-builders/docker", None)} <= set(digests)
    assert {key: sorted(found) for key, found in digests.items() if len(found) != 1} == {}
    # Control: two stages of one image and tag at different digests are found.
    root = _tree(tmp_path, {"Dockerfile": f"FROM node:24-alpine@{DIGEST} AS deps\nFROM node:24-alpine@{DIGEST_B} AS runner\n"})
    assert checker.check(root, exemptions=(), dockerfiles=("Dockerfile",)) == []
    assert _digests_by_image(checker.pins(root, dockerfiles=("Dockerfile",))) == {("node", "24-alpine"): {DIGEST, DIGEST_B}}


def test_the_k8s_exclusion_is_exactly_infra_k8s():
    assert checker.QUARANTINED_DIRECTORY == "infra/k8s"
    assert checker.QUARANTINE_README == "infra/k8s/README.md" and checker.QUARANTINE_PHRASE == "not a deploy path"
    readme = (REPO_ROOT / "infra" / "k8s" / "README.md").read_text(encoding="utf-8")
    assert "not a deploy path" in readme and "Cloud Run" in readme and "never applied by any script or workflow" in readme
    assert "docker.pkg.dev" not in readme  # it names no project or registry path


def test_ci_runs_the_pin_check_in_api_and_evaluation():
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    command = "python scripts/check_supply_chain_pins.py --check"
    found = {name: [step.get("run") for step in job.get("steps", [])].count(command) for name, job in workflow["jobs"].items()}
    assert found["api-and-evaluation"] == 1 and sum(found.values()) == 1, found
    runs = [str(step.get("run", "")) for step in workflow["jobs"]["api-and-evaluation"]["steps"]]
    audit = next(index for index, run in enumerate(runs) if run.startswith("pip-audit "))
    assert runs.index(command) > audit
    assert re.search(r"(?m)^      # Phase 11 \(supply chain\):[^\n]*\n(?:      #[^\n]*\n)*      - run: " + re.escape(command) + "$", text)


IMAGE_TOKEN = re.compile(r"(?<![\w/.$-])[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+(?:@sha256:[0-9a-f]{64})?(?![\w.-])")


def _docker_run_problems(workflow: dict, name: str) -> list[str]:
    """Each `docker run` in a run step must name only images of its job's services (pre-build check P-4: the restore-drill
    client wrappers run the service's own image, so pinning the service pins them too)."""
    problems = []
    for job_name, job in (workflow.get("jobs") or {}).items():
        services = {service.get("image") for service in (job.get("services") or {}).values()}
        for step in job.get("steps") or []:
            for line in str(step.get("run", "")).splitlines():
                if "docker run" in line:
                    images = IMAGE_TOKEN.findall(line.split("docker run", 1)[1])
                    if not images or not set(images) <= services:
                        problems.append(f"{name} {job_name}: docker run {images} outside the job's services {sorted(services)}")
    return problems


def _workflow_docker_runs(directory: Path) -> tuple[int, list[str]]:
    """Count and check every `docker run` in a workflow directory, over both suffixes the checker reads."""
    runs, problems = 0, []
    for path in sorted(directory.glob("*.yml")) + sorted(directory.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        runs += text.count("docker run")
        problems += _docker_run_problems(yaml.safe_load(text), path.name)
    return runs, problems


def test_every_docker_run_in_a_workflow_runs_its_job_s_service_image(tmp_path):
    runs, problems = _workflow_docker_runs(WORKFLOWS)
    assert problems == []
    assert runs >= 1  # the api-postgres-driver pg_dump and pg_restore wrappers
    planted = _tree(tmp_path, {"x.yaml": _workflow("      - run: docker run --rm alpine:3.20 true\n")})
    assert _workflow_docker_runs(planted) == (1, ["x.yaml build: docker run ['alpine:3.20'] outside the job's services []"])
    ci = CI_WORKFLOW.read_text(encoding="utf-8")
    service = yaml.safe_load(ci)["jobs"]["api-postgres-driver"]["services"]["postgres"]["image"]
    assert re.fullmatch(r"postgres:16@sha256:[0-9a-f]{64}", service)
    assert f"{service} %s" in ci
    # Another major, the bare tag without the service's digest, another digest, or no image at all each fail.
    for wrapper in ("postgres:17 %s", "postgres:16 %s", f"postgres:16@{DIGEST} %s", "%s"):
        assert _docker_run_problems(yaml.safe_load(ci.replace(f"{service} %s", wrapper)), "ci.yml"), wrapper


# --- workflow-wide text (engineering default) ------------------------------------------------------------------------


def _outside_words(text: str, name: str) -> list[str]:
    return [f"{name}:{number}: names {word[:60]!r}" for number, line in enumerate(text.splitlines(), start=1)
            for word in re.split(r"[\s\"'=]+", line) if _names_a_path_outside(word)]


def test_no_workflow_names_an_outside_path():
    paths = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
    assert len(paths) >= 3
    assert [problem for path in paths for problem in _outside_words(path.read_text(encoding="utf-8"), path.name)] == []


def test_the_outside_path_scan_catches_a_planted_name():
    planted = _workflow(f"      - run: cat ../{OUTSIDE_NAMES[0]}/00_meta/x.md\n")
    assert _outside_words(planted, "x.yml") != []
    assert _outside_words(_workflow("      - run: echo ok\n"), "x.yml") == []


def test_no_workflow_matches_a_narrative_phrase():
    paths = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
    assert [path.name for path in paths if NARRATIVE.search(path.read_text(encoding="utf-8"))] == []


def test_the_narrative_scan_catches_a_planted_phrase():
    sample = "      # (Corrected " + "in 18.4 C1: the step ran twice)\n"
    assert NARRATIVE.search(_workflow("      - run: echo ok\n" + sample))
    assert not NARRATIVE.search(_workflow("      - run: echo ok\n"))


@pytest.mark.parametrize("line", ["      - uses: actions/checkout@v7 # v7.0.0", "      - uses: 'actions/checkout@v7'"])
def test_a_quoted_or_commented_tag_pin_still_fails(tmp_path, line):
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow(line + "\n")})
    assert _problems(root) == [f".github/workflows/x.yml:8: {checker.RULE_USES_TAG}"]


# --- --prove and --discover (E17b, E17g) -----------------------------------------------------------------------------

SHA_B = "fedcba9876543210fedcba9876543210fedcba98"
TAG_OBJECT = "1111111111111111111111111111111111111111"
DIGEST_B = "sha256:" + "cd" * 32
PLATFORM_DIGEST = "sha256:" + "ef" * 32
CHECKOUT = "https://github.com/actions/checkout"
CODEQL = "https://github.com/github/codeql-action"
# actions/checkout: v7 and v7.0.1 lightweight at SHA, v7.0.0 annotated (its tag object peels to SHA), v6.0.0 at SHA_B.
# github/codeql-action: v3.29.1 lightweight at SHA_B.
TAGS = {
    CHECKOUT: {"refs/tags/v6.0.0": SHA_B, "refs/tags/v7": SHA, "refs/tags/v7.0.0": TAG_OBJECT, "refs/tags/v7.0.0^{}": SHA,
               "refs/tags/v7.0.1": SHA, "refs/heads/main": SHA},
    CODEQL: {"refs/tags/v3.29.1": SHA_B},
}
FIXTURE_DOCKERFILES = ("apps/api/Dockerfile", "apps/frontend/Dockerfile")
# Every digest-pinned image of the pinned fixture, as --prove inspects it (repository@digest, the tag dropped).
INSPECTED = sorted([f"alpine@{DIGEST}", f"postgres@{DIGEST}", f"python@{DIGEST}", f"node@{DIGEST_B}", f"gcr.io/cloud-builders/docker@{DIGEST}",
                    f"registry.example.test:5000/team/tool@{DIGEST}"])


class _Processes:
    """Recorded `git ls-remote` and `docker buildx imagetools inspect` output: tags by repository URL, index digests by
    image reference. A repository or image it does not know fails as the real command does."""

    def __init__(self, tags=None, images=None):
        self.tags = TAGS if tags is None else tags
        self.images = {reference: DIGEST for reference in INSPECTED} if images is None else images
        self.calls = []

    def run(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:2] == ["git", "ls-remote"]:
            words = [word for word in argv[2:] if not word.startswith("--")]
            refs = self.tags.get(words[0])
            if refs is None:
                return subprocess.CompletedProcess(argv, 128, "", "fatal: repository not found\n")
            shown = [f"{sha}\t{ref}" for ref, sha in refs.items()
                     if (ref in words[1:] or not words[1:]) and ("--tags" not in argv or ref.startswith("refs/tags/"))]
            return subprocess.CompletedProcess(argv, 0, "".join(line + "\n" for line in shown), "")
        if argv[:4] == ["docker", "buildx", "imagetools", "inspect"]:
            digest = self.images.get(argv[4])
            if digest is None:
                return subprocess.CompletedProcess(argv, 1, "", f"ERROR: {argv[4]}: not found\n")
            out = (f"Name:      {argv[4]}\nMediaType: application/vnd.oci.image.index.v1+json\nDigest:    {digest}\n\n"
                   f"Manifests:\n  Name:      {argv[4]}@{PLATFORM_DIGEST}\n  Digest:    {PLATFORM_DIGEST}\n  Platform:  linux/amd64\n")
            return subprocess.CompletedProcess(argv, 0, out, "")
        raise AssertionError(f"unexpected process {argv}")


def _processes(monkeypatch, processes: _Processes) -> _Processes:
    monkeypatch.setattr(checker, "subprocess", SimpleNamespace(run=processes.run, TimeoutExpired=subprocess.TimeoutExpired))
    return processes


def _no_process(*args, **kwargs):
    raise AssertionError("a process was started")


def _pinned_tree(root: Path, checkout: str = f"{SHA} # v7.0.0") -> Path:
    steps = (f"      - uses: actions/checkout@{checkout}\n      - uses: github/codeql-action/init@{SHA_B} # v3.29.1\n"
             f"      - uses: ./.github/workflows/local.yml\n      - uses: docker://alpine:3.20@{DIGEST}\n      - run: echo ok\n")
    services = f"    services:\n      postgres:\n        image: postgres:16@{DIGEST}\n"
    images = "images:\n  - registry.example.test/$PROJECT_ID/repo/app:${_GIT_SHA}\n"
    return _tree(root, {
        ".github/workflows/x.yml": _workflow(steps, services),
        "apps/api/Dockerfile": f"FROM python:3.13-slim@{DIGEST}\nRUN true\n",
        "apps/frontend/Dockerfile": f"FROM node:24-alpine@{DIGEST_B} AS deps\nFROM deps AS runner\nFROM scratch\n",
        "infra/cloudbuild/x.yaml": _cloud_build(f"gcr.io/cloud-builders/docker@{DIGEST}", images),
        "infra/cloudbuild/y.yaml": _cloud_build(f"registry.example.test:5000/team/tool:1.2@{DIGEST}"),
    })


def _prove(root: Path, exemptions=()):
    return checker.prove(root, exemptions=exemptions, dockerfiles=FIXTURE_DOCKERFILES)


def test_prove_accepts_a_matching_peeled_sha(tmp_path, monkeypatch):
    processes = _processes(monkeypatch, _Processes())
    lines, problems = _prove(_pinned_tree(tmp_path))
    assert problems == []
    # The annotated tag: its own entry is the tag object; the peeled entry is the commit, which the pin equals.
    assert f"proved .github/workflows/x.yml:11: actions/checkout@{SHA} # v7.0.0" in lines
    assert ["git", "ls-remote", CHECKOUT, "refs/tags/v7.0.0", "refs/tags/v7.0.0^{}"] in processes.calls
    # The lightweight tag: no peeled entry, so the tag's own entry is the commit. A path action reads its repository.
    assert f"proved .github/workflows/x.yml:12: github/codeql-action/init@{SHA_B} # v3.29.1" in lines
    assert ["git", "ls-remote", CODEQL, "refs/tags/v3.29.1", "refs/tags/v3.29.1^{}"] in processes.calls
    assert sum(line.startswith("proved ") for line in lines) == 2 + len(INSPECTED)


def test_prove_fails_on_a_mismatched_sha(tmp_path, monkeypatch, capsys):
    _processes(monkeypatch, _Processes())
    root = _pinned_tree(tmp_path, checkout=f"{SHA_B} # v7.0.0")
    _lines, problems = _prove(root)
    assert problems == [f".github/workflows/x.yml:11: actions/checkout@{SHA_B} # v7.0.0: prove: tag v7.0.0 is commit {SHA}, "
                        f"not the pinned {SHA_B}"]
    # The tag object of an annotated tag is not its commit: a pin of the tag object fails too.
    _lines, problems = _prove(_pinned_tree(tmp_path / "object", checkout=f"{TAG_OBJECT} # v7.0.0"))
    assert len(problems) == 1 and f"is commit {SHA}, not the pinned {TAG_OBJECT}" in problems[0]
    for name, value in (("REPO_ROOT", root), ("EXEMPTIONS", ()), ("DOCKERFILES", FIXTURE_DOCKERFILES)):
        monkeypatch.setattr(checker, name, value)
    assert checker.main(["--prove"]) == 1
    assert "supply-chain proof: 1 problem(s)" in capsys.readouterr().out


def test_prove_fails_on_a_missing_tag(tmp_path, monkeypatch):
    tags = {CHECKOUT: {"refs/tags/v7": SHA}, CODEQL: TAGS[CODEQL]}
    _processes(monkeypatch, _Processes(tags=tags))
    _lines, problems = _prove(_pinned_tree(tmp_path))
    assert problems == [f".github/workflows/x.yml:11: actions/checkout@{SHA} # v7.0.0: prove: tag v7.0.0 not found in {CHECKOUT}"]
    # A repository ls-remote cannot read is a failed proof, not a skipped one.
    _processes(monkeypatch, _Processes(tags={CODEQL: TAGS[CODEQL]}))
    _lines, problems = _prove(_pinned_tree(tmp_path / "gone"))
    assert len(problems) == 1 and "prove: git ls-remote failed (exit 128): fatal: repository not found" in problems[0]


def test_prove_fails_on_a_missing_digest(tmp_path, monkeypatch):
    images = {reference: DIGEST for reference in INSPECTED if not reference.startswith("python@")}
    _processes(monkeypatch, _Processes(images=images))
    _lines, problems = _prove(_pinned_tree(tmp_path))
    assert problems == [f"apps/api/Dockerfile:1: python:3.13-slim@{DIGEST}: prove: digest not found in python (exit 1): "
                        f"ERROR: python@{DIGEST}: not found"]


def test_prove_inspects_every_digest_pinned_image(tmp_path, monkeypatch):
    processes = _processes(monkeypatch, _Processes())
    _lines, problems = _prove(_pinned_tree(tmp_path))
    assert problems == []
    # Each digest-pinned FROM, service image, docker:// action and Cloud Build step image, by repository and digest (a
    # registry port is part of the repository); the stage alias, scratch and the images: output are not inputs.
    inspected = sorted(call[4] for call in processes.calls if call[:4] == ["docker", "buildx", "imagetools", "inspect"])
    assert inspected == INSPECTED
    assert checker.split_image(f"registry.example.test:5000/team/tool:1.2@{DIGEST}") == ("registry.example.test:5000/team/tool", "1.2", DIGEST)
    assert checker.split_image("registry.example.test:5000/team/tool") == ("registry.example.test:5000/team/tool", None, None)


def test_prove_lists_every_exemption_and_proves_only_pins_on_the_real_tree(monkeypatch, capsys):
    processes = _processes(monkeypatch, _Processes(tags={}, images={}))
    lines, _problems = checker.prove()
    for path, section, text, count, _owner in EXPECTED_EXEMPTIONS:
        assert f"exempt (not proved): {path} ({section}) {text!r} x{count}" in lines
    # One process per pinned line, none for an exempted one.
    assert len(processes.calls) == len(checker.pins(checker.REPO_ROOT))
    if not checker.pins(checker.REPO_ROOT):
        assert checker.main(["--prove"]) == 0
        assert capsys.readouterr().out.splitlines()[-1] == (
            f"supply-chain proof: 0 problem(s); 0 pin(s) proved; {len(EXPECTED_EXEMPTIONS)} exempted entries listed, not proved")


def test_discover_reports_named_refs_with_an_empty_exemption_list(monkeypatch, capsys):
    processes = _processes(monkeypatch, _Processes(images={"node:24-alpine": DIGEST_B, "bash": DIGEST}))
    monkeypatch.setattr(checker, "EXEMPTIONS", ())
    lines, problems = checker.discover(["actions/checkout@v7", "node:24-alpine", "bash"])
    assert problems == []
    assert lines == [
        f"action actions/checkout@v7 -> actions/checkout@{SHA} # v7.0.1 (vX.Y.Z tags at that commit: v7.0.0, v7.0.1)",
        f"image node:24-alpine -> node:24-alpine@{DIGEST_B}",  # the index digest, not a platform manifest's
        f"image bash -> bash@{DIGEST}",
    ]
    assert processes.calls == [["git", "ls-remote", "--tags", CHECKOUT], ["docker", "buildx", "imagetools", "inspect", "node:24-alpine"],
                               ["docker", "buildx", "imagetools", "inspect", "bash"]]
    assert checker.main(["--discover", "actions/checkout@v7"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "supply-chain discovery: 0 problem(s); 1 line(s) reported"
    # An unknown tag or image is a problem and exit 1.
    assert checker.main(["--discover", "actions/checkout@v9", "python:9-slim"]) == 1
    out = capsys.readouterr().out
    assert f"discover: actions/checkout@v9: tag v9 not found in {CHECKOUT}" in out
    assert "discover: python:9-slim: imagetools inspect failed (exit 1)" in out


def test_discover_without_refs_reports_every_exempted_reference_and_every_pinned_line(tmp_path, monkeypatch):
    root = _pinned_tree(tmp_path)
    tool = "registry.example.test:5000/team/tool:1.2"
    images = {"setup:1": DIGEST, "postgres:16": DIGEST, "alpine:3.20": DIGEST_B, "python:3.13-slim": DIGEST, "node:24-alpine": DIGEST_B,
              "gcr.io/cloud-builders/docker": DIGEST, tool: DIGEST}
    processes = _processes(monkeypatch, _Processes(images=images))
    exemptions = ((".github/workflows/x.yml", "build", "- uses: actions/checkout@v7", 2, "test"),
                  ("apps/api/Dockerfile", "stage 1", "FROM --platform=linux/amd64 setup:1", 1, "test"),
                  ("infra/cloudbuild/x.yaml", "steps", "name: postgres:16", 1, "test"))
    lines, problems = checker.discover(root=root, exemptions=exemptions, dockerfiles=FIXTURE_DOCKERFILES)
    assert lines == [
        f"action actions/checkout@v7 -> actions/checkout@{SHA} # v7.0.1 (vX.Y.Z tags at that commit: v7.0.0, v7.0.1)",
        f"image setup:1 -> setup:1@{DIGEST}",
        f"image postgres:16 -> postgres:16@{DIGEST}",
        f"pinned .github/workflows/x.yml:9: postgres:16@{DIGEST}: current",
        f"pinned .github/workflows/x.yml:11: actions/checkout@{SHA} # v7.0.0: current",
        f"image alpine:3.20 -> alpine:3.20@{DIGEST_B}",
        f"pinned .github/workflows/x.yml:14: alpine:3.20@{DIGEST}: differs from its tag now ({DIGEST_B})",
        f"image python:3.13-slim -> python:3.13-slim@{DIGEST}",
        f"pinned apps/api/Dockerfile:1: python:3.13-slim@{DIGEST}: current",
        f"image node:24-alpine -> node:24-alpine@{DIGEST_B}",
        f"pinned apps/frontend/Dockerfile:1: node:24-alpine@{DIGEST_B}: current",
        f"image gcr.io/cloud-builders/docker -> gcr.io/cloud-builders/docker@{DIGEST}",
        f"pinned infra/cloudbuild/x.yaml:4: gcr.io/cloud-builders/docker@{DIGEST}: current",
        f"image {tool} -> {tool}@{DIGEST}",
        f"pinned infra/cloudbuild/y.yaml:4: {tool}@{DIGEST}: current",
    ]
    # github/codeql-action has no v3 major tag in the recording: that pin's refresh read is a problem, not a guess.
    assert problems == [f"discover: github/codeql-action/init@v3: tag v3 not found in {CODEQL}"]
    # Each reference is read once, however many lines name it.
    assert len(processes.calls) == len({tuple(call) for call in processes.calls}) == 9


def test_discover_writes_no_file(tmp_path, monkeypatch):
    root = _pinned_tree(tmp_path)
    before = {path: path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}
    processes = _processes(monkeypatch, _Processes())

    def refuse(*args, **kwargs):
        raise AssertionError("a file was written")

    original_open, original_path_open = builtins.open, Path.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            raise AssertionError(f"opened {file} for writing")
        return original_open(file, mode, *args, **kwargs)

    def guarded_path_open(self, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            raise AssertionError(f"opened {self} for writing")
        return original_path_open(self, mode, *args, **kwargs)

    for name in ("write_text", "write_bytes", "touch", "mkdir", "unlink", "rename", "replace"):
        monkeypatch.setattr(Path, name, refuse)
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)
    for name, value in (("REPO_ROOT", root), ("EXEMPTIONS", ()), ("DOCKERFILES", FIXTURE_DOCKERFILES)):
        monkeypatch.setattr(checker, name, value)
    checker.main(["--discover"])
    checker.main(["--discover", "actions/checkout@v7", "postgres:16"])
    calls = len(processes.calls)
    monkeypatch.undo()
    assert calls > 0  # both forms ran their reads
    assert {path: path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()} == before


def test_every_process_call_is_on_the_argv_allow_list(tmp_path, monkeypatch):
    assert checker.ALLOWED_PREFIXES == (("git", "ls-remote"), ("docker", "buildx", "imagetools", "inspect"))
    processes = _processes(monkeypatch, _Processes())
    root = _pinned_tree(tmp_path)
    exemptions = ((".github/workflows/x.yml", "build", "- uses: actions/setup-node@v7", 1, "test"),)
    checker.check(root, exemptions=(), dockerfiles=FIXTURE_DOCKERFILES)
    checker.prove(root, exemptions=exemptions, dockerfiles=FIXTURE_DOCKERFILES)
    checker.discover(["actions/checkout@v7", "postgres:16"])
    checker.discover(root=root, exemptions=exemptions, dockerfiles=FIXTURE_DOCKERFILES)
    used = {prefix for call in processes.calls for prefix in checker.ALLOWED_PREFIXES if tuple(call[: len(prefix)]) == prefix}
    assert all(any(tuple(call[: len(prefix)]) == prefix for prefix in checker.ALLOWED_PREFIXES) for call in processes.calls)
    assert used == set(checker.ALLOWED_PREFIXES)
    count = len(processes.calls)
    for argv in (["curl", "https://example.invalid"], ["git", "fetch", "origin"], ["docker", "pull", "alpine"], ["gcloud", "auth", "list"]):
        with pytest.raises(ValueError, match="not on the allow-list"):
            checker.run_process(argv)
    assert len(processes.calls) == count  # refused before any process starts


def test_check_mode_makes_no_process_call(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(checker, "subprocess", SimpleNamespace(run=_no_process, TimeoutExpired=subprocess.TimeoutExpired))
    assert checker.main(["--check"]) == 0 and checker.main([]) == 0
    # The fixture's tool step is a pin to prove, and not a step form the check accepts.
    assert checker.check(_pinned_tree(tmp_path), exemptions=(), dockerfiles=FIXTURE_DOCKERFILES) == [
        f"infra/cloudbuild/y.yaml:3: {checker.RULE_STEP_FORM}"]
    assert "0 problem(s)" in capsys.readouterr().out
    with pytest.raises(SystemExit) as raised:  # a REF outside --discover is a usage error (exit 2)
        checker.main(["--check", "actions/checkout@v7"])
    assert raised.value.code == 2


def test_check_supply_chain_pins_is_classified_by_the_gate():
    # 11-A's cloud-write gate: the script imports subprocess, so it is execute-capable by rule; every argv that reaches its
    # process call resolves to the literal git or docker, never a cloud CLI or an unreadable program, and it names no
    # gcloud or gsutil write.
    source = (REPO_ROOT / "scripts" / "check_supply_chain_pins.py").read_text(encoding="utf-8")
    script = Script("check_supply_chain_pins.py", source)
    assert classify("check_supply_chain_pins.py", script) == "execute-capable"
    invocations = script.invocations()
    assert invocations and {invocation.program for invocation in invocations} == {frozenset({"git"}), frozenset({"docker"})}
    assert not any(is_cloud_write(invocation) for invocation in invocations)
    assert gate({"check_supply_chain_pins.py": source}) == []
    assert text_write_commands(source) == []


def _ci_jobs() -> dict:
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def test_ci_runs_the_proof_after_the_pin_check():
    jobs = _ci_jobs()
    check, prove = "python scripts/check_supply_chain_pins.py --check", "python scripts/check_supply_chain_pins.py --prove"
    found = {name: [step.get("run") for step in job.get("steps", [])].count(prove) for name, job in jobs.items()}
    assert found["api-and-evaluation"] == 1 and sum(found.values()) == 1, found
    runs = [step.get("run") for step in jobs["api-and-evaluation"]["steps"]]
    assert runs.index(prove) == runs.index(check) + 1
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"(?m)^      # Phase 11 \(supply chain\):[^\n]*\n(?:      #[^\n]*\n)*      - run: " + re.escape(prove) + "$", text)


def test_the_one_off_discovery_job_is_deleted():
    # The pin rewrite deleted the one-off supply-chain-discovery job: no workflow keeps a job of that name or runs
    # --discover (a refresh or a later slice's values come from its own one-off job, deleted before its PR).
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert "supply-chain-discovery" not in workflow["jobs"], path.name
        runs = [str(step.get("run", "")) for job in workflow["jobs"].values() for step in job.get("steps", [])]
        assert not [run for run in runs if "--discover" in run], path.name


# --- Transient read retries (CI run 46892547227) ---------------------------------------------------------------------
# Three `git ls-remote` reads of one tag timed out after 120 s in that run and failed --prove while 28 of 31 pins proved. A read that times
# out or fails with a network error is retried, a bounded number of times within a bounded time; a read that answered
# (a wrong SHA, a missing tag, a missing digest, an unknown repository) is never retried, so a retry never turns a
# mismatch into a pass.


class _Clock:
    """A fake monotonic clock: a timed-out process and a backoff wait each advance it by their seconds."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class _FlakyProcesses(_Processes):
    """_Processes whose first `failures[argv]` runs of an argv fail transiently: a timeout (the TimeoutExpired the real
    subprocess.run raises after `timeout` seconds) or a network error exit with its stderr."""

    def __init__(self, clock: _Clock, failures: dict, error=None, **kwargs):
        super().__init__(**kwargs)
        self.clock, self.failures, self.error, self.timeouts = clock, dict(failures), error, []

    def run(self, argv, **kwargs):
        key = tuple(argv)
        if self.failures.get(key, 0) > 0:
            self.failures[key] -= 1
            self.calls.append(list(argv))
            self.timeouts.append(kwargs["timeout"])
            if self.error is None:
                self.clock.now += kwargs["timeout"]
                raise subprocess.TimeoutExpired(list(argv), kwargs["timeout"])
            self.clock.now += 1
            return subprocess.CompletedProcess(list(argv), self.error[0], "", self.error[1])
        return super().run(argv, **kwargs)


CHECKOUT_READ = ("git", "ls-remote", CHECKOUT, "refs/tags/v7.0.0", "refs/tags/v7.0.0^{}")
PYTHON_READ = ("docker", "buildx", "imagetools", "inspect", f"python@{DIGEST}")


def _flaky(monkeypatch, failures: dict, error=None, **kwargs) -> _FlakyProcesses:
    clock = _Clock()
    monkeypatch.setattr(checker, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    return _processes(monkeypatch, _FlakyProcesses(clock, failures, error, **kwargs))


def test_prove_retries_a_timed_out_read_and_then_proves(tmp_path, monkeypatch, capsys):
    processes = _flaky(monkeypatch, {CHECKOUT_READ: 1})
    lines, problems = _prove(_pinned_tree(tmp_path))
    assert problems == []
    assert f"proved .github/workflows/x.yml:11: actions/checkout@{SHA} # v7.0.0" in lines
    assert processes.calls.count(list(CHECKOUT_READ)) == 2
    assert processes.clock.sleeps == [checker.RETRY_WAIT_SECONDS[0]]
    # One log line per retry, on stderr, naming the read, the attempt, the failure and the wait; the report is unchanged.
    err = capsys.readouterr().err.splitlines()
    assert err == [f"retry: git ls-remote {CHECKOUT} refs/tags/v7.0.0 refs/tags/v7.0.0^{{}}: attempt 1/{checker.PROCESS_ATTEMPTS} "
                   f"failed (exit {checker.TIMED_OUT}: TimeoutExpired); attempt 2 in {checker.RETRY_WAIT_SECONDS[0]} s"]


def test_prove_retries_a_network_error_exit_and_the_image_probe(tmp_path, monkeypatch, capsys):
    failures = {CHECKOUT_READ: 2, PYTHON_READ: 2}
    processes = _flaky(monkeypatch, failures, error=(128, "fatal: unable to access 'x': Could not resolve host: github.com\n"))
    _lines, problems = _prove(_pinned_tree(tmp_path))
    assert problems == []
    assert processes.calls.count(list(CHECKOUT_READ)) == 3 and processes.calls.count(list(PYTHON_READ)) == 3
    assert len(capsys.readouterr().err.splitlines()) == 4
    # A registry error of the same shape on the digest probe is retried the same way.
    processes = _flaky(monkeypatch, {PYTHON_READ: 1}, error=(1, "ERROR: failed to do request: Head x: net/http: TLS handshake timeout\n"))
    _lines, problems = _prove(_pinned_tree(tmp_path / "tls"))
    assert problems == [] and processes.calls.count(list(PYTHON_READ)) == 2


def test_prove_fails_after_three_timed_out_reads(tmp_path, monkeypatch, capsys):
    processes = _flaky(monkeypatch, {CHECKOUT_READ: 99})
    root = _pinned_tree(tmp_path)
    _lines, problems = _prove(root)
    assert checker.PROCESS_ATTEMPTS == 3
    assert processes.calls.count(list(CHECKOUT_READ)) == 3
    assert problems == [f".github/workflows/x.yml:11: actions/checkout@{SHA} # v7.0.0: prove: git ls-remote failed (exit "
                        f"{checker.TIMED_OUT}): TimeoutExpired: Command '{list(CHECKOUT_READ)}' timed out after "
                        f"{processes.timeouts[-1]} seconds"]
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 3 and err[-1].startswith(f"retry: git ls-remote {CHECKOUT} ") and err[-1].endswith(
        f"attempt 3/3 failed (exit {checker.TIMED_OUT}: TimeoutExpired); giving up")
    for name, value in (("REPO_ROOT", root), ("EXEMPTIONS", ()), ("DOCKERFILES", FIXTURE_DOCKERFILES)):
        monkeypatch.setattr(checker, name, value)
    _flaky(monkeypatch, {CHECKOUT_READ: 99})
    assert checker.main(["--prove"]) == 1
    assert "supply-chain proof: 1 problem(s)" in capsys.readouterr().out


def test_a_read_that_answered_is_never_retried(tmp_path, monkeypatch):
    # A wrong SHA (exit 0, another commit), a missing tag (exit 0, no entry), an unknown repository (exit 128, not found),
    # a missing digest (exit 1, not found) and a missing program (exit 127) each fail at once: one call, no wait.
    processes = _flaky(monkeypatch, {})
    _lines, problems = _prove(_pinned_tree(tmp_path, checkout=f"{SHA_B} # v7.0.0"))
    assert len(problems) == 1 and "not the pinned" in problems[0]
    assert processes.calls.count(list(CHECKOUT_READ)) == 1 and processes.clock.sleeps == []
    tags = {CHECKOUT: {"refs/tags/v7": SHA}, CODEQL: TAGS[CODEQL]}
    processes = _flaky(monkeypatch, {}, tags=tags)
    _lines, problems = _prove(_pinned_tree(tmp_path / "tag"))
    assert len(problems) == 1 and "tag v7.0.0 not found" in problems[0] and processes.calls.count(list(CHECKOUT_READ)) == 1
    images = {reference: DIGEST for reference in INSPECTED if not reference.startswith("python@")}
    processes = _flaky(monkeypatch, {}, tags={CODEQL: TAGS[CODEQL]}, images=images)
    _lines, problems = _prove(_pinned_tree(tmp_path / "gone"))
    assert len(problems) == 2 and processes.clock.sleeps == []
    assert processes.calls.count(list(CHECKOUT_READ)) == 1 and processes.calls.count(list(PYTHON_READ)) == 1

    def missing(argv, **kwargs):
        processes.calls.append(list(argv))
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    processes = _flaky(monkeypatch, {})
    monkeypatch.setattr(checker, "subprocess", SimpleNamespace(run=missing, TimeoutExpired=subprocess.TimeoutExpired))
    code, _out, err = checker.read_process(list(CHECKOUT_READ))
    assert code == 127 and err.startswith("FileNotFoundError") and len(processes.calls) == 1 and processes.clock.sleeps == []


def test_an_exit_zero_answer_is_never_retried_whatever_its_stderr_says(tmp_path, monkeypatch, capsys):
    # git prints network text on stderr and still answers (exit 0): a wrong commit, a missing tag and a right commit are
    # each judged at once, one call, no wait; so is an image probe that exits 0.
    noise = "warning: Connection reset by peer; Could not resolve host; 503 service unavailable; i/o timeout\n"

    class Noisy(_FlakyProcesses):
        def run(self, argv, **kwargs):
            completed = super().run(argv, **kwargs)
            return subprocess.CompletedProcess(completed.args, completed.returncode, completed.stdout, noise)

    for name, checkout, tags, expected in (
        ("wrong", f"{SHA_B} # v7.0.0", TAGS, [f"tag v7.0.0 is commit {SHA}, not the pinned {SHA_B}"]),
        ("gone", f"{SHA} # v7.0.0", {CHECKOUT: {"refs/tags/v7": SHA}, CODEQL: TAGS[CODEQL]}, [f"tag v7.0.0 not found in {CHECKOUT}"]),
        ("right", f"{SHA} # v7.0.0", TAGS, []),
    ):
        clock = _Clock()
        monkeypatch.setattr(checker, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
        processes = _processes(monkeypatch, Noisy(clock, {}, tags=tags))
        _lines, problems = _prove(_pinned_tree(tmp_path / name, checkout=checkout))
        assert len(problems) == len(expected) and all(problem.endswith(text) for problem, text in zip(problems, expected)), problems
        assert processes.calls.count(list(CHECKOUT_READ)) == 1 and processes.calls.count(list(PYTHON_READ)) == 1
        assert clock.sleeps == [] and capsys.readouterr().err == ""
    assert not checker.transient(0, noise)


def test_a_retry_never_turns_a_mismatch_into_a_pass(tmp_path, monkeypatch):
    # A timeout, then an answer: the answer is judged exactly as a first answer is. A wrong SHA still fails.
    processes = _flaky(monkeypatch, {CHECKOUT_READ: 1})
    _lines, problems = _prove(_pinned_tree(tmp_path, checkout=f"{SHA_B} # v7.0.0"))
    assert problems == [f".github/workflows/x.yml:11: actions/checkout@{SHA_B} # v7.0.0: prove: tag v7.0.0 is commit {SHA}, "
                        f"not the pinned {SHA_B}"]
    assert processes.calls.count(list(CHECKOUT_READ)) == 2
    # A not-found answer is never transient, whatever else its stderr says.
    for code, err in ((128, "fatal: repository 'x' not found\n"), (1, "ERROR: x: not found\n"), (1, "manifest unknown: i/o timeout\n"),
                      (128, "fatal: unable to access 'x': The requested URL returned error: 404\n"), (127, "FileNotFoundError: git\n"),
                      (0, ""), (1, "ERROR: unauthorized: authentication required\n")):
        assert not checker.transient(code, err), (code, err)
    for code, err in ((checker.TIMED_OUT, "TimeoutExpired: x"), (128, "fatal: unable to access 'x': Could not resolve host: github.com"),
                      (128, "fatal: unable to access 'x': Failed to connect to github.com port 443"), (128, "error: RPC failed; curl 56"),
                      (128, "fatal: the remote end hung up unexpectedly"), (128, "fatal: unable to access 'x': The requested URL returned error: 503"),
                      (1, "ERROR: x: dial tcp: lookup registry-1.docker.io: i/o timeout"), (1, "ERROR: x: connection reset by peer"),
                      (1, "ERROR: x: 429 Too Many Requests"), (1, "ERROR: x: toomanyrequests: rate limit")):
        assert checker.transient(code, err), (code, err)


def test_the_retries_keep_within_the_time_bound(tmp_path, monkeypatch, capsys):
    # Every attempt's timeout fits in what is left of the read's budget, and the attempts and waits of one read never
    # exceed PROCESS_BUDGET_SECONDS: with every attempt timing out, the read ends within the budget.
    assert checker.PROCESS_BUDGET_SECONDS < checker.PROCESS_ATTEMPTS * checker.PROCESS_TIMEOUT_SECONDS + sum(checker.RETRY_WAIT_SECONDS)
    processes = _flaky(monkeypatch, {CHECKOUT_READ: 99})
    code, _out, _err = checker.read_process(list(CHECKOUT_READ))
    assert code == checker.TIMED_OUT and processes.clock.now <= checker.PROCESS_BUDGET_SECONDS
    assert all(0 < timeout <= checker.PROCESS_TIMEOUT_SECONDS for timeout in processes.timeouts) and len(processes.timeouts) == 3
    assert processes.timeouts[-1] == checker.PROCESS_BUDGET_SECONDS - 2 * checker.PROCESS_TIMEOUT_SECONDS - sum(checker.RETRY_WAIT_SECONDS)
    # A budget too small for another attempt after the wait stops early instead of overrunning.
    monkeypatch.setattr(checker, "PROCESS_BUDGET_SECONDS", checker.PROCESS_TIMEOUT_SECONDS + 10)
    processes = _flaky(monkeypatch, {CHECKOUT_READ: 99})
    capsys.readouterr()
    code, _out, _err = checker.read_process(list(CHECKOUT_READ))
    assert code == checker.TIMED_OUT and len(processes.timeouts) == 1 and processes.clock.sleeps == []
    assert processes.clock.now <= checker.PROCESS_BUDGET_SECONDS
    assert capsys.readouterr().err.strip().endswith("giving up (the read's time budget is spent)")


# --- Node major (E17g) -----------------------------------------------------------------------------------------------

NODE_FROM = re.compile(r"(?im)^FROM\s+node:(?P<major>[^-@\s:]+)-alpine(?:@sha256:[0-9a-f]{64})?(?:\s|$)")
NODE_VERSION = re.compile(r"^(?P<major>\d+)(?:\.(?:\d+|x|\*))*$")


def _node_version_values(value) -> list:
    # Every value of a node-version key anywhere in a parsed workflow: a setup-node step's with:, a matrix, an env.
    if isinstance(value, dict):
        found = [item for key, item in value.items() if key == "node-version"]
        return found + [nested for item in value.values() for nested in _node_version_values(item)]
    if isinstance(value, list):
        return [nested for item in value for nested in _node_version_values(item)]
    return []


def _node_version_majors(workflow: dict) -> list[str | None]:
    values = []
    for value in _node_version_values(workflow):
        values.extend(value if isinstance(value, list) else [value])
    return [match["major"] if (match := NODE_VERSION.match(str(value))) else None for value in values]


def test_every_ci_node_version_equals_the_frontend_image_node_major():
    # E17g: CI tests the Node major the frontend image ships. Every node:<major>-alpine FROM in the checked Dockerfiles
    # names one major, and every node-version in every workflow (11-C's frontend-browser job included) is that major;
    # no workflow reads the version from a file instead.
    majors = [match["major"] for path in checker.DOCKERFILES
              for match in NODE_FROM.finditer((REPO_ROOT / path).read_text(encoding="utf-8"))]
    assert len(majors) == 3 and len(set(majors)) == 1 and majors[0].isdigit(), majors
    found = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        assert "node-version-file" not in text, path.name
        found[path.name] = _node_version_majors(yaml.safe_load(text))
    assert found["ci.yml"], "the frontend job sets no node-version"
    assert {name: versions for name, versions in found.items() if set(versions) - {majors[0]}} == {}
    setup = [step for step in _ci_jobs()["frontend"]["steps"] if str(step.get("uses", "")).startswith("actions/setup-node@")]
    assert len(setup) == 1 and str(setup[0]["with"]["node-version"]) == majors[0]
    # Control: a matrix value, an older major and a non-numeric alias are all found and refused.
    planted = {"jobs": {"x": {"strategy": {"matrix": {"node-version": ["22", "24.x"]}},
                              "steps": [{"with": {"node-version": "lts/*"}}]}}}
    assert sorted(_node_version_majors(planted), key=str) == sorted(["22", "24", None], key=str)
    assert [match["major"] for match in NODE_FROM.finditer("FROM node:22-alpine AS deps\nFROM node:lts-alpine\n")] == ["22", "lts"]


# --- Test tooling out of the runtime set (E17c) ----------------------------------------------------------------------

API_DIR = REPO_ROOT / "apps" / "api"
RUNTIME_FILE, DEV_FILE = "apps/api/requirements.txt", "apps/api/requirements-dev.txt"
# Both pip-audit runs ignore exactly the advisories of apps/api/audit-exceptions.json (none since P2-12-D-46's orjson
# exception ended), which scripts/check_audit_exceptions.py dates, binds to the lock and checks against these runs.
AUDIT_IGNORES = tuple(entry["id"] for entry in json.loads(
    (Path(__file__).resolve().parents[1] / "audit-exceptions.json").read_text(encoding="utf-8"))["exceptions"])
IGNORE_FLAGS = " ".join(f"--ignore-vuln {name}" for name in AUDIT_IGNORES)
AUDIT_GATE = f"pip-audit -r {RUNTIME_FILE} -r {DEV_FILE} {IGNORE_FLAGS}".strip()
LOCK_FILE = "apps/api/requirements.lock"
# pip applies --require-hashes to every requirement of one command, so the lock is installed by a command of its own.
LOCK_INSTALL = f"python -m pip install --require-hashes --no-deps -r {LOCK_FILE}"
PIP_CHECK = "python -m pip check"
PYTEST_RUN = re.compile(r"(?:^|[\s;&|(])(?:python3?\s+-m\s+)?pytest(?=\s|$)")


def _requirement_names(text: str) -> list[str]:
    # The distribution name of every requirement line (comments, blank lines and pip options skipped), PEP 503 form.
    names = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            names.append(re.sub(r"[-_.]+", "-", re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line)[0]).lower())
    return names


def test_runtime_requirements_hold_no_test_tooling():
    # The API image installs the hashed lock of requirements.txt only (Dockerfile), so no pytest or pytest plugin is in
    # it; the dev file holds exactly the pytest pin, additive to requirements.txt (no -r include, no runtime package
    # repeated).
    runtime = _requirement_names((API_DIR / "requirements.txt").read_text(encoding="utf-8"))
    assert len(runtime) >= 15 and [name for name in runtime if name == "pytest" or name.startswith("pytest-")] == []
    dev = (API_DIR / "requirements-dev.txt").read_text(encoding="utf-8")
    assert [line.strip() for line in dev.splitlines() if line.strip() and not line.strip().startswith("#")] == ["pytest==9.0.3"]
    assert set(_requirement_names(dev)).isdisjoint(runtime)
    dockerfile = (API_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements-dev" not in dockerfile and "pytest" not in dockerfile
    # Control: a pytest plugin and a pip option line are read as named.
    assert _requirement_names("-r other.txt\npytest_asyncio==1.0  # plugin\nPyJWT==2.15.1\n") == ["pytest-asyncio", "pyjwt"]


def _workflow_jobs() -> dict[str, dict]:
    jobs = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            jobs[f"{path.name}:{name}"] = job
    return jobs


def _install_problems(jobs: dict[str, dict]) -> tuple[set[str], list[str]]:
    # Every job that runs pytest, before its first pytest step: the runtime set from the hashed lock (LOCK_INSTALL, a
    # step of its own), then the dev file, then pip check. No job installs requirements.txt itself (the runtime set
    # comes from the lock only); no other job installs the dev file (the image-boundary-scan job builds what ships);
    # no step installs pytest by name.
    problems, runners = [], set()
    for name, job in jobs.items():
        runs = [str(step.get("run", "")).strip() for step in job.get("steps", [])]
        installs = [index for index, run in enumerate(runs) if re.search(r"\bpip\s+install\b", run)]
        dev = [index for index in installs if f"-r {DEV_FILE}" in runs[index]]
        tests = [index for index, run in enumerate(runs) if index not in installs and PYTEST_RUN.search(run)]
        problems += [f"{name}: installs pytest by name" for index in installs if PYTEST_RUN.search(runs[index])]
        problems += [f"{name}: installs {RUNTIME_FILE}" for index in installs if f"-r {RUNTIME_FILE}" in runs[index]]
        if tests:
            runners.add(name)
            first = tests[0]
            locked = [index for index in installs if runs[index] == LOCK_INSTALL and index < first]
            after = [index for index in dev if locked and locked[0] < index < first and LOCK_FILE not in runs[index]]
            checked = [index for index, run in enumerate(runs) if run == PIP_CHECK and after and after[0] < index < first]
            if not checked:
                problems.append(f"{name}: runs pytest without installing {LOCK_FILE} with --require-hashes --no-deps, "
                                f"then {DEV_FILE}, then pip check")
        elif dev:
            problems.append(f"{name}: installs {DEV_FILE} but runs no pytest")
    return runners, problems


def test_every_ci_job_that_runs_pytest_installs_the_dev_file():
    runners, problems = _install_problems(_workflow_jobs())
    assert problems == []
    assert runners == {"ci.yml:api-and-evaluation", "ci.yml:api-postgres-driver", "ci.yml:release-artifacts"}
    boundary = [str(step.get("run", "")).strip() for step in _ci_jobs()["api-image-boundary-scan"]["steps"]]
    assert boundary.index(PIP_CHECK) == boundary.index(LOCK_INSTALL) + 1
    # Controls: a pytest job on requirements.txt, a dev install in a job without pytest, a pytest install by name, the
    # lock and the dev file in one command, pip check before the dev install, no pip check; and a job that is right.
    missing = f"runs pytest without installing {LOCK_FILE} with --require-hashes --no-deps, then {DEV_FILE}, then pip check"
    dev_install, test = {"run": f"python -m pip install -r {DEV_FILE}"}, {"run": "python -m pytest -q x"}
    planted = {"a": {"steps": [{"run": f"python -m pip install -r {RUNTIME_FILE} -r {DEV_FILE}"}, {"run": PIP_CHECK}, test]},
               "b": {"steps": [{"run": LOCK_INSTALL}, dev_install, {"run": "python tools/x.py"}]},
               "c": {"steps": [{"run": "pip install pytest"}, {"run": "cd x && pytest"}]},
               "d": {"steps": [{"run": f"{LOCK_INSTALL} -r {DEV_FILE}"}, {"run": PIP_CHECK}, test]},
               "e": {"steps": [{"run": LOCK_INSTALL}, {"run": PIP_CHECK}, dev_install, test]},
               "f": {"steps": [{"run": LOCK_INSTALL}, dev_install, test]},
               "g": {"steps": [{"run": LOCK_INSTALL}, dev_install, {"run": PIP_CHECK}, test]}}
    assert _install_problems(planted) == ({"a", "c", "d", "e", "f", "g"}, [
        f"a: installs {RUNTIME_FILE}", f"a: {missing}", f"b: installs {DEV_FILE} but runs no pytest",
        "c: installs pytest by name", f"c: {missing}", f"d: {missing}", f"e: {missing}", f"f: {missing}"])


def test_pip_audit_gate_audits_both_requirement_files():
    # SC-11E-3: the "any known vulnerability" gate audits the dev file too, so pytest stays audited after the move. The
    # gate is the pip-audit run that writes no report (a later SBOM run with -f/-o is a separate invocation). It ignores
    # exactly the dated advisories of apps/api/audit-exceptions.json (none since P2-12-D-46 ended) and nothing else.
    gates = []
    for name, job in _ci_jobs().items():
        for step in job.get("steps", []):
            argv = shlex.split(str(step.get("run", "")))
            if argv[:1] == ["pip-audit"] and not {"-f", "--format", "-o", "--output"} & set(argv):
                gates.append((name, argv))
    assert [name for name, _ in gates] == ["api-and-evaluation"], gates
    argv = gates[0][1]
    files = [argv[index + 1] for index, arg in enumerate(argv) if arg in {"-r", "--requirement"}]
    ignored = [argv[index + 1] for index, arg in enumerate(argv) if arg == "--ignore-vuln"]
    assert sorted(files) == sorted([RUNTIME_FILE, DEV_FILE]) and ignored == list(AUDIT_IGNORES), argv
    assert len(argv) == 1 + 2 * len(files) + 2 * len(ignored), argv


def _pytest_imports(source: str, name: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source, filename=name)):
        modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                   else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        found += [f"{name}:{node.lineno}" for module in modules if module.split(".")[0] in {"pytest", "_pytest"}]
    return found


def test_no_app_script_or_tool_module_imports_pytest():
    # What ships or runs outside the test suite (the API package, scripts, tools) never imports pytest, so moving it
    # out of requirements.txt removes nothing they need.
    paths = [path for top in ("apps/api/app", "scripts", "tools") for path in sorted((REPO_ROOT / top).rglob("*.py"))
             if not SKIPPED_PARTS & set(path.relative_to(REPO_ROOT).parts)]
    assert len(paths) > 100
    found = [hit for path in paths
             for hit in _pytest_imports(path.read_text(encoding="utf-8"), path.relative_to(REPO_ROOT).as_posix())]
    assert found == []
    assert sorted(_pytest_imports("import os\nif True:\n    import pytest\nfrom _pytest.monkeypatch import x\n", "x.py")) == ["x.py:3", "x.py:4"]


# --- Hashed lock generation (E17c; OD-5 option (a), pip only, P2-12-D-11) -------------------------------------------

_lock_spec = importlib.util.spec_from_file_location("make_requirements_lock", REPO_ROOT / "scripts" / "make_requirements_lock.py")
lock = importlib.util.module_from_spec(_lock_spec)
sys.modules["make_requirements_lock"] = lock  # dataclasses looks the module up while building its classes
_lock_spec.loader.exec_module(lock)

LOCK_INPUT = "# runtime\nfastapi==0.137.2\nuvicorn[standard]==0.40.0\n# a floor\npydantic>=2.12.4,<3\n"
LINUX_313 = {"implementation_name": "cpython", "platform_machine": "x86_64", "platform_system": "Linux",
             "python_full_version": "3.13.18", "python_version": "3.13", "sys_platform": "linux"}
# Name as the report spells it, version, and whether the report names the file's sha256.
LOCK_RESOLUTION = (("fastapi", "0.137.2", True), ("uvicorn", "0.40.0", True), ("pydantic", "2.12.5", False),
                   ("pydantic_core", "2.41.5", True), ("Typing.Extensions", "4.15.0", True))


def _lock_file_bytes(spec: str) -> bytes:
    return f"distribution {spec}\n".encode("utf-8")


class _Pip:
    """Recorded pip: `--version`, a `--dry-run --report` resolution, `download --no-deps` and `hash`. `files` maps a
    `name==version` to the file names its download writes (one wheel by default). `direct` names the packages the
    report marks is_direct (a URL or a path), `report_version` is the report's format version, and `version_result`
    replaces `--version`'s (exit code, stdout, stderr)."""

    def __init__(self, environment=None, resolution=LOCK_RESOLUTION, report_sha256=None, files=None, direct=(),
                 report_version="1", version_result=None):
        self.environment = LINUX_313 if environment is None else environment
        self.resolution = resolution
        self.report_sha256 = report_sha256 or {}
        self.files = files or {}
        self.direct = set(direct)
        self.report_version = report_version
        self.version_result = version_result or (0, "pip 26.3 from /opt/python/site-packages/pip (python 3.13)\n", "")
        self.calls = []

    def run(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append(argv)
        assert argv[:3] == [sys.executable, "-m", "pip"], argv
        if argv[3:4] == ["--version"]:
            return subprocess.CompletedProcess(argv, *self.version_result)
        if argv[3:5] == ["install", "--dry-run"]:
            install = []
            for name, version, named in self.resolution:
                spec = f"{lock.canonical(name)}=={version}"
                sha = self.report_sha256.get(spec, hashlib.sha256(_lock_file_bytes(spec)).hexdigest())
                archive = {"hash": f"sha256={sha}", "hashes": {"sha256": sha}} if named else {}
                install.append({"download_info": {"url": f"https://files.example.test/{name}-{version}.whl", "archive_info": archive},
                                "is_direct": name in self.direct, "requested": True, "metadata": {"name": name, "version": version}})
            report = {"version": self.report_version, "pip_version": "26.3", "install": install, "environment": self.environment}
            Path(argv[argv.index("--report") + 1]).write_text(json.dumps(report), encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[3:5] == ["download", "--no-deps"]:
            destination, spec = Path(argv[argv.index("--dest") + 1]), argv[-1]
            for name in self.files.get(spec, [spec.replace("==", "-") + "-py3-none-any.whl"]):
                (destination / name).write_bytes(_lock_file_bytes(spec))
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[3:4] == ["hash"]:
            assert argv[4:6] == ["--algorithm", "sha256"], argv
            out = "".join(f"{path}:\n--hash=sha256:{hashlib.sha256(Path(path).read_bytes()).hexdigest()}\n" for path in argv[6:])
            return subprocess.CompletedProcess(argv, 0, out, "")
        raise AssertionError(f"unexpected process {argv}")


def _make_lock(root: Path, monkeypatch, pip: _Pip, text: str = LOCK_INPUT) -> tuple[int, Path]:
    monkeypatch.setattr(lock, "subprocess", SimpleNamespace(run=pip.run, TimeoutExpired=subprocess.TimeoutExpired))
    root.mkdir(parents=True, exist_ok=True)
    requirements = root / "requirements.txt"
    requirements.write_text(text, encoding="utf-8")
    output = root / "out" / "requirements.lock"
    return lock.main(["--requirements", str(requirements), "--output", str(output)]), output


def test_lock_generator_writes_a_hashed_lock_from_a_recorded_resolution(tmp_path, monkeypatch, capsys):
    pip = _Pip()
    code, output = _make_lock(tmp_path, monkeypatch, pip)
    assert code == 0
    digest = {spec: hashlib.sha256(_lock_file_bytes(spec)).hexdigest() for spec in (
        "fastapi==0.137.2", "pydantic==2.12.5", "pydantic-core==2.41.5", "typing-extensions==4.15.0", "uvicorn==0.40.0")}
    body = "".join(f"{spec} \\\n    --hash=sha256:{value}\n" for spec, value in digest.items())
    header = lock.render_lock([], {}, "requirements.txt", lock.lf_sha256(LOCK_INPUT))
    assert output.read_bytes() == (header + body).encode("utf-8")  # LF, sorted by PEP 503 name, one hash per package
    assert f"# Input: requirements.txt, sha256 of its LF text {hashlib.sha256(LOCK_INPUT.encode('utf-8')).hexdigest()}." in header
    assert "linux/x86_64 CPython 3.13" in header and "--require-hashes --no-deps" in header
    # The input digest is of the LF text: a CRLF checkout of the same file gives the same value.
    assert lock.lf_sha256(LOCK_INPUT.replace("\n", "\r\n")) == lock.lf_sha256(LOCK_INPUT)
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "pip 26.3 (python 3.13)"
    assert out[-1] == ("requirements lock: 0 problem(s); 5 package(s) locked with sha256 on linux/x86_64 CPython 3.13; "
                       "written to requirements.lock")
    # One resolution that installs nothing and ignores what is installed, one download per package, one hash call.
    install = [call for call in pip.calls if call[3:5] == ["install", "--dry-run"]]
    assert len(install) == 1 and "--ignore-installed" in install[0] and install[0][-2:] == ["-r", str(tmp_path / "requirements.txt")]
    assert [call[-1] for call in pip.calls if call[3:4] == ["download"]] == list(digest)
    assert [call[3] for call in pip.calls] == ["--version", "install", *["download"] * 5, "hash"]


@pytest.mark.parametrize("key, value", [("sys_platform", "win32"), ("platform_machine", "aarch64"),
                                        ("implementation_name", "pypy"), ("python_version", "3.14")])
def test_lock_generator_refuses_another_platform(tmp_path, monkeypatch, capsys, key, value):
    pip = _Pip(environment={**LINUX_313, key: value})
    code, output = _make_lock(tmp_path, monkeypatch, pip)
    assert code == 1 and not output.parent.exists()
    out = capsys.readouterr().out
    assert f"report: {key} is {value!r}, not {LINUX_313[key]!r}: the lock is made on linux/x86_64 CPython 3.13 only" in out
    assert out.splitlines()[-1] == "requirements lock: 1 problem(s); nothing written"
    assert not [call for call in pip.calls if call[3] in ("download", "hash")]  # refused before any fetch


def test_lock_generator_fails_on_a_hash_mismatch_or_a_fetch_that_is_not_one_file(tmp_path, monkeypatch, capsys):
    # The resolution names another sha256 for the file pip fetched: refused, nothing written.
    code, output = _make_lock(tmp_path / "a", monkeypatch, _Pip(report_sha256={"uvicorn==0.40.0": "0" * 64}))
    assert code == 1 and not output.parent.exists()
    assert f"the resolution named sha256:{'0' * 64}" in capsys.readouterr().out
    # A fetch that yields two files, or none, is refused.
    files = {"fastapi==0.137.2": ["fastapi-0.137.2.tar.gz", "fastapi-0.137.2-py3-none-any.whl"], "pydantic==2.12.5": []}
    code, output = _make_lock(tmp_path / "b", monkeypatch, _Pip(files=files))
    out = capsys.readouterr().out
    assert code == 1 and not output.parent.exists()
    assert "fetch: fastapi==0.137.2: 2 files fetched, not one" in out and "fetch: pydantic==2.12.5: 0 files fetched, not one" in out


def test_lock_generator_fails_when_a_requirement_is_not_resolved_at_its_pin(tmp_path, monkeypatch, capsys):
    resolution = (("fastapi", "0.137.1", True), ("pydantic", "3.0.0", True), ("pydantic", "2.12.5", True))
    code, output = _make_lock(tmp_path, monkeypatch, _Pip(resolution=resolution))
    out = capsys.readouterr().out
    assert code == 1 and not output.parent.exists()
    assert "requirements:2: fastapi resolved to 0.137.1, outside ==0.137.2" in out
    assert "requirements:3: uvicorn==0.40.0 is not in the resolution" in out
    assert "report: pydantic resolves more than once" in out
    # Each range bound is read: 3.0.0 is outside <3, 2.12.3 below the floor, 2.12.4 and 2.99 inside; a pre-release is
    # not compared.
    pydantic = ((">=", "2.12.4"), ("<", "3"))
    assert [lock.satisfies(version, pydantic) for version in ("3.0.0", "2.12.3", "2.12.4", "2.99", "2.12.5rc1")] == [False, False, True, True, None]
    # Input lines the lock does not read are refused, not skipped.
    requirements, problems = lock.parse_requirements("-r other.txt\nx==1; python_version<'3.14'\ny @ https://h.test/y.whl\nz~=1.0\nw\n")
    assert requirements == [] and len(problems) == 5


@pytest.mark.parametrize("pip_options, expected, problems", [
    ({"direct": ("uvicorn",)}, "report: uvicorn resolves from a URL or a path, not by name and version", 1),
    ({"report_version": "2"}, "report: version '2', not '1'", 1),
    # An empty resolution: refused as such, and each of the three input lines is reported as not resolved as well.
    ({"resolution": ()}, "report: no package resolved", 4),
], ids=["direct-reference", "report-version", "empty-resolution"])
def test_lock_generator_refuses_a_direct_reference_another_report_version_or_an_empty_resolution(
        tmp_path, monkeypatch, capsys, pip_options, expected, problems):
    pip = _Pip(**pip_options)
    code, output = _make_lock(tmp_path, monkeypatch, pip)
    out = capsys.readouterr().out.splitlines()
    assert code == 1 and not output.parent.exists()
    assert expected in out
    assert out[-1] == f"requirements lock: {problems} problem(s); nothing written"
    assert [call[3] for call in pip.calls] == ["--version", "install"]  # refused before any fetch or hash


@pytest.mark.parametrize("version_result, expected", [
    ((2, "", "ERROR: pip is broken\n"), "pip --version failed (exit 2): ERROR: pip is broken"),
    ((0, "not a pip version line\n", ""), "pip --version failed (exit 0): not a pip version line"),
    ((0, "pip 26.2 from /opt/python/site-packages/pip (python 3.13)\n", ""),
     "pip is 26.2, not 26.3: the lock is made with the pip CI installs"),
    ((0, "pip 26.3.1 from /opt/python/site-packages/pip (python 3.13)\n", ""),
     "pip is 26.3.1, not 26.3: the lock is made with the pip CI installs"),
], ids=["nonzero-exit", "unreadable-output", "an-older-pip", "a-newer-pip"])
def test_lock_generator_stops_when_pip_version_fails(tmp_path, monkeypatch, capsys, version_result, expected):
    pip = _Pip(version_result=version_result)
    code, output = _make_lock(tmp_path, monkeypatch, pip)
    out = capsys.readouterr().out.splitlines()
    assert code == 1 and not output.parent.exists()
    assert out == [expected, "requirements lock: 1 problem(s); nothing written"]
    assert [call[3] for call in pip.calls] == ["--version"]  # nothing resolved, fetched or hashed


def test_the_lock_runs_this_interpreter_with_the_pip_ci_installs(tmp_path, monkeypatch, capsys):
    # The pip that makes the lock is the one this interpreter has, at the version every CI job installs; without an
    # interpreter path nothing runs (never a python found on PATH).
    assert f"pip=={lock.EXPECTED_PIP}" == PIP_PIN
    monkeypatch.setattr(lock.sys, "executable", "")
    pip = _Pip()
    with pytest.raises(ValueError, match="not on the allow-list"):
        _make_lock(tmp_path, monkeypatch, pip)
    with pytest.raises(ValueError, match="not on the allow-list"):
        lock.run_process(["", "-m", "pip", "--version"])
    assert pip.calls == [] and capsys.readouterr().out == ""


def test_the_real_requirements_parse_for_the_lock():
    # Every line of the real input is one the lock reads: a name with ==, or the pydantic range; no option or marker.
    text = (API_DIR / "requirements.txt").read_text(encoding="utf-8")
    requirements, problems = lock.parse_requirements(text)
    assert problems == [] and [requirement.name for requirement in requirements] == _requirement_names(text)
    ranges = {requirement.name: requirement.specifiers for requirement in requirements if requirement.specifiers[0][0] != "=="}
    assert ranges == {"pydantic": ((">=", "2.12.4"), ("<", "3"))}
    assert all(len(requirement.specifiers) == 1 for requirement in requirements if requirement.name not in ranges)


def test_every_lock_process_is_on_the_argv_allow_list(tmp_path, monkeypatch):
    assert lock.ALLOWED_ARGUMENTS == (("-m", "pip", "--version"), ("-m", "pip", "install", "--dry-run"),
                                      ("-m", "pip", "download", "--no-deps"), ("-m", "pip", "hash"))
    pip = _Pip()
    assert _make_lock(tmp_path, monkeypatch, pip)[0] == 0
    used = {allowed for call in pip.calls for allowed in lock.ALLOWED_ARGUMENTS if tuple(call[1: len(allowed) + 1]) == allowed}
    assert all(any(tuple(call[1: len(allowed) + 1]) == allowed for allowed in lock.ALLOWED_ARGUMENTS) for call in pip.calls)
    assert used == set(lock.ALLOWED_ARGUMENTS) and {call[0] for call in pip.calls} == {sys.executable}
    count = len(pip.calls)
    # A python found on PATH is refused even for an allowed pip command: only this interpreter runs.
    for argv in ([sys.executable, "-m", "pip", "install", "-r", "x.txt"], [sys.executable, "-m", "pip", "download", "x"],
                 ["pip", "--version"], ["python", "-m", "pip", "--version"], ["", "-m", "pip", "--version"],
                 ["curl", "https://example.invalid"], ["gcloud", "auth", "list"]):
        with pytest.raises(ValueError, match="not on the allow-list"):
            lock.run_process(argv)
    assert len(pip.calls) == count  # refused before any process starts


def test_the_requirements_lock_job_is_marked_as_not_a_required_check():
    # M E.63: a new job is not a required check unless branch protection adds it (owner item, E24). The lock job is
    # none of P1-D-12's required checks and no required check needs it, so its header says so. The committed lock does
    # not depend on it: the required api-and-evaluation and api-postgres (through both api-postgres-driver legs) install
    # the committed lock with --require-hashes --no-deps and run pip check.
    required = ("api-and-evaluation", "api-postgres", "frontend")
    jobs = _ci_jobs()
    assert all(name in jobs for name in required) and "requirements-lock" not in required

    def needs(name: str) -> set[str]:
        value = jobs[name].get("needs", [])
        direct = {value} if isinstance(value, str) else set(value)
        return direct.union(*(needs(other) for other in direct))

    assert not any("requirements-lock" in needs(name) for name in required)
    header = re.search(r"(?m)((?:^  #[^\n]*\n)+)  requirements-lock:$", CI_WORKFLOW.read_text(encoding="utf-8"))
    assert header is not None
    text = " ".join(line.strip().removeprefix("#").strip() for line in header.group(1).splitlines())
    assert ("It is not a required check (P1-D-12 names api-and-evaluation, api-postgres and frontend), and the committed "
            "lock does not depend on it: api-and-evaluation and both api-postgres legs install the committed lock with "
            "--require-hashes --no-deps and run pip check, so a lock that does not install blocks a merge there.") in text
    assert "api-postgres-driver" in needs("api-postgres")
    for name in ("api-and-evaluation", "api-postgres-driver"):
        runs = [str(step.get("run", "")).strip() for step in jobs[name]["steps"]]
        assert LOCK_INSTALL in runs and PIP_CHECK in runs[runs.index(LOCK_INSTALL):], name


def test_make_requirements_lock_is_classified_by_the_gate():
    # 11-A's cloud-write gate: the script imports subprocess, so it is execute-capable by rule; every argv that reaches its
    # process call resolves to the literal python, never a cloud CLI or an unreadable program; it names no cloud write.
    source = (REPO_ROOT / "scripts" / "make_requirements_lock.py").read_text(encoding="utf-8")
    script = Script("make_requirements_lock.py", source)
    assert classify("make_requirements_lock.py", script) == "execute-capable"
    invocations = script.invocations()
    assert len(invocations) == 4 and {invocation.program for invocation in invocations} == {frozenset({"python"})}
    assert not any(is_cloud_write(invocation) for invocation in invocations)
    assert gate({"make_requirements_lock.py": source}) == [] and text_write_commands(source) == []


def test_ci_generates_uploads_and_installs_the_requirements_lock():
    # The requirements-lock job makes the lock on ubuntu-latest (x86_64) with CPython 3.13, uploads exactly that file
    # with the upload-artifact SHA every workflow uses, then installs it into a fresh environment with
    # --require-hashes --no-deps and runs pip check. No other job runs the generator or reads the artifact's lock; every
    # other --require-hashes install is of the committed lock, as LOCK_INSTALL.
    job = _ci_jobs()["requirements-lock"]
    assert job["runs-on"] == "ubuntu-latest" and "needs" not in job and "if" not in job
    steps = job["steps"]
    setup = [step for step in steps if str(step.get("uses", "")).startswith("actions/setup-python@")]
    assert len(setup) == 1 and str(setup[0]["with"]["python-version"]) == "3.13"
    output = "$RUNNER_TEMP/requirements-lock/requirements.lock"
    runs = [str(step.get("run", "")) for step in steps]
    generate = runs.index(f'python scripts/make_requirements_lock.py --output "{output}"')
    upload = [index for index, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert upload == [generate + 1] and "if" not in steps[upload[0]]
    assert steps[upload[0]]["with"] == {"name": "requirements-lock", "path": "${{ runner.temp }}/requirements-lock/requirements.lock",
                                        "if-no-files-found": "error", "retention-days": 90}
    assert runs[upload[0] + 1].splitlines() == [
        'python -m venv "$RUNNER_TEMP/lock-venv"',
        f'"$RUNNER_TEMP/lock-venv/bin/python" -m pip install --require-hashes --no-deps -r "{output}"',
        '"$RUNNER_TEMP/lock-venv/bin/python" -m pip check']
    jobs = _workflow_jobs()
    uploads = {step["uses"] for other in jobs.values() for step in other.get("steps", [])
               if str(step.get("uses", "")).startswith("actions/upload-artifact@")}
    assert len(uploads) == 1, uploads
    # The other readers of the committed lock install nothing: api-and-evaluation's SBOM run (PYTHON_SBOM), and in each
    # tools-installing job the constraints step and the lock-still-installed check (SC-11E-46).
    others = [f"{name}: {run}" for name, other in jobs.items() if name != "ci.yml:requirements-lock"
              for run in (str(step.get("run", "")).strip() for step in other.get("steps", []))
              if "make_requirements_lock" in run or "requirements-lock/" in run
              or (("requirements.lock" in run or "--require-hashes" in run) and run != LOCK_INSTALL
                  and (name, run) != ("ci.yml:api-and-evaluation", PYTHON_SBOM) and not _reads_the_lock_only(run))]
    assert others == []
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"(?m)^  # Phase 11 \(supply chain\):[^\n]*\n(?:  #[^\n]*\n)*  requirements-lock:$", text)
    assert re.search(r"(?m)^      # Phase 11 \(supply chain\):[^\n]*\n(?:      #[^\n]*\n)*      - run: python scripts/make_requirements_lock\.py ", text)


# --- The committed hashed lock (E17c; OD-5 option (a), pip only, P2-12-D-11) -----------------------------------------
# apps/api/requirements.lock is the requirements-lock artifact of CI run 49283966205, committed byte for byte.

LOCK_PATH = API_DIR / "requirements.lock"
LOCK_HEADER_LINES = 5
LOCK_ENTRY = re.compile(r"(?P<name>[a-z0-9]+(?:-[a-z0-9]+)*)==(?P<version>[^\s\\]+) \\\n    --hash=sha256:(?P<sha256>[0-9a-f]{64})\n")
# What each extras line of requirements.txt adds on linux/x86_64 CPython 3.13 (uvicorn's standard extra, psycopg's
# binary build, the connector's pg8000 driver).
EXTRA_PACKAGES = {"uvicorn": {"httptools", "python-dotenv", "pyyaml", "uvloop", "watchfiles", "websockets"},
                  "psycopg": {"psycopg-binary"}, "cloud-sql-python-connector": {"pg8000"}}
IMAGE_LOCK_COPY = "COPY apps/api/requirements.lock ./requirements.lock"
IMAGE_LOCK_INSTALL = "RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock"


def _lock_entries(text: str) -> tuple[list[str], list[tuple[str, str, str]], str]:
    """(header lines, [(name, version, sha256)], rest) of a lock's text: its five header comment lines, then entries of
    one `name==version \\` line and exactly one `    --hash=sha256:<64 hex>` line each; rest is what no entry matched."""
    lines = text.splitlines(keepends=True)
    header, body, entries, position = lines[:LOCK_HEADER_LINES], "".join(lines[LOCK_HEADER_LINES:]), [], 0
    while match := LOCK_ENTRY.match(body, position):
        entries.append((match["name"], match["version"], match["sha256"]))
        position = match.end()
    return [line.rstrip("\n") for line in header], entries, body[position:]


def test_lock_covers_every_resolved_package_with_a_hash():
    # Every entry is a PEP 503 name at one version with exactly one sha256 (the one file pip fetched on linux/x86_64
    # CPython 3.13), sorted and unique, nothing else after the header, and the whole file is the generator's own output
    # for those entries (render_lock), so no entry was edited by hand. pip check after the install, in the image and in
    # CI, shows that the set is closed under its dependencies.
    text = LOCK_PATH.read_text(encoding="utf-8")
    header, entries, rest = _lock_entries(text)
    assert rest == "" and all(line.startswith("# ") for line in header)
    names = [name for name, _, _ in entries]
    assert len(entries) > len(_requirement_names((API_DIR / "requirements.txt").read_text(encoding="utf-8")))
    assert names == sorted(set(names)) and names == [lock.canonical(name) for name in names]
    assert len({sha256 for _, _, sha256 in entries}) == len(entries)
    input_sha256 = re.fullmatch(r"# Input: apps/api/requirements\.txt, sha256 of its LF text ([0-9a-f]{64})\.", header[3])[1]
    rendered = lock.render_lock([lock.Package(name, version, None) for name, version, _ in entries],
                                {name: sha256 for name, _, sha256 in entries}, RUNTIME_FILE, input_sha256)
    assert rendered == text
    # Controls: a deleted hash line, a second hash line and a hand-added line each leave text no entry matches.
    first_hash = text.index("    --hash=")
    hash_line = text[first_hash: text.index("\n", first_hash) + 1]
    for broken in (text.replace(hash_line, "", 1), text.replace(hash_line, hash_line * 2, 1), text + "extra==1.0\n"):
        assert _lock_entries(broken)[2] != ""


def test_lock_agrees_with_requirements_txt_pins():
    # The lock is of the committed requirements.txt (its header names the sha256 of that file's LF text, so any edit of
    # requirements.txt needs a new lock); every requirement is in the lock at its == pin or inside its range (pydantic),
    # with what its extras add; no test tooling or dev-file package is in it.
    text = (API_DIR / "requirements.txt").read_text(encoding="utf-8")
    header, entries, _ = _lock_entries(LOCK_PATH.read_text(encoding="utf-8"))
    assert header[3] == f"# Input: {RUNTIME_FILE}, sha256 of its LF text {lock.lf_sha256(text)}."
    versions = {name: version for name, version, _ in entries}
    requirements, problems = lock.parse_requirements(text)
    assert problems == [] and len(requirements) >= 15
    for requirement in requirements:
        assert lock.satisfies(versions.get(requirement.name, "0"), requirement.specifiers), requirement
    extras = {lock.canonical(match["name"]) for line in text.splitlines()
              if (match := lock.REQUIREMENT.match(line.split("#", 1)[0].strip())) and match["extras"]}
    assert extras == set(EXTRA_PACKAGES)
    assert set().union(*EXTRA_PACKAGES.values()) <= set(versions)
    assert versions["psycopg-binary"] == versions["psycopg"]
    dev = set(_requirement_names((API_DIR / "requirements-dev.txt").read_text(encoding="utf-8")))
    assert not dev & set(versions) and not [name for name in versions if name == "pytest" or name.startswith("pytest-")]
    # Controls: an edited requirements.txt no longer matches the header, and a pin the lock does not hold fails.
    assert lock.lf_sha256(text.replace("fastapi==", "fastapi ==", 1)) != lock.lf_sha256(text)
    assert lock.satisfies(versions["fastapi"], (("==", "0.0.1"),)) is False


def _image_install_problems(dockerfile: str) -> list[str]:
    # The image installs the runtime set from the copied lock only, with --require-hashes --no-deps, then pip check, both
    # before ARG GIT_SHA (G15); requirements.txt, the dev file and the generator are never in it.
    lines = [line.strip() for line in dockerfile.splitlines() if line.strip() and not line.strip().startswith("#")]
    installs = [line for line in lines if re.search(r"\bpip\s+install\b", line)]
    if installs != [IMAGE_LOCK_INSTALL]:
        return [f"pip install lines: {installs}"]
    index, problems = lines.index(IMAGE_LOCK_INSTALL), []
    if IMAGE_LOCK_COPY not in lines[:index]:
        problems.append("the lock is not copied before the install")
    if lines[index + 1: index + 2] != ["RUN pip check"]:
        problems.append("pip check does not follow the install")
    if not [number for number, line in enumerate(lines) if line.startswith("ARG GIT_SHA") and number > index + 1]:
        problems.append("the install and pip check are not before ARG GIT_SHA")
    problems += [f"names {word}" for word in ("requirements.txt", "requirements-dev", "make_requirements_lock")
                 if word in "\n".join(lines)]
    return problems


def test_image_installs_only_from_the_lock_with_require_hashes():
    import fnmatch

    assert _image_install_problems((API_DIR / "Dockerfile").read_text(encoding="utf-8")) == []
    ignored = [line.strip() for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
               if line.strip() and not line.startswith("#")]
    assert not [pattern for pattern in ignored if fnmatch.fnmatch(LOCK_FILE, pattern.lstrip("/").removeprefix("**/"))]
    # CI installs the runtime set the same way: every step outside the requirements-lock job that names the lock is
    # LOCK_INSTALL, followed by pip check in its job, in exactly the jobs that install the API's dependencies; the
    # exceptions read the lock and install nothing: api-and-evaluation's SBOM run (PYTHON_SBOM), and the constraints step
    # and the lock-still-installed check of each tools-installing job (SC-11E-46).
    installing = set()
    for name, job in _workflow_jobs().items():
        runs = [str(step.get("run", "")).strip() for step in job.get("steps", [])]
        for index, run in enumerate(runs):
            if ("requirements.lock" in run and name != "ci.yml:requirements-lock" and (name, run) != ("ci.yml:api-and-evaluation", PYTHON_SBOM)
                    and not _reads_the_lock_only(run)):
                assert run == LOCK_INSTALL and PIP_CHECK in runs[index + 1:], (name, run)
                installing.add(name)
    assert installing == {"ci.yml:api-and-evaluation", "ci.yml:api-image-boundary-scan", "ci.yml:api-postgres-driver",
                          "ci.yml:frontend-browser", "ci.yml:release-artifacts"}
    # Controls: the image as it was before the lock, the lock without pip check, and the lock beside requirements.txt.
    tail = "ARG GIT_SHA=unknown\n"
    before = "COPY apps/api/requirements.txt ./requirements.txt\nRUN pip install --no-cache-dir -r requirements.txt\n"
    assert _image_install_problems(before + tail) == ["pip install lines: ['RUN pip install --no-cache-dir -r requirements.txt']"]
    assert _image_install_problems(f"{IMAGE_LOCK_COPY}\n{IMAGE_LOCK_INSTALL}\n{tail}") == [
        "pip check does not follow the install", "the install and pip check are not before ARG GIT_SHA"]
    assert _image_install_problems(f"{IMAGE_LOCK_COPY}\n{IMAGE_LOCK_INSTALL}\nRUN pip check\n") == [
        "the install and pip check are not before ARG GIT_SHA"]
    assert _image_install_problems(f"{IMAGE_LOCK_INSTALL}\nRUN pip check\n{tail}") == ["the lock is not copied before the install"]
    beside = f"COPY apps/api/requirements.txt ./\n{IMAGE_LOCK_COPY}\n{IMAGE_LOCK_INSTALL}\nRUN pip check\n{tail}"
    assert _image_install_problems(beside) == ["names requirements.txt"]


# --- The dependency SBOMs (E17d; AC-11-6 "SBOMs checked in CI") ------------------------------------------------------
# pip-audit and cyclonedx-python-lib are pinned to the versions CI resolved in run 46641387439 (SC-11E-4).

PYTHON_SBOM = ('pip-audit -r apps/api/requirements.lock --require-hashes --disable-pip ' + (IGNORE_FLAGS + ' ' if IGNORE_FLAGS else '')
               + '-f cyclonedx-json -o "$RUNNER_TEMP/sbom-python.cdx.json"')
NPM_SBOM = 'npm sbom --sbom-format cyclonedx > "$RUNNER_TEMP/sbom-npm.cdx.json"'
SBOM_TOOLS = ("pip-audit==2.10.1", "cyclonedx-python-lib==11.14.0")


def _sbom_wiring_problems(jobs: dict[str, dict]) -> list[str]:
    # In each job: the generator, then check_sbom.py on its output, then the upload of that file with if: always() and
    # 90-day retention. api-and-evaluation installs pip-audit and cyclonedx-python-lib at exact versions before its
    # generator; the frontend job runs npm sbom in apps/frontend and sets up Python 3.13 before its check. No other job
    # runs check_sbom.py.
    problems = []
    for job_name, kind, generator in (("api-and-evaluation", "python", PYTHON_SBOM), ("frontend", "npm", NPM_SBOM)):
        steps = jobs.get(job_name, {}).get("steps", [])
        runs = [str(step.get("run", "")).strip() for step in steps]
        check = f'python scripts/check_sbom.py {kind} "$RUNNER_TEMP/sbom-{kind}.cdx.json"'
        if runs.count(generator) != 1 or runs.count(check) != 1:
            problems.append(f"{job_name}: not one {kind} SBOM generator and one check")
            continue
        made, checked = runs.index(generator), runs.index(check)
        if checked < made:
            problems.append(f"{job_name}: the {kind} check runs before its generator")
        uploads = [index for index, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/upload-artifact@")
                   and (step.get("with") or {}).get("name") == f"sbom-{kind}"]
        if len(uploads) != 1 or uploads[0] < checked:
            problems.append(f"{job_name}: no single upload of sbom-{kind} after its check")
        else:
            upload = steps[uploads[0]]
            if upload.get("if") != "always()":
                problems.append(f"{job_name}: the sbom-{kind} upload does not run if: always()")
            settings = upload.get("with") or {}
            if settings.get("retention-days") != 90 or settings.get("path") != "${{ runner.temp }}/sbom-" + kind + ".cdx.json":
                problems.append(f"{job_name}: the sbom-{kind} upload is not of its file with retention-days 90")
        if kind == "python":
            installs = [index for index, run in enumerate(runs) if re.search(r"\bpip\s+install\b", run) and "pip-audit" in run]
            if len(installs) != 1 or installs[0] > made or not set(SBOM_TOOLS) <= set(shlex.split(runs[installs[0]])):
                problems.append(f"{job_name}: pip-audit and cyclonedx-python-lib are not installed at {', '.join(SBOM_TOOLS)} "
                                "before the generator")
        else:
            if steps[made].get("working-directory") != "apps/frontend":
                problems.append(f"{job_name}: npm sbom does not run in apps/frontend")
            setup = [index for index, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/setup-python@")
                     and str((step.get("with") or {}).get("python-version")) == "3.13"]
            if not setup or setup[0] > checked:
                problems.append(f"{job_name}: Python 3.13 is not set up before the npm check")
    for job_name, job in jobs.items():
        if job_name not in ("api-and-evaluation", "frontend") and any(
                "check_sbom.py" in str(step.get("run", "")) for step in job.get("steps", [])):
            problems.append(f"{job_name}: runs check_sbom.py")
    return problems


def test_ci_generates_checks_and_uploads_both_sboms():
    import copy

    jobs = _ci_jobs()
    assert _sbom_wiring_problems(jobs) == []
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    for generator in (PYTHON_SBOM, NPM_SBOM):
        assert re.search(r"(?m)^      # Phase 11 \(supply chain\):[^\n]*\n(?:      #[^\n]*\n)*      - run: " + re.escape(generator) + "$", text)
    # The SBOM run is not the vulnerability gate: the gate stays the report-free pip-audit run before it.
    runs = [str(step.get("run", "")).strip() for step in jobs["api-and-evaluation"]["steps"]]
    assert runs.index(AUDIT_GATE) < runs.index(PYTHON_SBOM)

    # Controls: each break of the wiring is found.
    def broken(change) -> list[str]:
        planted = copy.deepcopy(jobs)
        change(planted)
        return _sbom_wiring_problems(planted)

    def without(job: str, keep):
        return lambda planted: planted[job].__setitem__("steps", [step for step in planted[job]["steps"] if keep(step)])

    def upload(planted, job: str) -> dict:
        return next(step for step in planted[job]["steps"] if str(step.get("uses", "")).startswith("actions/upload-artifact@")
                    and step["with"]["name"].startswith("sbom-"))

    assert broken(without("frontend", lambda step: "check_sbom.py" not in str(step.get("run", "")))) == [
        "frontend: not one npm SBOM generator and one check"]
    assert broken(without("api-and-evaluation", lambda step: str(step.get("run", "")) != PYTHON_SBOM)) == [
        "api-and-evaluation: not one python SBOM generator and one check"]
    assert broken(lambda planted: upload(planted, "frontend").pop("if")) == [
        "frontend: the sbom-npm upload does not run if: always()"]
    assert broken(lambda planted: upload(planted, "api-and-evaluation").pop("if")) == [
        "api-and-evaluation: the sbom-python upload does not run if: always()"]
    assert broken(lambda planted: upload(planted, "api-and-evaluation")["with"].__setitem__("retention-days", 30)) == [
        "api-and-evaluation: the sbom-python upload is not of its file with retention-days 90"]
    assert broken(without("frontend", lambda step: not str(step.get("uses", "")).startswith("actions/setup-python@"))) == [
        "frontend: Python 3.13 is not set up before the npm check"]
    assert broken(lambda planted: planted["api-and-evaluation"].__setitem__("steps", [
        dict(step, run=step["run"].replace(SBOM_TOOLS[0], "pip-audit")) if "run" in step else step
        for step in planted["api-and-evaluation"]["steps"]])) == [
        "api-and-evaluation: pip-audit and cyclonedx-python-lib are not installed at pip-audit==2.10.1, "
        "cyclonedx-python-lib==11.14.0 before the generator"]
    assert broken(lambda planted: planted["frontend"]["steps"].reverse()) == [
        "frontend: the npm check runs before its generator", "frontend: no single upload of sbom-npm after its check",
        "frontend: Python 3.13 is not set up before the npm check"]
    assert broken(lambda planted: planted["api-postgres"]["steps"].append(
        {"run": 'python scripts/check_sbom.py npm "$RUNNER_TEMP/x.json"'})) == ["api-postgres: runs check_sbom.py"]


# --- Review fixes after C13 (SC-11E-41, SC-11E-42) -------------------------------------------------------------------
# The checker fails closed by construction: YAML and Dockerfile lines outside a small set of accepted forms, and any line
# that names a container tool and is not a reviewed line, are refused (F1-F3, CI-3, the follow-up's V1-V3).


def test_a_flow_style_workflow_reference_fails_closed(tmp_path):
    # Valid YAML the block reader cannot turn into an entry is a violation, never skipped: a flow-mapping step, a flow
    # step with a flow `with:`, a quoted flow key, a flow-mapping service, a flow container and a flow services map.
    for number, (steps, extra, line) in enumerate((
        ("      - {uses: actions/checkout@v4}\n", "", 8),
        ("      - { uses: actions/setup-python@main, with: {python-version: '3.13'} }\n", "", 8),
        (f"      - {{\"uses\": \"actions/checkout@{SHA}\"}} # v7.0.0\n", "", 8),
        ("      - run: echo\n", "    services:\n      pg: {image: postgres:16}\n", 8),
        ("      - run: echo\n", "    container: {image: node:24-alpine}\n", 7),
        ("      - run: echo\n", "    services: {pg: {image: postgres:16}}\n", 7),
    )):
        root = _tree(tmp_path / str(number), {".github/workflows/x.yml": _workflow(steps, extra)})
        assert _problems(root) == [f".github/workflows/x.yml:{line}: {checker.RULE_UNPARSED}"], (steps, extra)
    # Controls: block style passes, and a quoted step name or run value that mentions "image:" is not a reference.
    steps = (f"      - name: 'Build the image: api'\n        uses: actions/checkout@{SHA} # v7.0.0\n"
             "      - run: \"echo image: none\"\n")
    services = f"    services:\n      pg:\n        image: postgres:16@{DIGEST}\n"
    root = _tree(tmp_path / "block", {".github/workflows/x.yml": _workflow(steps, services)})
    assert _problems(root) == []


def test_a_flow_style_cloud_build_step_fails_closed(tmp_path):
    text = ("steps:\n  - {name: bash, args: ['-c', 'true']}\n"
            f"  - {{id: build, name: 'gcr.io/cloud-builders/docker@{DIGEST}', args: [build, .]}}\n")
    root = _tree(tmp_path, {"infra/cloudbuild/x.yaml": text})
    assert _problems(root) == [f"infra/cloudbuild/x.yaml:2: {checker.RULE_UNPARSED}", f"infra/cloudbuild/x.yaml:3: {checker.RULE_UNPARSED}"]
    # So is a flow sequence in a step's args; the block form of the same arguments passes.
    root = _tree(tmp_path / "args", {"infra/cloudbuild/x.yaml": f"steps:\n  - name: bash@{DIGEST}\n    args: ['-c', 'name: x']\n"})
    assert _problems(root) == [f"infra/cloudbuild/x.yaml:{line}: {checker.RULE_STEP_FORM}" for line in (2, 3)]
    root = _tree(tmp_path / "block", {"infra/cloudbuild/x.yaml": f"steps:\n  - name: bash@{DIGEST}\n    args:\n      - -c\n      - 'name: x'\n"})
    assert _problems(root) == []


def test_a_dockerfile_copy_from_an_external_image_needs_a_digest(tmp_path):
    base = f"FROM python:3.13-slim@{DIGEST} AS build\nRUN true\nFROM build AS next\n"
    form = checker.RULE_DOCKERFILE_FORM
    cases = (
        ("COPY --from=busybox:latest /bin/busybox /bin/busybox\n", checker.RULE_COPY_FROM),
        ("COPY --chown=1:1 --from=alpine:3 /etc/os-release /x\n", checker.RULE_COPY_FROM),
        ("COPY --from=python:3.13-slim /etc/os-release /tmp/x\n", checker.RULE_COPY_FROM),
        ("COPY --from=later /x /x\nFROM scratch AS later\n", checker.RULE_COPY_FROM),
        ("COPY --from=next /x /x\n", checker.RULE_COPY_FROM),  # the open stage's own name is not an earlier stage
        ("COPY --from=0 /x /x\n", checker.RULE_COPY_FROM),  # an index is not a form the two files use
        ("COPY --from=${TOOLS} /x /x\n", checker.RULE_IMAGE_ARG),
        ("ADD --chown=1:1 --from=alpine:3 /etc/os-release /x\n", form),
        ("ONBUILD COPY --from=alpine:3 /x /x\n", form),
        ("RUN --mount=type=bind,from=alpine:3,target=/x true\n", form),
        ("RUN --mount=type=cache,target=/c --mount=from=alpine,target=/x true\n", form),
    )
    for number, (line, rule) in enumerate(cases):
        root = _tree(tmp_path / str(number), {"Dockerfile": base + line})
        assert _problems(root, dockerfiles=("Dockerfile",)) == [f"Dockerfile:4: {rule}"], line
    # An earlier stage alias and a pinned image are allowed; the pinned image is a pin for --prove.
    allowed = base + f"COPY --from=build --chown=1:1 /a /a\nCOPY --from=busybox:1.36@{DIGEST_B} /bin/busybox /bin/busybox\n"
    root = _tree(tmp_path / "allowed", {"Dockerfile": allowed})
    assert _problems(root, dockerfiles=("Dockerfile",)) == []
    assert [pin.reference for pin in checker.pins(root, dockerfiles=("Dockerfile",))] == [
        f"python:3.13-slim@{DIGEST}", f"busybox:1.36@{DIGEST_B}"]


def test_a_dockerfile_comment_never_hides_the_next_instruction(tmp_path):
    # A comment ending in a backslash continues nothing, and a comment inside a continued instruction is refused.
    pinned = f"FROM python:3.13-slim@{DIGEST}\n"
    root = _tree(tmp_path / "before", {"Dockerfile": pinned + "# note \\\nFROM alpine:3\n"})
    assert _problems(root, dockerfiles=("Dockerfile",)) == [f"Dockerfile:3: {checker.RULE_FROM}"]
    root = _tree(tmp_path / "inside", {"Dockerfile": pinned + "COPY \\\n# note\n  --from=alpine:3 /a /a\n"})
    assert sorted(_problems(root, dockerfiles=("Dockerfile",))) == [
        f"Dockerfile:2: {checker.RULE_COPY_FROM}", f"Dockerfile:3: {checker.RULE_DOCKERFILE_FORM}"]


@pytest.mark.parametrize("text, line", [
    ("COPY \\\n\n  --from=alpine:3 /a /a\n", 3), ("COPY \\\n  # note\n  ./a ./a\n", 3), ("COPY \\ \n --from=alpine:3 /a /a\n", 2),
    ("COPY --fr\\\nom=alpine:3 /a /a\n", 2), ("RUN echo \\\\\nFROM alpine:3\n", 2), ("ENV A=1 \\\n", 2),
    ("RUN --mount=type=bind,FROM=alpine:3,target=/x true\n", 2), ("RUN --mount=type=bind,From=alpine:3,target=/x true\n", 2),
    ('RUN --mount=type=bind,"from=alpine:3",target=/x true\n', 2), ("RUN --MOUNT=from=alpine:3 true\n", 2),
    ("RUN true --MOUNT=from=alpine:3\n", 2), ("RUN  --network=host true\n", 2), ("RUN --mou\\\nnt=from=alpine:3 true\n", 2), ("RUN <<EOF\nFROM alpine:3\nEOF\n", 2),
    ("COPY --FROM=alpine:3 /a /a\n", 2), ('COPY --from="alpine:3" /a /a\n', 2), ("COPY --link --from=alpine:3 /a /a\n", 2),
    ("copy --from=alpine:3 /a /a\n", 2), ("from alpine:3\n", 2), ("FROM --platform=linux/amd64 alpine:3\n", 2),
    ("FROM  alpine:3\n", 2), ("FROM alpine:3 as x\n", 2), (" FROM alpine:3\n", 2), ("FROM\talpine:3\n", 2), ("FROM\n", 2),
    ("ADD https://example.test/x /x\n", 2), ("RUN true\x85FROM alpine:3\n", 2), ("// syntax=x\n", 2),
])
def test_a_dockerfile_form_the_two_files_do_not_use_is_refused(tmp_path, text, line):
    root = _tree(tmp_path, {"Dockerfile": f"FROM python:3.13-slim@{DIGEST}\n" + text})
    problems = _problems(root, dockerfiles=("Dockerfile",))
    assert any(problem.startswith(f"Dockerfile:{line}: ") for problem in problems), problems
    # Joined as the builder joins it, "--fr\\" + "om=" is a COPY --from= of a floating image.
    rule = checker.RULE_COPY_FROM if "--fr\\" in text else checker.RULE_DOCKERFILE_FORM
    assert f"Dockerfile:{line}: {rule}" in problems


@pytest.mark.parametrize("header", ["# escape=`\n", "#escape = `\n", "# ESCAPE=`\n", "# check=skip=all\n", "#!/usr/bin/env x\n",
                                    "# a comment\n# escape=`\n", "# syntax=a b\n"])
def test_a_dockerfile_directive_other_than_a_pinned_syntax_is_refused(tmp_path, header):
    root = _tree(tmp_path, {"Dockerfile": header + f"FROM python:3.13-slim@{DIGEST}\nCOPY `\n ./a ./a\n"})
    assert f"Dockerfile:{header.count(chr(10))}: {checker.RULE_DOCKERFILE_FORM}" in _problems(root, dockerfiles=("Dockerfile",))


def test_a_dockerfile_syntax_directive_needs_a_digest(tmp_path):
    for number, header in enumerate(("# syntax=docker/dockerfile:1\n", "#syntax = docker/dockerfile:1.7\n", "# SYNTAX=docker/dockerfile\n")):
        root = _tree(tmp_path / str(number), {"Dockerfile": header + f"FROM python:3.13-slim@{DIGEST}\n"})
        assert _problems(root, dockerfiles=("Dockerfile",)) == [f"Dockerfile:1: {checker.RULE_SYNTAX}"], header
    pinned = f"# syntax=docker/dockerfile:1@{DIGEST_B}\n# a comment\nFROM python:3.13-slim@{DIGEST}\n# syntax=not-a-directive-here\n"
    root = _tree(tmp_path / "pinned", {"Dockerfile": pinned})
    assert _problems(root, dockerfiles=("Dockerfile",)) == []
    assert [pin.reference for pin in checker.pins(root, dockerfiles=("Dockerfile",))] == [
        f"docker/dockerfile:1@{DIGEST_B}", f"python:3.13-slim@{DIGEST}"]


def test_a_container_command_in_a_workflow_must_be_a_reviewed_line(tmp_path, monkeypatch):
    pinned = f"postgres:16@{DIGEST}"
    lines = ((".github/workflows/x.yml", "- run: docker build -t a:ci ."),
             (".github/workflows/x.yml", "docker run --rm postgres:16@sha256:<digest> psql --version"))
    monkeypatch.setattr(checker, "CONTAINER_LINES", lines)
    steps = f"      - run: docker build -t a:ci .\n      - run: |\n          echo start\n          docker run --rm {pinned} psql --version\n"
    root = _tree(tmp_path / "ok", {".github/workflows/x.yml": _workflow(steps)})
    assert _problems(root) == []
    assert [str(pin) for pin in checker.pins(root, dockerfiles=())] == [f".github/workflows/x.yml:11: {pinned}"]
    # Another file, another word, a floating, shorter or longer digest, a continued or extended line: each is refused.
    root = _tree(tmp_path / "file", {".github/workflows/y.yml": _workflow(steps)})
    assert _problems(root) == [f".github/workflows/y.yml:{line}: {checker.RULE_CONTAINER}" for line in (8, 11)]
    for number, (old, new) in enumerate((
        (pinned, "postgres:16"), (pinned, pinned[:-1]), (pinned, pinned + "a"), (pinned, f"postgres:17@{DIGEST}"),
        ("psql --version", "psql --version && true"), ("psql --version", "psql --version \\\n            --x"),
        ("echo start", "echo start \\"), ("docker run --rm", "docker run"), ("docker run --rm", "DOCKER run --rm"),
    )):
        root = _tree(tmp_path / str(number), {".github/workflows/x.yml": _workflow(steps.replace(old, new))})
        problems = _problems(root)
        assert len(problems) == 1 and problems[0].endswith(f": {checker.RULE_CONTAINER}"), (old, new, problems)


def test_the_reviewed_container_lines_are_exactly_the_lines_in_use(_reviewed_fixture_lines):
    # No entry outlives its line, and every entry that names an image names it by digest.
    used = set()
    for path in sorted(WORKFLOWS.glob("*.y*ml")) + sorted((REPO_ROOT / "infra" / "cloudbuild").glob("*.yaml")):
        name, text = path.relative_to(REPO_ROOT).as_posix(), path.read_text(encoding="utf-8")
        used |= {(name, re.sub(r"@sha256:[0-9a-f]{64}", "@sha256:<digest>", line))
                 for _number, line, reviewed in checker.container_lines(name, text, set()) if reviewed}
    real = [entry for entry in checker.CONTAINER_LINES if entry not in _reviewed_fixture_lines]
    assert used == set(real) and len(real) == 10
    for _name, line in real:
        assert not re.search(r"docker (?:run|pull|create)", line) or "@sha256:<digest>" in line, line


# Every bypass a review of this checker found, and the forms next to them: workflow steps it must refuse.
BYPASSES = (
    # the first review's list (the client by path, with global options, another client, a nested shell, flow YAML)
    '- {"uses":"actions/checkout@v4"}', '- {name: "a # b", uses: actions/checkout@v4}', '-\n        {uses: actions/checkout@v4}',
    '- &x {"uses":"a/b@v4"}', "- run: docker --context x run postgres:16", "- run: /usr/bin/docker run postgres:16",
    "- run: docker image pull postgres:16", "- run: podman run postgres:16", "- run: sh -c 'docker run postgres:16'",
    "- run: docker --debug pull alpine", "- run: docker run --some-new-flag value postgres:16 true", "- run: docker run --rm",
    '- run: docker run --rm "$IMAGE" true', "- run: docker container create --name x -e A=1 alpine",
    '- run: |\n          echo "a # b"; docker run postgres:16',
    # V1: a second command on the line, whatever joins it, and a command that is not run, create or pull
    f"- run: docker run a@{DIGEST} && docker run postgres:16", f"- run: docker run a@{DIGEST}; docker pull postgres:16",
    f"- run: docker pull a@{DIGEST} | docker load", f"- run: docker run a@{DIGEST} $(docker run postgres:16)",
    f"- run: docker run a@{DIGEST} & podman pull x", "- run: docker compose up", "- run: docker buildx build -t x .",
    "- run: skopeo copy docker://alpine dir:x", "- run: crane pull alpine x.tar", "- run: buildah from alpine",
    # W2: container tools the repository does not use
    "- run: kind create cluster --image x:1", "- run: KIND load x", "- run: kubectl run x --image=postgres:16",
    "- run: trivy image postgres:16", "- run: apptainer pull x", "- run: /opt/kind create cluster", "- run: k''ind create",
    # V2: a value that spans lines
    "- run: echo\n          docker run postgres:16", "- run: 'echo\n          docker run postgres:16'",
    '- run: "echo\n          docker run postgres:16"', "- run:\n          docker run postgres:16", "- run: >\n          docker\n          run postgres:16",
    "- run: >-\n          docker\n          run postgres:16", "- run: |2\n          docker run postgres:16", "- run: |+\n          docker run postgres:16",
    "- run: docker\n          run postgres:16", "- run: echo # x\n          docker run postgres:16", "- name: x\n          docker run postgres:16",
    "- run: |\n          docker \\\n            run postgres:16", "- run: |\n          do\\\n          cker run postgres:16",
    "- run: |\n          docker run postgres:16 \\\n\n", "- run:\n          - docker run postgres:16", '- run: "\\x64ocker run postgres:16"',
    # split, quoted and upper-case names, a variable, eval, an env value, a script comment
    "- run: do''cker run postgres:16", '- run: do""cker run postgres:16', "- run: d\\ocker run postgres:16", "- run: D=docker; $D run postgres:16",
    "- run: eval 'docker run postgres:16'", "- run: DOCKER run postgres:16", "- env:\n          CMD: docker run postgres:16\n        run: $CMD",
    "- run: |\n          # docker run alpine:3", "- name: docker run postgres:16", "- run: x\u2028docker run postgres:16",
    # other YAML the two directories do not use
    "- !!str run: x", "- ? run\n        : docker run x", '- "run": docker run x', "- run : docker run x", "- run: *x", "- <<: *x", "---", "- run:\techo",
    "- [docker run x]", "- run: [docker run x", "- a: b: c", "- run: `x`", "- run: 'it''s'",
)


@pytest.mark.parametrize("step", BYPASSES)
def test_every_known_bypass_is_refused(tmp_path, step):
    root = _tree(tmp_path / "w", {".github/workflows/x.yml": _workflow(f"      {step}\n")})
    problems = _problems(root)
    assert problems and all(problem.endswith((checker.RULE_CONTAINER, checker.RULE_UNPARSED, checker.RULE_USES_TAG))
                            for problem in problems), problems
    # A Cloud Build config is read by the same forms.
    root = _tree(tmp_path / "c", {"infra/cloudbuild/x.yaml": f"steps:\n      {step}\n"})
    assert any(problem.startswith("infra/cloudbuild/x.yaml:") for problem in _problems(root)), step


@pytest.mark.parametrize("step, line", [
    ("- run: echo\n          more", 9), ("- run: 'echo'\n          more", 9), ("- run:\n          echo", 9),
    ("- run: |2\n          echo", 8), ("- run: |+\n          echo", 8), ("- run: >\n          echo", 8),
    ("- run: |\n          echo\x0bmore", 9), ("- run: echo\n          - more", 9), ("- run: echo\n          A: more", 9),
    ("- echo\n          - more", 9),
])
def test_a_yaml_form_the_workflows_do_not_use_is_refused_whatever_it_names(tmp_path, step, line):
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow(f"      {step}\n")})
    assert _problems(root)[:1] == [f".github/workflows/x.yml:{line}: {checker.RULE_UNPARSED}"]


def test_a_reference_line_that_ends_in_a_backslash_hides_no_command(tmp_path):
    steps = f"      - uses: actions/checkout@{SHA} # v7.0.0 \\\n      - run: docker run postgres:16\n"
    root = _tree(tmp_path / "uses", {".github/workflows/x.yml": _workflow(steps)})
    assert _problems(root) == [f".github/workflows/x.yml:9: {checker.RULE_CONTAINER}"]
    # A YAML comment runs nothing: it may name a tool and continues nothing.
    root = _tree(tmp_path / "comment", {".github/workflows/x.yml": _workflow("      # docker run \\\n      - run: echo ok # fine\n")})
    assert _problems(root) == []


@pytest.mark.parametrize("step", [
    '- {"uses":"actions/checkout@v4"}', '- {name: "a # b", uses: actions/checkout@v4}', '- &x {"uses":"a/b@v4"}', "- *x",
    '- [{"uses":"a/b@v4"}]', '- "\\u0075ses": a/b@v4', "- ? uses",
    '- a b: {"uses":"a/b@v4"}',
])
def test_a_reference_hidden_in_yaml_the_reader_cannot_read_fails_closed(tmp_path, step):
    # Compact JSON-style flow, a '#' inside a quoted flow value, an anchor, an alias, a nested flow sequence, an escaped
    # key and an explicit key are refused wherever they stand, in a workflow and in a Cloud Build config.
    root = _tree(tmp_path / "w", {".github/workflows/x.yml": _workflow(f"      {step}\n")})
    assert _problems(root) == [f".github/workflows/x.yml:8: {checker.RULE_UNPARSED}"]
    root = _tree(tmp_path / "c", {"infra/cloudbuild/x.yaml": f"steps:\n  {step}\n"})
    assert _problems(root) == [f"infra/cloudbuild/x.yaml:2: {checker.RULE_UNPARSED}"]


def test_an_image_passed_to_an_action_needs_a_digest(tmp_path):
    # W3: an image named in an action's or a reusable workflow's inputs is in the workflow file, so it is pinned there.
    uses = f"      - uses: a/b@{SHA} # v1.0.0\n        with:\n"
    pinned = f"postgres:16@{DIGEST}"
    floating = ("image: postgres:16", "Image: postgres:16", "base-image: x/y:1", "image-ref: x/y", "images: x/y:1", "images: |\n            x/y",
                "driver-opts: image=moby/buildkit:master", "driver-opts: network=host,image=x/y:1", "args: --image=x/y:1", "args: --image =",
                "opts: |\n            a=b\n            image=x/y:1", f"opts: |\n            image={pinned},image=x", f"image: docker://{pinned}",
                f"image: {pinned},x/y:1", f"image: \"{pinned} x\"")
    for number, line in enumerate(floating):
        root = _tree(tmp_path / f"f{number}", {".github/workflows/x.yml": _workflow(f"{uses}          {line}\n")})
        assert any(problem.endswith(checker.RULE_INPUT_IMAGE) for problem in _problems(root)), line
    for number, line in enumerate((f"image: {pinned}", f"driver-opts: image={pinned}", f"opts: |\n            network=host\n            image={pinned}")):
        root = _tree(tmp_path / f"p{number}", {".github/workflows/x.yml": _workflow(f"{uses}          {line}\n")})
        assert _problems(root) == [], line
        assert [pin.reference for pin in checker.pins(root, dockerfiles=())] == [f"a/b@{SHA}", pinned], line
    # A job's inputs to a reusable workflow are read as well; a text outside `with:` is not an input.
    job = f"  call:\n    uses: a/b/.github/workflows/c.yml@{SHA} # v1.0.0\n    with:\n      image: x/y:1\n"
    root = _tree(tmp_path / "job", {".github/workflows/x.yml": _workflow("      - run: echo image=x\n") + job})
    assert _problems(root) == [f".github/workflows/x.yml:12: {checker.RULE_INPUT_IMAGE}"]


def test_the_ci_wrapper_digest_is_checked_and_proved():
    # CI-3's mutation: dropping the wrapper's digest from ci.yml is a --check failure, and the wrapper's image is one of
    # the pins --prove inspects.
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    service = yaml.safe_load(text)["jobs"]["api-postgres-driver"]["services"]["postgres"]["image"]
    assert [pin.reference for pin in checker.workflow_pins(".github/workflows/ci.yml", text)].count(service) == 2
    floating = checker.check_workflow(".github/workflows/ci.yml", text.replace(f"{service} %s", "postgres:16 %s"))
    assert [violation.rule for violation in floating] == [checker.RULE_CONTAINER]


# --- Review fixes after C13: the tools install and pip itself (SC-11E-46) ---------------------------------------------
# CI-1: the test and audit tools install with the lock's name==version pins as constraints, so a tools requirement that
# would replace a locked package fails the install instead; then a step fails unless every lock pin is still installed.
# CI-5: pip itself is installed at one version, never upgraded to whatever is newest.

LOCK_CONSTRAINTS = "$RUNNER_TEMP/lock-constraints.txt"
CONSTRAINTS_STEP = f"grep -oE '^[A-Za-z0-9._-]+==[^ ]+' {LOCK_FILE} > \"{LOCK_CONSTRAINTS}\""
PIP_PIN = "pip==26.3"  # the pip every CI job had (CI run 46892547227: "Requirement already satisfied: pip ... (26.3)")


def _lock_still_installed_script(run: str) -> str | None:
    match = re.fullmatch(r"python - <<'PY'\n(?P<body>.*)\nPY\n?", run, re.DOTALL)
    return match["body"] if match and LOCK_FILE in match["body"] else None


def _reads_the_lock_only(run: str) -> bool:
    """The constraints step or the lock-still-installed check: each reads the committed lock and installs nothing."""
    return run.strip() == CONSTRAINTS_STEP or _lock_still_installed_script(run) is not None


def _tools_install_problems(jobs: dict[str, dict]) -> list[str]:
    problems = []
    for name, job in jobs.items():
        runs = [str(step.get("run", "")) for step in job.get("steps", [])]
        for index, run in enumerate(runs):
            if not (re.search(r"\bpip\s+install\b", run) and f"-r {DEV_FILE}" in run):
                continue
            if f'-c "{LOCK_CONSTRAINTS}"' not in run:
                problems.append(f"{name}: installs {DEV_FILE} without the lock's constraints")
            if index == 0 or runs[index - 1].strip() != CONSTRAINTS_STEP:
                problems.append(f"{name}: the constraints are not written from {LOCK_FILE} just before the tools install")
            later = [_lock_still_installed_script(after) for after in runs[index + 1:]]
            if not any(later):
                problems.append(f"{name}: no step after the tools install checks that every lock pin is still installed")
    return problems


def test_every_tools_install_is_constrained_by_the_lock_and_checked(tmp_path):
    jobs = _ci_jobs()
    assert _tools_install_problems(jobs) == []
    assert {name for name, job in jobs.items() if any(f"-r {DEV_FILE}" in str(step.get("run", "")) for step in job["steps"])} == {
        "api-and-evaluation", "api-postgres-driver", "release-artifacts"}
    # The grep of the constraints step keeps exactly the lock's name==version pins.
    lock = (REPO_ROOT / LOCK_FILE).read_text(encoding="utf-8")
    pins = re.findall(r"(?m)^[A-Za-z0-9._-]+==[^ \n]+", lock)
    assert len(pins) == lock.count("--hash=sha256:") == len(_lock_entries(lock)[1]) and all("\\" not in pin for pin in pins)
    # The check runs: a lock whose pins are installed passes, one naming another version fails and names it.
    script = next(found for step in jobs["api-and-evaluation"]["steps"] if (found := _lock_still_installed_script(str(step.get("run", "")))))
    version = __import__("importlib.metadata").metadata.version("PyYAML")
    for number, (text, code) in enumerate(((f"PyYAML=={version} \\\n    --hash=sha256:{'0' * 64}\n", 0),
                                           (f"pyyaml==0.0.1 \\\n    --hash=sha256:{'0' * 64}\n", 1))):
        work = tmp_path / str(number)
        (work / "apps" / "api").mkdir(parents=True)
        (work / LOCK_FILE).write_text(text, encoding="utf-8")
        completed = subprocess.run([sys.executable, "-c", script], cwd=work, capture_output=True, text=True, timeout=120)
        assert completed.returncode == code, completed.stdout + completed.stderr
        assert ("pyyaml==0.0.1" in completed.stdout) == (code == 1)
    # Controls: an unconstrained install, a missing constraints step and a missing check are each found.
    planted = {"x": {"steps": [{"run": LOCK_INSTALL}, {"run": f"python -m pip install -r {DEV_FILE}"}, {"run": PIP_CHECK}]}}
    assert _tools_install_problems(planted) == [
        f"x: installs {DEV_FILE} without the lock's constraints",
        f"x: the constraints are not written from {LOCK_FILE} just before the tools install",
        "x: no step after the tools install checks that every lock pin is still installed"]


def test_every_workflow_installs_one_pinned_pip():
    found = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            for step in job.get("steps", []):
                run = str(step.get("run", ""))
                for command in re.findall(r"\bpip\s+install\b[^\n;&|]*", run):
                    targets = command.split()[2:]
                    if "--upgrade" in targets or "-U" in targets or any(word == "pip" or word.startswith("pip=") for word in targets):
                        found.append((path.name, name, command.strip()))
    assert found, "no job installs pip"
    assert {command for _path, _name, command in found} == {f"pip install {PIP_PIN}"}, found
    jobs = {name for path, name, _command in found if path == "ci.yml"}
    assert jobs == {"api-and-evaluation", "api-image-boundary-scan", "api-postgres-driver", "frontend-browser", "requirements-lock",
                    "release-artifacts"}
