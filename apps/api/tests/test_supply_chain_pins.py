"""The supply-chain pin checker (Phase 11 design E17a, E17h; AC-11-6, plan task 5): scripts/check_supply_chain_pins.py.

Planted fixture trees under tmp_path prove each rule fails (a tag pin, a SHA pin without its version comment, a floating
FROM, service image or Cloud Build step image, a docker:// reference without a digest, a :latest image reference under
infra/) and that what the rules allow passes (a local action, a stage alias and scratch, Cloud Build `images:` outputs,
Markdown, comments, secret version aliases, the quarantined infra/k8s/). The checker never opens an environment or secret
file. The real tree passes with exactly the pinned exemption list, CI runs the check in a required job, every tracked
Dockerfile is checked, and every workflow's `docker run` runs its job's service image. Engineering default (not E17a
coverage): no workflow, not only ci.yml, names a path outside the checkout or a narrative phrase.
"""

import importlib.util
import os
from pathlib import Path
import re
import sys

import pytest
import yaml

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
PINNED_BY_11E = "slice 11-E pin rewrite (values from CI)"
# Every reference floating at slice 11-E's base (pre-build checks P-3 and P-4): 16 `uses:` lines, the postgres service
# image, four FROM lines and four Cloud Build step images.
EXPECTED_EXEMPTIONS = (
    (".github/workflows/ci.yml", "api-and-evaluation", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-and-evaluation", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-image-boundary-scan", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-image-boundary-scan", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-postgres-driver", "image: postgres:16", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-postgres-driver", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-postgres-driver", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "frontend", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "frontend", "- uses: actions/setup-node@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "release-artifacts", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "release-artifacts", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/domain-monitor.yml", "check", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/domain-monitor.yml", "check", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/domain-monitor.yml", "check", "uses: actions/upload-artifact@v7", 1, PINNED_BY_11E),
    (".github/workflows/synthetic-probe.yml", "probe", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/synthetic-probe.yml", "probe", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/synthetic-probe.yml", "probe", "uses: actions/upload-artifact@v7", 1, PINNED_BY_11E),
    ("apps/api/Dockerfile", "stage 1", "FROM python:3.13-slim", 1, PINNED_BY_11E),
    ("apps/frontend/Dockerfile", "deps", "FROM node:24-alpine AS deps", 1, PINNED_BY_11E),
    ("apps/frontend/Dockerfile", "builder", "FROM node:24-alpine AS builder", 1, PINNED_BY_11E),
    ("apps/frontend/Dockerfile", "runner", "FROM node:24-alpine AS runner", 1, PINNED_BY_11E),
    ("infra/cloudbuild/api-image.yaml", "steps", "name: bash", 1, PINNED_BY_11E),
    ("infra/cloudbuild/api-image.yaml", "steps", "name: gcr.io/cloud-builders/docker", 1, PINNED_BY_11E),
    ("infra/cloudbuild/frontend-image.yaml", "steps", "name: bash", 1, PINNED_BY_11E),
    ("infra/cloudbuild/frontend-image.yaml", "steps", "name: gcr.io/cloud-builders/docker", 1, PINNED_BY_11E),
)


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


def _cloud_build(step_name: str, images: str = "") -> str:
    return (f"# a comment\nsteps:\n  - id: build\n    name: {step_name}\n    args:\n      - build\n      - .\n{images}"
            "options:\n  substitutionOption: MUST_MATCH\n")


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


def test_checker_allows_a_local_action(tmp_path):
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow("      - uses: ./.github/actions/setup\n")})
    assert _problems(root) == []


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
             "          EOF\n      - run: >-\n          uses: docker://alpine:3.20\n      - run: echo done\n")
    root = _tree(tmp_path, {".github/workflows/x.yml": _workflow(steps, "    services:\n      db:\n        image: postgres:16@" + DIGEST + "\n")})
    assert _problems(root) == []


# --- Dockerfiles -----------------------------------------------------------------------------------------------------


def test_checker_fails_on_a_floating_from(tmp_path):
    root = _tree(tmp_path, {"Dockerfile": "FROM python:3.13-slim\nRUN true\n", "pinned/Dockerfile": f"FROM python:3.13-slim@{DIGEST}\n"})
    assert _problems(root, dockerfiles=("Dockerfile", "pinned/Dockerfile")) == [f"Dockerfile:1: {checker.RULE_FROM}"]


def test_checker_allows_stage_alias_and_scratch_from(tmp_path):
    text = (f"FROM node:24-alpine@{DIGEST} AS deps\nRUN true\nFROM --platform=linux/amd64 deps AS builder\n"
            "FROM Builder\nFROM scratch\n")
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


# --- Cloud Build -----------------------------------------------------------------------------------------------------


def test_checker_fails_on_a_tagless_cloud_build_step(tmp_path):
    for name, expected in (("bash", [checker.RULE_STEP_IMAGE]), ("bash:5.2", [checker.RULE_STEP_IMAGE]),
                           ("gcr.io/cloud-builders/docker", [checker.RULE_STEP_IMAGE]), (f"bash@{DIGEST}", [])):
        root = _tree(tmp_path / str(abs(hash(name))), {"infra/cloudbuild/x.yaml": _cloud_build(name)})
        assert _problems(root) == [f"infra/cloudbuild/x.yaml:4: {rule}" for rule in expected], name


def test_checker_ignores_cloud_build_images_outputs(tmp_path):
    images = "images:\n  - us-central1-docker.pkg.dev/$PROJECT_ID/repo/app:${_GIT_SHA}\n"
    root = _tree(tmp_path, {"infra/cloudbuild/x.yaml": _cloud_build(f"gcr.io/cloud-builders/docker@{DIGEST}", images)})
    assert _problems(root) == []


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
    assert _problems(root, dockerfiles=("apps/api/.env",)) == []
    assert sorted(set(opened)) == [".github/workflows/x.yml", "infra/k8s/README.md"]
    for name in planted:
        assert checker.never_opened(Path(name).name), name
    for name in ("ci.yml", "api-image.yaml", "Dockerfile", "README.md", "environment.yaml"):
        assert not checker.never_opened(name), name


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
    steps = (f"      - uses: actions/checkout@{SHA} # v7.0.0\n      - uses: ./.github/actions/local\n"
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


def test_the_exemption_list_is_exactly_the_pinned_list():
    assert checker.EXEMPTIONS == EXPECTED_EXEMPTIONS
    assert checker.PINNED_BY_11E == PINNED_BY_11E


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
    assert "postgres:16 %s" in ci
    assert _docker_run_problems(yaml.safe_load(ci.replace("postgres:16 %s", "postgres:17 %s")), "ci.yml")
    assert _docker_run_problems(yaml.safe_load(ci.replace("postgres:16 %s", "%s")), "ci.yml")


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
