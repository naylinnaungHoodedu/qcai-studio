"""Commit stamp, digest-pinned deploys and the deployment record (plan task 1.9, AC-1-7). Offline."""

import ast
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tokenize

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.core.config import Settings
from app.main import app

REPO_ROOT = Path(__file__).resolve().parents[3]
COMMIT = "95336ed886c620d9a639ef0250daa99c1fcf1549"
OTHER_COMMIT = "27ff1da105ed3d6fa7836b5994e23c4fe3338cbf"
DIGEST = "sha256:e94cadd00b9d7c86f7852f71651422860631101c43b599d24bcd2e279b4775a5"
IMAGE = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo/qcai-api"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


record = _load("deployment_record")
deploy = _load("deploy_by_digest")


# --- The commit stamp ---


def test_health_and_ready_report_the_build_commit(monkeypatch):
    monkeypatch.setattr(main_module.settings, "git_sha", COMMIT)
    client = TestClient(app)

    health = client.get("/health").json()
    ready = client.get("/ready").json()

    assert health["commit"] == COMMIT
    assert ready["commit"] == COMMIT
    assert ready["governance_enforced"] is bool(main_module.settings.enforce_corpus_governance)
    assert ready["corpus_version"] == main_module.get_corpus_registry(main_module.settings).corpus_version


def test_the_commit_comes_from_the_image_environment(monkeypatch):
    monkeypatch.setenv("GIT_SHA", COMMIT)
    assert Settings(environment="development").git_sha == COMMIT
    monkeypatch.delenv("GIT_SHA")
    assert Settings(environment="development").git_sha == "unknown"


@pytest.mark.parametrize("dockerfile", ["apps/api/Dockerfile", "apps/frontend/Dockerfile"])
def test_each_image_is_stamped_with_its_commit(dockerfile):
    text = (REPO_ROOT / dockerfile).read_text(encoding="utf-8")

    assert "ARG GIT_SHA=unknown" in text and "ENV GIT_SHA=$GIT_SHA" in text
    if dockerfile == "apps/api/Dockerfile":
        # Last, so a new commit rebuilds only that layer, not the dependency install.
        assert text.index("ARG GIT_SHA") > text.index("RUN pip install")


@pytest.mark.parametrize("config", ["infra/cloudbuild/api-image.yaml", "infra/cloudbuild/frontend-image.yaml"])
def test_cloud_build_tags_and_stamps_the_commit_and_never_latest(config):
    lines = [line for line in (REPO_ROOT / config).read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(lines)

    assert ":latest" not in text and "_IMAGE_TAG" not in text
    assert ":${_GIT_SHA}" in text and "GIT_SHA=${_GIT_SHA}" in text
    assert "substitutionOption: MUST_MATCH" in text
    assert "^[0-9a-f]{40}$" in text, "the build must refuse a missing or short commit"
    assert not any(line.strip().startswith("_GIT_SHA:") for line in lines), "_GIT_SHA must have no default"


def _top_level_block(lines: list[str], key: str) -> list[str]:
    # The indented lines under one top-level YAML key, up to the next top-level line.
    start = lines.index(f"{key}:") + 1
    block = []
    for line in lines[start:]:
        if line and not line[0].isspace():
            break
        block.append(line)
    return block


@pytest.mark.parametrize("config", ["infra/cloudbuild/api-image.yaml", "infra/cloudbuild/frontend-image.yaml"])
def test_cloud_build_requests_verified_provenance_and_pins_step_images(config):
    # Phase 11 (design E17e): each build requests verified provenance beside MUST_MATCH, and every step image is pinned
    # by digest. Comment lines are dropped first, so a commented-out option does not count.
    lines = [line for line in (REPO_ROOT / config).read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]

    options = [line.strip() for line in _top_level_block(lines, "options")]
    assert "requestedVerifyOption: VERIFIED" in options
    assert "substitutionOption: MUST_MATCH" in options

    names = [match.group(1) for line in _top_level_block(lines, "steps") if (match := re.fullmatch(r"\s*(?:- )?name: (\S+)", line))]
    assert len(names) == 2
    assert all(re.search(r"@sha256:[0-9a-f]{64}$", name) for name in names), names


# --- The deployment record (fixtures shaped like real `gcloud --format=json` output) ---


def _service(latest: bool, routes=None) -> dict:
    return {
        "metadata": {"name": "qcai-api"},
        "status": {
            "url": "https://qcai-api-55f6mkphiq-uc.a.run.app",
            "traffic": routes or [{"latestRevision": latest, "percent": 100, "revisionName": "qcai-api-00037-abc"}],
        },
    }


def _revision(digest: str | None = f"{IMAGE}@{DIGEST}") -> dict:
    status = {"imageDigest": digest} if digest else {}
    return {"metadata": {"name": "qcai-api-00037-abc", "creationTimestamp": "2026-11-02T10:00:00Z"}, "status": status}


READY = {"status": "ready", "commit": COMMIT, "revision": "qcai-api-00037-abc", "corpus_version": "sha256:" + "c" * 64,
         "config_package_version": "9.0.0", "config_package_sha256": "d" * 64, "governance_enforced": True, "source_assets": 0,
         "source_assets_approved": 0, "lessons": 65, "ledger": {"head": "e" * 64}}


def _entry(service, revision, health, ready=READY):
    # Phase 11 (design E17f): every entry now also reads /ready, so the checks of /health and traffic run beside a /ready
    # that passes.
    return record.service_entry("qcai-api", "https://api.qantumlearn.academy", service, {"qcai-api-00037-abc": revision}, health, COMMIT, ready)


def test_a_pinned_digest_with_the_matching_commit_passes():
    entry = _entry(_service(latest=False), _revision(), {"status": "ok", "commit": COMMIT})

    assert entry["problems"] == []
    assert entry["traffic"] == [
        {"revision": "qcai-api-00037-abc", "percent": 100, "latest_revision": False, "tag": None, "image_digest": f"{IMAGE}@{DIGEST}", "created_utc": "2026-11-02T10:00:00Z"}
    ]


def test_todays_production_shape_fails_on_latest_routing_and_a_missing_commit():
    # As read on 2026-10-30: 100% on the latest revision, and /health without a commit.
    entry = _entry(_service(latest=True), _revision(), {"status": "ok", "app": "QC+AI Learning API", "environment": "production"})

    assert entry["problems"] == [
        "traffic follows the latest revision instead of a named one",
        f"/health reports commit None, expected {COMMIT}",
    ]


@pytest.mark.parametrize(
    ("revision", "health", "problem"),
    [
        (_revision(None), {"commit": COMMIT}, "no image digest recorded for qcai-api-00037-abc"),
        (_revision(f"{IMAGE}:latest"), {"commit": COMMIT}, "no image digest recorded for qcai-api-00037-abc"),
        (_revision(), {"commit": OTHER_COMMIT}, f"/health reports commit '{OTHER_COMMIT}', expected {COMMIT}"),
        (_revision(), {"error": "URLError: timed out"}, "/health could not be read (URLError: timed out)"),
    ],
    ids=["no-digest", "tag-not-digest", "other-commit", "health-unreachable"],
)
def test_each_failed_check_is_named(revision, health, problem):
    assert _entry(_service(latest=False), revision, health)["problems"] == [problem]


def test_a_tagged_revision_without_traffic_does_not_count_as_serving():
    routes = [
        {"latestRevision": False, "percent": 100, "revisionName": "qcai-api-00037-abc"},
        {"latestRevision": False, "percent": 0, "revisionName": "qcai-api-00038-def", "tag": "c-27ff1da105ed"},
    ]

    assert _entry(_service(latest=False, routes=routes), _revision(), {"commit": COMMIT})["problems"] == []


def test_the_record_is_written_and_the_exit_code_follows_the_checks(monkeypatch, tmp_path):
    # Phase 11: fetch_ready is replaced beside fetch_health (the network guard would refuse it), and the run names the
    # backup id the record now requires; the record's checks and exit code are otherwise as before.
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)

    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                        "--write", str(tmp_path)]) == 0
    (written,) = tmp_path.glob("*.json")
    saved = json.loads(written.read_text(encoding="utf-8"))
    assert saved["ok"] is True and saved["commit"] == COMMIT
    assert saved["services"][0]["traffic"][0]["image_digest"] == f"{IMAGE}@{DIGEST}"
    # Record version 2 (design C3): the /ready versions, without what a record does not keep, and the backup id.
    assert (saved["record_version"], saved["backup_id"], saved["problems"]) == (2, "1764000000000", [])
    assert saved["services"][0]["ready"] == {key: value for key, value in READY.items() if key not in ("lessons", "ledger")}

    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok"})
    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000"]) == 1


def test_record_flags_missing_backup_id(monkeypatch, tmp_path, capsys):
    # FREEZE.md: a release carries "A backup id taken immediately before". The id is the operator's (no new gcloud read).
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)

    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--write", str(tmp_path)]) == 1
    (written,) = tmp_path.glob("*.json")
    saved = json.loads(written.read_text(encoding="utf-8"))
    assert saved["ok"] is False and saved["backup_id"] is None and saved["services"][0]["problems"] == []
    assert saved["problems"] == ["no backup id recorded (--backup-id: the backup taken immediately before, FREEZE.md)"]
    assert "record: no backup id recorded" in capsys.readouterr().err
    # Only an id: a URL or anything with a separator is refused before any read.
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: pytest.fail("nothing may be read"))
    for bad in ("", "postgresql://postgres:secret@10.0.0.3/qcai", "id with spaces", "../1764"):
        with pytest.raises(SystemExit):
            record.main(["--commit", COMMIT, "--backup-id", bad])


@pytest.mark.parametrize(
    ("ready", "problem"),
    [
        ({"error": "URLError: timed out"}, "/ready could not be read (URLError: timed out)"),
        ({**READY, "status": "degraded"}, "/ready reports status 'degraded', expected 'ready'"),
        ({key: value for key, value in READY.items() if key != "status"}, "/ready reports status None, expected 'ready'"),
        ({**READY, "commit": OTHER_COMMIT}, f"/ready reports commit '{OTHER_COMMIT}', expected {COMMIT}"),
    ],
    ids=["unreadable", "degraded", "no-status", "other-commit"],
)
def test_the_record_reads_ready_and_names_each_failed_check(ready, problem):
    entry = _entry(_service(latest=False), _revision(), {"commit": COMMIT}, ready)

    assert entry["problems"] == [problem]
    # The frontend's /ready has no commit: status alone is checked, and its versions are what it reports.
    frontend = _entry(_service(latest=False), _revision(), {"commit": COMMIT}, {"status": "ready", "api_origin": "https://api.qantumlearn.academy", "api_status": "ready"})
    assert frontend["problems"] == [] and frontend["ready"] == {"status": "ready", "api_status": "ready"}


def test_fetch_ready_keeps_a_503_body(monkeypatch):
    import io
    import urllib.error

    def unavailable(request, timeout=None):
        assert request.get_method() == "GET" and request.full_url == "https://api.qantumlearn.academy/ready"
        raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", {}, io.BytesIO(b'{"status": "building", "commit": "x"}'))

    monkeypatch.setattr(record.urllib.request, "urlopen", unavailable)
    assert record.fetch_ready("https://api.qantumlearn.academy") == {"status": "building", "commit": "x"}


def test_the_record_needs_a_full_commit():
    with pytest.raises(SystemExit):
        record.main(["--commit", COMMIT[:12]])


# --- Deploying by digest ---

# Provenance fixtures (design E17f; build plan C9): Google's documented `--show-provenance` JSON for an image Cloud Build
# pushed, an in-toto statement with a SLSA v0.1 predicate. The shape and the builder id are INFERRED (SC-11E-21).
REPOSITORY = deploy.source_repository()
ARCHIVE_URI = "gs://build-uploads/source/1764000000.123-abc.tgz#1764000000123456"


def _provenance(*, builder: str = deploy.CLOUD_BUILD_BUILDER_ID, uri: str | None = None, branch: str = "main", commit: str = COMMIT) -> dict:
    uri = f"git+{REPOSITORY}" if uri is None else uri
    digest = {"sha1": commit} if uri.startswith("git+") else {"sha256": "1" * 64}
    statement = {
        "_type": "https://in-toto.io/Statement/v0.1",
        "predicateType": "https://slsa.dev/provenance/v0.1",
        "slsaProvenance": {
            "builder": {"id": builder},
            "recipe": {"type": "https://cloudbuild.googleapis.com/CloudBuildYaml@v0.1",
                       "arguments": {"substitutions": {"BRANCH_NAME": branch, "COMMIT_SHA": commit}}},
            "materials": [{"uri": uri, "digest": digest}],
        },
    }
    return {"image_summary": {"digest": DIGEST}, "provenance_summary": {"provenance": [{"kind": "BUILD", "build": {"intotoStatement": statement}}]}}


def _provenance_seam(monkeypatch, document: dict | None | str = "bound", reads: list | None = None) -> None:
    """Replace the one provenance read (never _gcloud): a bound document unless another is given (None: no provenance)."""
    chosen = _provenance() if document == "bound" else document

    def fake_read(image, digest, project):
        if reads is not None:
            reads.append((image, digest, project))
        return chosen

    monkeypatch.setattr(deploy, "read_provenance", fake_read)


def test_the_deploy_uses_the_digest_without_traffic_and_pins_a_named_revision():
    command = deploy.deploy_command("qcai-api", IMAGE, DIGEST, COMMIT, "naylinnaung", "us-central1")
    pin = deploy.pin_command("qcai-api", "qcai-api-00037-abc", "naylinnaung", "us-central1")

    assert command[:3] == ["run", "deploy", "qcai-api"]
    assert f"{IMAGE}@{DIGEST}" in command and "--no-traffic" in command
    assert command[command.index("--tag") + 1] == "c-95336ed886c6"
    assert pin[pin.index("--to-revisions") + 1] == "qcai-api-00037-abc=100"
    assert "LATEST" not in " ".join(pin)


def test_without_execute_nothing_is_changed(monkeypatch, capsys):
    def no_cloud(arguments):
        raise AssertionError(f"gcloud must not run: {arguments}")

    monkeypatch.setattr(deploy, "_gcloud", no_cloud)
    _provenance_seam(monkeypatch)

    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST]) == 0
    assert "Plan only. Nothing was changed" in capsys.readouterr().out


def test_the_deploy_plan_names_the_record_step_with_a_backup_id(monkeypatch, capsys):
    # A record without --backup-id fails (test_record_flags_missing_backup_id), so the deploy's own step 5, printed and in
    # its docstring, passes one; filled in, the printed command is one the record accepts.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch)
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST]) == 0
    step = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("5. record: "))
    assert step == f"5. record: python scripts/deployment_record.py --commit {COMMIT} --backup-id <backup id> --write deploy/records"
    assert "deployment_record.py --commit <commit> --backup-id <backup id> --write deploy/records" in deploy.__doc__
    arguments = step.removeprefix("5. record: python scripts/deployment_record.py ").replace("<backup id>", "1764000000000").split()
    called = {}

    class Stop(Exception):
        pass

    def stop_before_any_read(commit, project, region, services, now, backup_id=None):
        called.update(commit=commit, backup_id=backup_id)
        raise Stop

    monkeypatch.setattr(record, "build_record", stop_before_any_read)
    with pytest.raises(Stop):
        record.main(arguments)
    assert called == {"commit": COMMIT, "backup_id": "1764000000000"}


@pytest.mark.parametrize(
    "arguments",
    [
        ["--service", "qcai-api", "--commit", COMMIT, "--digest", "latest"],
        ["--service", "qcai-api", "--commit", COMMIT, "--digest", "sha256:short"],
        ["--service", "qcai-api", "--commit", COMMIT[:12], "--digest", DIGEST],
        ["--service", "other-service", "--commit", COMMIT, "--digest", DIGEST],
    ],
    ids=["tag", "short-digest", "short-commit", "unknown-service"],
)
def test_a_tag_short_value_or_unknown_service_is_refused(arguments):
    with pytest.raises(SystemExit):
        deploy.main(arguments)


def _execute(monkeypatch, reported_commit: str, *extra: str) -> tuple[int, list[list[str]]]:
    calls: list[list[str]] = []

    def fake_gcloud(arguments):
        calls.append(arguments)
        if arguments[:3] == ["run", "services", "describe"]:
            return json.dumps(
                {"status": {"traffic": [
                    {"revisionName": "qcai-api-00036-lzg", "percent": 100, "latestRevision": True},
                    {"revisionName": "qcai-api-00037-abc", "percent": 0, "tag": "c-95336ed886c6", "url": "https://c-95336ed886c6---qcai-api-55f6mkphiq-uc.a.run.app"},
                ]}}
            )
        return ""

    monkeypatch.setattr(deploy, "_gcloud", fake_gcloud)
    monkeypatch.setattr(deploy, "fetch_health", lambda url: {"status": "ok", "commit": reported_commit})
    _provenance_seam(monkeypatch)
    code = deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--execute", *extra])
    return code, calls


def test_execute_moves_traffic_only_after_the_new_revision_reports_the_commit(monkeypatch):
    code, calls = _execute(monkeypatch, COMMIT)

    assert code == 0
    assert [call[:3] for call in calls] == [["run", "deploy", "qcai-api"], ["run", "services", "describe"], ["run", "services", "update-traffic"]]
    assert "qcai-api-00037-abc=100" in calls[-1]


def test_no_pin_stops_after_the_health_check_with_no_traffic_moved(monkeypatch, capsys):
    code, calls = _execute(monkeypatch, COMMIT, "--no-pin")

    assert code == 0
    assert [call[:3] for call in calls] == [["run", "deploy", "qcai-api"], ["run", "services", "describe"]]
    assert "no traffic" in capsys.readouterr().out


def test_secret_bindings_go_on_the_new_revision_by_name_and_version(monkeypatch):
    _, calls = _execute(monkeypatch, COMMIT, "--no-pin", "--update-secret", "GUEST_TOKEN_SECRET=qcai-guest-token-secret:1")

    assert calls[0][calls[0].index("--update-secrets") + 1] == "GUEST_TOKEN_SECRET=qcai-guest-token-secret:1"


@pytest.mark.parametrize("binding", ["GUEST_TOKEN_SECRET=plain-value", "GUEST_TOKEN_SECRET", "lower=qcai-guest-token-secret:1"])
def test_anything_but_a_secret_name_and_version_is_refused(binding):
    with pytest.raises(SystemExit):
        deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--update-secret", binding])


def test_execute_stops_with_no_traffic_moved_when_the_commit_differs(monkeypatch, capsys):
    code, calls = _execute(monkeypatch, OTHER_COMMIT)

    assert code == 1
    assert all(call[:3] != ["run", "services", "update-traffic"] for call in calls)
    assert "Stopped before any traffic moved" in capsys.readouterr().err


# --- The disaster-recovery repoint (Phase 11 design E21; infra/cloudrun/disaster-recovery.md) ---

CONNECTION = "naylinnaung:us-central1:qcai-db-restored"


@pytest.mark.parametrize(
    "value",
    [
        f"DATABASE_URL={CONNECTION}",
        f"ENVIRONMENT={CONNECTION}",
        f"GUEST_TOKEN_SECRET={CONNECTION}",
        f"cloud_sql_connection_name={CONNECTION}",
        "CLOUD_SQL_CONNECTION_NAME",
        "CLOUD_SQL_CONNECTION_NAME=",
        "CLOUD_SQL_CONNECTION_NAME=postgresql://postgres:secret@10.0.0.3/qcai",
        "CLOUD_SQL_CONNECTION_NAME=qcai-db",
    ],
    ids=["database-url", "environment", "secret-name", "lower-case", "no-value", "empty", "a-url", "no-project"],
)
def test_update_env_refuses_any_key_but_cloud_sql_connection_name(value, monkeypatch):
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    with pytest.raises(SystemExit):
        deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--update-env", value])
    # The key once only: a second --update-env, even of the same key, is refused.
    with pytest.raises(SystemExit):
        deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST,
                     "--update-env", f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}", "--update-env", f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}2"])
    assert deploy.UPDATE_ENV_KEYS == ("CLOUD_SQL_CONNECTION_NAME",)
    assert deploy.parse_update_env([f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}"]) == (("CLOUD_SQL_CONNECTION_NAME", CONNECTION),)


def test_update_env_is_plan_only_without_execute(monkeypatch, capsys):
    def no_cloud(arguments):
        raise AssertionError(f"gcloud must not run: {arguments}")

    monkeypatch.setattr(deploy, "_gcloud", no_cloud)
    _provenance_seam(monkeypatch)

    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--update-env", f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}"]) == 0
    out = capsys.readouterr().out
    assert "Plan only. Nothing was changed" in out
    tag = deploy.repoint_tag(COMMIT, CONNECTION)
    deploy_line = next(line for line in out.splitlines() if line.startswith("2. deploy without traffic: gcloud run deploy"))
    assert f"--update-env-vars CLOUD_SQL_CONNECTION_NAME={CONNECTION}" in deploy_line and f"--tag {tag}" in deploy_line
    assert f"{IMAGE}@{DIGEST}" in deploy_line and "--no-traffic" in deploy_line


def test_a_repoint_runs_under_its_own_tag_and_changes_only_the_connection(monkeypatch):
    tag = deploy.repoint_tag(COMMIT, CONNECTION)
    assert tag != deploy.revision_tag(COMMIT) and tag.startswith(deploy.revision_tag(COMMIT) + "-r") and len(tag) == 22
    calls: list[list[str]] = []

    def fake_gcloud(arguments):
        calls.append(arguments)
        if arguments[:3] == ["run", "services", "describe"]:
            return json.dumps({"status": {"traffic": [
                {"revisionName": "qcai-api-00037-abc", "percent": 100, "tag": "c-95336ed886c6", "url": "https://c-95336ed886c6---qcai-api-55f6mkphiq-uc.a.run.app"},
                {"revisionName": "qcai-api-00038-def", "percent": 0, "tag": tag, "url": f"https://{tag}---qcai-api-55f6mkphiq-uc.a.run.app"},
            ]}})
        return ""

    monkeypatch.setattr(deploy, "_gcloud", fake_gcloud)
    monkeypatch.setattr(deploy, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    _provenance_seam(monkeypatch)
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--execute",
                        "--update-env", f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}"]) == 0
    command = calls[0]
    assert command[command.index("--tag") + 1] == tag
    assert command[command.index("--update-env-vars") + 1] == f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}"
    assert command.count("--update-env-vars") == 1 and "--set-env-vars" not in command and f"{IMAGE}@{DIGEST}" in command
    # Traffic moves to the repointed revision found by its own tag, never the serving revision's.
    assert "qcai-api-00038-def=100" in calls[-1]


# --- Provenance before any deploy command (Phase 11 design E17f, E25; build plan C9) ---


def _run_refused(monkeypatch, tmp_path: Path, capsys, document: dict | None, *extra: str) -> list[tuple[str, int, str, str, dict]]:
    """Run the gate on `document`, on the plan path and with --execute: (mode, exit code, stdout, stderr, result) for
    each. deploy_command and pin_command raise when called, so a command built before the verification fails the test,
    and every gcloud call fails too (the read is the replaced seam; --digest needs no resolve)."""
    built: list[str] = []

    def never(name):
        def recorder(*args, **kwargs):
            built.append(name)
            raise AssertionError(f"{name} was built before the provenance verification")
        return recorder

    monkeypatch.setattr(deploy, "deploy_command", never("deploy_command"))
    monkeypatch.setattr(deploy, "pin_command", never("pin_command"))
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch, document)
    runs = []
    for mode in ("plan", "execute"):
        out_file = tmp_path / f"provenance-{mode}.json"
        arguments = ["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--provenance-out", str(out_file), *extra]
        code = deploy.main(arguments + (["--execute"] if mode == "execute" else []))
        captured = capsys.readouterr()
        result = json.loads(out_file.read_text(encoding="utf-8"))
        printed = next(line for line in captured.out.splitlines() if line.startswith("provenance result: "))
        assert json.loads(printed.removeprefix("provenance result: ")) == result
        # Nothing deploys: no command was built, none printed, and the record instruction is named.
        assert built == [], built
        assert "gcloud run deploy" not in captured.out + captured.err and "2. deploy without traffic" not in captured.out
        assert "update-traffic" not in captured.out + captured.err
        record_step = ("Record the refusal before any retry: python scripts/deployment_record.py --commit <serving commit> "
                       f"--provenance-result {out_file.as_posix()} --write deploy/records")
        assert record_step in captured.err.splitlines(), captured.err
        runs.append((mode, code, captured.out, captured.err, result))
    return runs


def _assert_refused(runs, reason: str) -> None:
    assert reason in deploy.REFUSAL_REASONS
    for mode, code, _, err, result in runs:
        assert code == deploy.PROVENANCE_REFUSED == 3, mode
        assert f"refused: provenance ({reason})" in err, (mode, err)
        assert result["verification"] == "refused" and result["refusal_reason"] == reason, (mode, result)
        assert result["binding"] is None and result["owner_exception"] is None
        assert result["signature"] == "not_verified_od3" and (result["digest"], result["commit"]) == (DIGEST, COMMIT)


def test_refuses_a_wrong_builder_before_any_deploy_command(monkeypatch, tmp_path, capsys):
    # The builder id is test-pinned (INFERRED until an owner-run read, SC-11E-21).
    assert deploy.CLOUD_BUILD_BUILDER_ID == "https://cloudbuild.googleapis.com/GoogleHostedWorker@v0.3"
    runs = _run_refused(monkeypatch, tmp_path, capsys, _provenance(builder="https://github.com/actions/runner"))
    _assert_refused(runs, "wrong_builder")
    assert runs[0][4]["builder"] == "https://github.com/actions/runner"


def test_refuses_a_wrong_commit_before_any_deploy_command(monkeypatch, tmp_path, capsys):
    runs = _run_refused(monkeypatch, tmp_path, capsys, _provenance(commit=OTHER_COMMIT))
    _assert_refused(runs, "wrong_commit")
    assert runs[0][4]["source"] == {"kind": "git", "uri": f"git+{REPOSITORY}", "branch": "main", "commit": OTHER_COMMIT}


def test_refuses_an_archive_source_before_any_deploy_command(monkeypatch, tmp_path, capsys):
    for number, uri in enumerate((ARCHIVE_URI, "https://storage.googleapis.com/build-uploads/source/1764000000.123-abc.tgz")):
        directory = tmp_path / f"case{number}"
        directory.mkdir()
        runs = _run_refused(monkeypatch, directory, capsys, _provenance(uri=uri))
        _assert_refused(runs, "archive_source")
        assert runs[0][4]["source"] == {"kind": "archive", "uri": uri, "branch": None, "commit": None}


def test_refuses_missing_provenance_before_any_deploy_command(monkeypatch, tmp_path, capsys):
    for number, document in enumerate((None, {}, {"image_summary": {"digest": DIGEST}}, {"provenance_summary": {}},
                                       {"provenance_summary": {"provenance": []}})):
        directory = tmp_path / f"case{number}"
        directory.mkdir()
        _assert_refused(_run_refused(monkeypatch, directory, capsys, document), "missing_provenance")


def test_refuses_a_wrong_repository_or_branch(monkeypatch, tmp_path, capsys):
    # The repository is the one the build runbook clones (deployment.md section 1), read from it, never typed here.
    runbook = (REPO_ROOT / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    assert REPOSITORY.startswith("https://github.com/") and f"git clone {REPOSITORY}.git build-src" in runbook
    for number, (document, reason) in enumerate((
        (_provenance(uri="git+https://github.com/someone-else/qcai-studio"), "wrong_repository"),
        (_provenance(uri=f"git+{REPOSITORY}-fork"), "wrong_repository"),
        (_provenance(uri=f"git+{REPOSITORY}.git", branch="release"), "wrong_branch"),
        (_provenance(branch="refs/heads/main-old"), "wrong_branch"),
    )):
        directory = tmp_path / f"case{number}"
        directory.mkdir()
        _assert_refused(_run_refused(monkeypatch, directory, capsys, document), reason)
    # The runbook must name exactly one repository, or the gate cannot run (fail closed, before any deploy command).
    for number, text in enumerate(("no clone line\n", f"git clone {REPOSITORY}.git build-src\ngit clone https://github.com/a/b.git build-src\n")):
        fake = tmp_path / f"runbook{number}.md"
        fake.write_text(text, encoding="utf-8")
        monkeypatch.setattr(deploy, "BUILD_RUNBOOK", fake)
        with pytest.raises(RuntimeError, match="exactly one source repository"):
            deploy.verify_provenance(_provenance(), COMMIT, allow_unbound=False)


def test_refuses_an_unknown_shape(monkeypatch, tmp_path, capsys):
    bound = _provenance()
    entry = bound["provenance_summary"]["provenance"][0]
    statement = entry["build"]["intotoStatement"]["slsaProvenance"]
    two_entries = {"provenance_summary": {"provenance": [entry, entry]}}
    no_builder = json.loads(json.dumps(bound))
    del no_builder["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]["slsaProvenance"]["builder"]
    two_materials = json.loads(json.dumps(bound))
    two_materials["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]["slsaProvenance"]["materials"] *= 2
    no_branch = json.loads(json.dumps(bound))
    del no_branch["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]["slsaProvenance"]["recipe"]
    no_commit = _provenance()
    no_commit["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]["slsaProvenance"]["materials"][0]["digest"] = {}
    other_kind = _provenance(uri="https://example.org/source.tgz")
    v1_statement = {"provenance_summary": {"provenance": [{"build": {"inTotoSlsaProvenanceV1": statement}}]}}
    for number, document in enumerate((two_entries, no_builder, two_materials, no_branch, no_commit, other_kind, v1_statement,
                                       {"provenance_summary": {"provenance": "yes"}})):
        directory = tmp_path / f"case{number}"
        directory.mkdir()
        _assert_refused(_run_refused(monkeypatch, directory, capsys, document), "unknown_shape")


def test_a_failed_provenance_read_is_a_recorded_refusal(monkeypatch, tmp_path, capsys):
    import subprocess

    built = []
    monkeypatch.setattr(deploy, "deploy_command", lambda *args, **kwargs: built.append("deploy_command"))
    for number, behaviour in enumerate(("fails", "not json", "a list")):
        def fake_gcloud(arguments, behaviour=behaviour):
            assert arguments[:4] == ["artifacts", "docker", "images", "describe"], arguments
            if behaviour == "fails":
                raise subprocess.CalledProcessError(1, ["gcloud", *arguments], stderr="permission denied")
            return "not json" if behaviour == "not json" else "[]"

        monkeypatch.setattr(deploy, "_gcloud", fake_gcloud)
        out_file = tmp_path / f"refused{number}.json"
        code = deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--provenance-out", str(out_file), "--execute"])
        captured = capsys.readouterr()
        assert code == 3 and built == []
        assert json.loads(out_file.read_text(encoding="utf-8"))["refusal_reason"] == "missing_provenance"
        assert "refused: provenance (missing_provenance)" in captured.err and "--provenance-result" in captured.err
    # Without --provenance-out the instruction still names the record step, and the printed result is the file to save.
    code = deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST])
    assert code == 3 and "--provenance-result <the provenance result above, saved to a file> --write deploy/records" in capsys.readouterr().err


def test_unbound_is_recorded_only_with_the_flag_and_an_owner_exception(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch, _provenance(uri=ARCHIVE_URI))
    out_file = tmp_path / "unbound.json"
    arguments = ["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--provenance-out", str(out_file)]
    assert deploy.main(arguments + ["--allow-unbound-provenance", "--owner-exception", "FREEZE-R7"]) == 0
    out = capsys.readouterr().out
    result = json.loads(out_file.read_text(encoding="utf-8"))
    assert set(result) == {"digest", "commit", "verification", "refusal_reason", "binding", "owner_exception", "signature", "builder", "source"}
    assert (result["verification"], result["refusal_reason"], result["binding"], result["owner_exception"]) == (
        "fields_verified", None, "unbound_owner_exception", "FREEZE-R7")
    assert "commit binding unverified" in out and "never a pass" in out and "Plan only. Nothing was changed" in out
    # The flag needs an owner exception, the exception needs the flag, and the exception is a reference, not a path or prose.
    for extra in (["--allow-unbound-provenance"], ["--owner-exception", "FREEZE-R7"],
                  ["--allow-unbound-provenance", "--owner-exception", "../approvals.md"],
                  ["--allow-unbound-provenance", "--owner-exception", "the owner said yes"],
                  ["--allow-unbound-provenance", "--owner-exception", ""]):
        with pytest.raises(SystemExit):
            deploy.main(arguments + extra)
    # A bound image never reads as an exception, even when the flag is given.
    _provenance_seam(monkeypatch, _provenance())
    assert deploy.main(arguments + ["--allow-unbound-provenance", "--owner-exception", "FREEZE-R7"]) == 0
    result = json.loads(out_file.read_text(encoding="utf-8"))
    assert (result["binding"], result["owner_exception"]) == ("bound", None)
    assert "commit binding unverified" not in capsys.readouterr().out


def test_the_flag_never_overrides_a_wrong_commit_builder_or_missing_provenance(monkeypatch, tmp_path, capsys):
    flags = ("--allow-unbound-provenance", "--owner-exception", "INC-2026-12-01")
    for number, (document, reason) in enumerate((
        (_provenance(commit=OTHER_COMMIT), "wrong_commit"),
        (_provenance(builder="https://example.org/builder"), "wrong_builder"),
        (_provenance(uri=ARCHIVE_URI, builder="https://example.org/builder"), "wrong_builder"),
        (None, "missing_provenance"),
        (_provenance(uri="git+https://github.com/someone-else/qcai-studio"), "wrong_repository"),
        (_provenance(branch="release"), "wrong_branch"),
        ({"provenance_summary": {"provenance": [{}]}}, "unknown_shape"),
    )):
        directory = tmp_path / f"case{number}"
        directory.mkdir()
        _assert_refused(_run_refused(monkeypatch, directory, capsys, document, *flags), reason)


def test_provenance_is_read_on_the_digest_path_too(monkeypatch, capsys):
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    reads: list = []
    _provenance_seam(monkeypatch, reads=reads)
    # --digest given: nothing is resolved, and the given digest's provenance is still read.
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST]) == 0
    # No --digest: the digest the commit tag resolves to is the one read.
    monkeypatch.setattr(deploy, "resolve_digest", lambda image, commit, project: DIGEST)
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT]) == 0
    assert reads == [(IMAGE, DIGEST, deploy.DEFAULT_PROJECT)] * 2
    assert capsys.readouterr().out.count('"verification": "fields_verified"') == 2


def test_update_env_repoint_passes_the_provenance_gate(monkeypatch, tmp_path, capsys):
    repoint = ("--update-env", f"CLOUD_SQL_CONNECTION_NAME={CONNECTION}")
    runs = _run_refused(monkeypatch, tmp_path, capsys, _provenance(uri=ARCHIVE_URI), *repoint)
    _assert_refused(runs, "archive_source")
    # With the owner exception the repoint is planned, under its own tag.
    monkeypatch.undo()
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch, _provenance(uri=ARCHIVE_URI))
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, *repoint,
                        "--allow-unbound-provenance", "--owner-exception", "INC-2026-12-01"]) == 0
    out = capsys.readouterr().out
    assert "commit binding unverified" in out and f"--tag {deploy.repoint_tag(COMMIT, CONNECTION)}" in out


def test_read_provenance_uses_a_describe_read_only(monkeypatch):
    calls = []

    def fake_gcloud(arguments):
        calls.append(arguments)
        return json.dumps(_provenance())

    monkeypatch.setattr(deploy, "_gcloud", fake_gcloud)
    assert deploy.read_provenance(IMAGE, DIGEST, "a-project") == _provenance()
    assert calls == [["artifacts", "docker", "images", "describe", f"{IMAGE}@{DIGEST}", "--project", "a-project",
                      "--show-provenance", "--format=json"]]


def test_signature_is_always_not_verified_while_od3_is_open(monkeypatch, capsys):
    assert deploy.REFUSAL_REASONS == ("missing_provenance", "unknown_shape", "wrong_builder", "wrong_repository", "wrong_branch",
                                      "wrong_commit", "archive_source")
    assert deploy.SIGNATURE_NOT_VERIFIED == "not_verified_od3"
    for document, exception in ((_provenance(), None), (_provenance(uri=ARCHIVE_URI), "FREEZE-R7"), (_provenance(commit=OTHER_COMMIT), None), (None, None)):
        result = deploy.provenance_result(DIGEST, COMMIT, document, exception)
        assert result["signature"] == "not_verified_od3", result
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch)
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST]) == 0
    out = capsys.readouterr().out
    assert "signatures: not verified (OD-3)." in out.splitlines() and "signature verified" not in out.lower()


def _gcloud_argvs(source: str) -> list[tuple[str, ...]]:
    """Every argv passed to _gcloud in a script, as its leading literal words: a list literal at the call, a name bound to
    one, or a call of a module function that returns one. An argv it cannot read fails the test."""
    tree = ast.parse(source)
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}

    def words(node: ast.expr) -> tuple[str, ...]:
        out = []
        for element in node.elts:
            if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
                break
            out.append(element.value)
        return tuple(out)

    def resolve(node: ast.expr, scope: ast.FunctionDef) -> tuple[str, ...]:
        if isinstance(node, ast.List):
            return words(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions:
            returns = [n.value for n in ast.walk(functions[node.func.id]) if isinstance(n, ast.Return) and n.value is not None]
            assert len(returns) == 1, node.func.id
            return resolve(returns[0], functions[node.func.id])
        if isinstance(node, ast.Name):
            bound = [n.value for n in ast.walk(scope) if isinstance(n, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == node.id for target in n.targets)]
            assert len(bound) == 1, node.id
            return resolve(bound[0], scope)
        raise AssertionError(f"an argv the test cannot read: {ast.dump(node)}")

    argvs = []
    for scope in functions.values():
        for node in ast.walk(scope):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_gcloud":
                assert len(node.args) == 1 and not node.keywords
                argvs.append(resolve(node.args[0], scope))
    return argvs


def test_the_gcloud_write_verbs_are_exactly_the_pinned_set():
    # The provenance gate adds one read and no write: the writes stay the deploy and the traffic pin (the set Phase 12
    # freezes at its base), and every other gcloud call is a describe.
    source = (REPO_ROOT / "scripts" / "deploy_by_digest.py").read_text(encoding="utf-8")
    argvs = _gcloud_argvs(source)
    writes = sorted(argv[:2] if argv[:2] == ("run", "deploy") else argv[:3] for argv in argvs if "describe" not in argv[:4])
    reads = sorted(argv[:4] for argv in argvs if "describe" in argv[:4])
    assert writes == [("run", "deploy"), ("run", "services", "update-traffic")]
    assert reads == [("artifacts", "docker", "images", "describe"), ("artifacts", "docker", "images", "describe"),
                     ("run", "services", "describe")]
    # The provenance read is the read_provenance describe: the only argv that asks for --show-provenance.
    asks = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.List)
            and any(isinstance(element, ast.Constant) and element.value == "--show-provenance" for element in node.elts)]
    assert len(asks) == 1 and [element.value for element in asks[0].elts[:4]] == ["artifacts", "docker", "images", "describe"]
    # Control: a planted write verb is seen.
    planted = source.replace('"--show-provenance"', '"--show-provenance"]); _gcloud(["artifacts", "docker", "images", "delete"')
    assert any(argv[:4] == ("artifacts", "docker", "images", "delete") for argv in _gcloud_argvs(planted))


def _lopsided_equals(source: str) -> list[tuple[int, str]]:
    """Each `=` operator with a space on one side only (PEP 8 E225), as (line, text). A keyword argument (`f(a=b)`) and a
    spaced assignment (`a = b`) are both symmetric and pass."""
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    found = []
    for before, token, after in zip(tokens, tokens[1:], tokens[2:]):
        if token.type == tokenize.OP and token.string == "=":
            space_before = before.end != token.start
            space_after = after.start != token.end and after.start[0] == token.end[0]
            if space_before != space_after:
                found.append((token.start[0], token.line.strip()))
    return found


@pytest.mark.parametrize("path", ["scripts/deploy_by_digest.py", "scripts/rollback_by_digest.py",
                                  "apps/api/tests/test_deployment_pipeline.py"])
def test_the_provenance_seam_files_have_no_lopsided_assignment(path):
    # The C9 verifier found existing lines edited to `tag =repoint_tag(`, `step =next(` and `code =deploy.main(` with no
    # functional reason; the first sits on the line the gate's ordering depends on. No linter in CI catches it, so this does.
    assert _lopsided_equals((REPO_ROOT / path).read_text(encoding="utf-8")) == []
    # Control: a planted lopsided assignment is seen, and a keyword argument is not.
    assert _lopsided_equals("tag =f(a=1)\n") == [(1, "tag =f(a=1)")]


def test_rollback_prints_a_deploy_by_digest_invocation(monkeypatch, capsys):
    # The rollback redeploy is a deploy_by_digest.py invocation, so it passes the same provenance gate (design E17f; build
    # plan C9, SC-11E-10 (i)); while OD-3 is open it carries the owner-exception flags (SC-11E-20), and the raw gcloud line
    # says it is what that script runs once the gate passes.
    spec = importlib.util.spec_from_file_location("rollback_by_digest_for_deploy", REPO_ROOT / "scripts" / "rollback_by_digest.py")
    rollback = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rollback)
    frontend = IMAGE.replace("qcai-api", "qcai-frontend")

    def release(commit: str, digest: str, revision: str) -> dict:
        return {"record_version": 2, "commit": commit, "ok": True, "services": [{"service": "qcai-frontend", "problems": [], "traffic": [
            {"revision": revision, "percent": 100, "image_digest": f"{frontend}@{digest}"}]}]}

    target_digest = "sha256:" + "b" * 64
    records = [("2026-11-17T000000Z.json", release(OTHER_COMMIT, target_digest, "qcai-frontend-00050-abc")),
               ("2026-11-18T000000Z.json", release(COMMIT, DIGEST, "qcai-frontend-00051-def"))]
    lines = rollback.plan(records, "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    (step,) = [line for line in lines if line.startswith("1. ")]
    prefix, mark = "1. python scripts/deploy_by_digest.py ", f"  {rollback.WRITE_MARK}"
    assert step.startswith(prefix) and step.endswith(mark)
    invocation = step.removeprefix(prefix).removesuffix(mark)
    assert invocation.endswith(" --allow-unbound-provenance --owner-exception <owner approval reference>")
    raw = [line for line in lines if "gcloud run deploy" in line]
    assert len(raw) == 1 and raw[0].startswith("   which runs, once its provenance gate passes: gcloud run deploy "), raw
    # Filled in, deploy_by_digest.py accepts it and, on its plan path, runs the provenance gate on the target digest: an
    # archive-built image is admitted only as the recorded owner exception.
    arguments = invocation.replace("<owner approval reference>", "FREEZE-R7").split()
    parsed = deploy.build_parser().parse_args(arguments)
    assert (parsed.service, parsed.commit, parsed.digest, parsed.execute, parsed.no_pin) == ("qcai-frontend", OTHER_COMMIT, target_digest, True, True)
    assert (parsed.allow_unbound_provenance, parsed.owner_exception) == (True, "FREEZE-R7")
    reads: list = []
    _provenance_seam(monkeypatch, _provenance(uri=ARCHIVE_URI), reads=reads)
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    assert deploy.main([argument for argument in arguments if argument != "--execute"]) == 0
    assert reads == [(frontend, target_digest, deploy.DEFAULT_PROJECT)]
    assert "commit binding unverified" in capsys.readouterr().out
