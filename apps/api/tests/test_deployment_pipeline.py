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
from app.core.withdrawals import EMPTY_FILE_TEXT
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
    # A repository-connected trigger names its build service account (P2-12-D-37), and a build that names one needs a
    # supported log destination: Cloud Logging only, never the legacy bucket.
    assert "logging: CLOUD_LOGGING_ONLY" in options
    assert [line for line in options if line.startswith("logging:")] == ["logging: CLOUD_LOGGING_ONLY"]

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
    # backup id the record now requires; the record's checks and exit code are otherwise as before. Slice 11-E (record
    # version 3): the run also names the serving digest's provenance result and the SBOM digest the record now requires.
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)
    supply_chain = _supply_chain_arguments(tmp_path / "inputs", [_bound_result()])

    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                        *supply_chain, "--write", str(tmp_path)]) == 0
    (written,) = tmp_path.glob("*.json")
    saved = json.loads(written.read_text(encoding="utf-8"))
    assert saved["ok"] is True and saved["commit"] == COMMIT
    assert saved["services"][0]["traffic"][0]["image_digest"] == f"{IMAGE}@{DIGEST}"
    # Record version 4 (PD-265, design C3, E17f): the /ready versions, without what a record does not keep, and the backup id.
    assert (saved["record_version"], saved["backup_id"], saved["problems"]) == (4, "1764000000000", [])
    assert saved["services"][0]["ready"] == {key: value for key, value in READY.items() if key not in ("lessons", "ledger")}

    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok"})
    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                        *supply_chain]) == 1


def test_record_flags_missing_backup_id(monkeypatch, tmp_path, capsys):
    # FREEZE.md: a release carries "A backup id taken immediately before". The id is the operator's (no new gcloud read).
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)
    # Slice 11-E: the provenance result and SBOM digest are given, so the backup id is the one missing input.
    supply_chain = _supply_chain_arguments(tmp_path / "inputs", [_bound_result()])

    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", *supply_chain,
                        "--write", str(tmp_path)]) == 1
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
    # A frontend image built before DI-421 has no /ready commit: status alone is checked, and its versions are what it
    # reports.
    frontend = _entry(_service(latest=False), _revision(), {"commit": COMMIT}, {"status": "ready", "api_origin": "https://api.qantumlearn.academy", "api_status": "ready"})
    assert frontend["problems"] == [] and frontend["ready"] == {"status": "ready", "api_status": "ready"}


def test_a_frontend_ready_commit_is_kept_and_compared_since_di_421(monkeypatch, tmp_path):
    # DI-421 (PD-252): the frontend's /ready reports the image's own commit (GIT_SHA). The record keeps it with the
    # frontend's status and api_status, and compares it with the release's commit as it compares the API's, so a frontend
    # /ready that names another commit (the API's, in a mixed release) is a failed check. The entry is the frontend's own
    # (service qcai-frontend, its public host), never an API entry carrying a frontend body (the DI-421 review's T1).
    body = {"status": "ready", "commit": COMMIT, "api_origin": "https://api.qantumlearn.academy", "api_status": "ready"}
    revisions = {"qcai-api-00037-abc": _revision()}
    frontend = record.service_entry("qcai-frontend", "https://qantumlearn.academy", _service(latest=False), revisions,
                                    {"commit": COMMIT}, COMMIT, body)
    assert frontend["problems"] == [] and frontend["ready"] == {"status": "ready", "commit": COMMIT, "api_status": "ready"}
    mixed = record.service_entry("qcai-frontend", "https://qantumlearn.academy", _service(latest=False), revisions,
                                 {"commit": COMMIT}, COMMIT, {**body, "commit": OTHER_COMMIT})
    assert mixed["problems"] == [f"/ready reports commit '{OTHER_COMMIT}', expected {COMMIT}"]
    # End to end: deployment_record.main writes the frontend's record with its /ready commit, and the synthetic probe,
    # reading that record, checks the frontend's /ready commit from then on (synthetic_probe.ready_commit_recorded).
    spec = importlib.util.spec_from_file_location("di421_synthetic_probe", REPO_ROOT / "scripts" / "synthetic_probe.py")
    probe = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "di421_synthetic_probe", probe)
    spec.loader.exec_module(probe)
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    supply_chain = [*_supply_chain_arguments(tmp_path / "inputs", [_bound_result()], sbom=False),
                    "--sbom-digest", f"qcai-frontend={SBOM_DIGEST}", "--sbom-ci-run", SBOM_CI_RUN]
    for name, ready, problems in (("kept", body, []),
                                  ("mixed", {**body, "commit": OTHER_COMMIT}, mixed["problems"])):
        monkeypatch.setattr(record, "fetch_ready", lambda url, ready=ready: ready)
        written = tmp_path / name
        written.mkdir()
        code = record.main(["--commit", COMMIT, "--service", "qcai-frontend=https://qantumlearn.academy",
                            "--backup-id", "1764000000000", *supply_chain, "--write", str(written)])
        (path,) = written.glob("*.json")
        saved = json.loads(path.read_text(encoding="utf-8"))
        (entry,) = saved["services"]
        assert (entry["service"], entry["ready"]["commit"], entry["problems"]) == ("qcai-frontend", ready["commit"], problems)
        assert code == (0 if not problems else 1) and saved["ok"] is (not problems), name
        assert probe.ready_commit_recorded(written, "qcai-frontend") is True, name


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


# --- Record version 3: provenance, binding, SBOM digest and verification (Phase 11 design E17f, E25; build plan C10) ---

OTHER_DIGEST = "sha256:" + "f" * 64
SBOM_DIGEST = "sha256:" + "5" * 64
SBOM_CI_RUN = "1764000000"


def _bound_result(digest: str = DIGEST, commit: str = COMMIT) -> dict:
    """The result deploy_by_digest.py writes for a bound image (the contract the record reads)."""
    return deploy.provenance_result(digest, commit, _provenance(commit=commit, digest=digest), None)


def _supply_chain_arguments(directory: Path, results: list[dict], sbom: bool = True) -> list[str]:
    """--provenance-result per result (each written to a file) and, unless sbom is False, the API's SBOM digest and run."""
    directory.mkdir(parents=True, exist_ok=True)
    arguments = []
    for number, result in enumerate(results):
        path = directory / f"provenance-{number}.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        arguments += ["--provenance-result", str(path)]
    return arguments + (["--sbom-digest", f"qcai-api={SBOM_DIGEST}", "--sbom-ci-run", SBOM_CI_RUN] if sbom else [])


def _record_run(monkeypatch, directory: Path, arguments: list[str]) -> tuple[int, dict]:
    """deployment_record.main for qcai-api serving IMAGE@DIGEST at COMMIT, with the reads replaced: (exit code, record)."""
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)
    code = record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                        *arguments, "--write", str(directory / "records")])
    (written,) = (directory / "records").glob("*.json")
    return code, json.loads(written.read_text(encoding="utf-8"))


def test_record_flags_missing_provenance(monkeypatch, tmp_path):
    # TEST PLAN L1054: a serving digest with no provenance result is a failed check, never read as verified.
    code, saved = _record_run(monkeypatch, tmp_path / "none", _supply_chain_arguments(tmp_path / "none", []))
    entry = saved["services"][0]
    assert (code, saved["ok"], entry["problems"]) == (1, False, ["provenance not recorded for qcai-api-00037-abc"])
    assert [entry[key] for key in ("provenance", "verification", "binding", "binding_note", "owner_exception", "signature")] == [None] * 6
    assert (saved["kind"], saved["attempts"]) == ("deployment", [])
    # A (refused) result for a digest nothing serves does not cover the serving one: it is an attempt.
    elsewhere = deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)
    code, saved = _record_run(monkeypatch, tmp_path / "elsewhere", _supply_chain_arguments(tmp_path / "elsewhere", [elsewhere]))
    assert code == 1 and saved["services"][0]["problems"] == ["provenance not recorded for qcai-api-00037-abc"]
    assert saved["services"][0]["verification"] is None and saved["attempts"] == [elsewhere]
    # The serving digest's result, verified and bound, is copied into the entry and the record holds.
    bound = _bound_result()
    code, saved = _record_run(monkeypatch, tmp_path / "bound", _supply_chain_arguments(tmp_path / "bound", [bound]))
    entry = saved["services"][0]
    assert (code, saved["ok"], entry["problems"], saved["kind"], saved["attempts"]) == (0, True, [], "deployment", [])
    assert entry["provenance"] == bound
    assert (entry["verification"], entry["binding"], entry["binding_note"], entry["owner_exception"], entry["signature"]) == (
        "fields_verified", "bound", None, None, "not_verified_od3")
    # A refused result for the serving digest, and a verified result naming another commit, are failed checks.
    refused = deploy.provenance_result(DIGEST, COMMIT, _provenance(builder="https://example.org/builder"), None)
    code, saved = _record_run(monkeypatch, tmp_path / "refused", _supply_chain_arguments(tmp_path / "refused", [refused]))
    assert (code, saved["services"][0]["problems"], saved["services"][0]["verification"]) == (
        1, ["provenance refused (wrong_builder)"], "refused")
    other = _bound_result(commit=OTHER_COMMIT)
    code, saved = _record_run(monkeypatch, tmp_path / "other", _supply_chain_arguments(tmp_path / "other", [other]))
    assert (code, saved["services"][0]["problems"]) == (1, [f"provenance result names commit {OTHER_COMMIT}, expected {COMMIT}"])
    # Traffic split across two digests cannot be stated by one entry: a failed check, whatever results are given.
    routes = [{"latestRevision": False, "percent": 50, "revisionName": "qcai-api-00037-abc"},
              {"latestRevision": False, "percent": 50, "revisionName": "qcai-api-00038-def"}]
    revisions = {"qcai-api-00037-abc": _revision(), "qcai-api-00038-def": _revision(f"{IMAGE}@{OTHER_DIGEST}")}
    entry = record.service_entry("qcai-api", "https://api.qantumlearn.academy", _service(latest=False, routes=routes), revisions,
                                 {"commit": COMMIT}, COMMIT, READY)
    split = record.add_supply_chain({"commit": COMMIT, "services": [entry], "problems": []},
                                    [bound, _bound_result(digest=OTHER_DIGEST)], {"qcai-api": SBOM_DIGEST}, SBOM_CI_RUN)
    assert split["ok"] is False and entry["provenance"] is None and entry["problems"] == [
        "provenance not recorded: 2 digests serve traffic (a record states one per service)"]


def test_record_states_commit_binding_unverified_for_an_owner_exception(monkeypatch, tmp_path, capsys):
    # An archive-built image admitted under the owner's exception (design E17f): recorded as unbound with the text "commit
    # binding unverified"; the exception is an owner-approved exception, not a failed check and never a pass.
    unbound = deploy.provenance_result(DIGEST, COMMIT, _provenance(uri=ARCHIVE_URI), "FREEZE-R7")
    assert unbound["binding"] == "unbound_owner_exception"
    code, saved = _record_run(monkeypatch, tmp_path, _supply_chain_arguments(tmp_path, [unbound]))
    entry = saved["services"][0]
    assert (code, entry["problems"]) == (0, [])
    assert (entry["verification"], entry["binding"], entry["binding_note"], entry["owner_exception"], entry["signature"]) == (
        "fields_verified", "unbound_owner_exception", "commit binding unverified", "FREEZE-R7", "not_verified_od3")
    printed = capsys.readouterr().out
    assert '"binding_note": "commit binding unverified"' in printed and "signature verified" not in printed.lower()
    assert record.BINDING_UNVERIFIED_NOTE == "commit binding unverified"


def test_record_records_a_refused_attempt(monkeypatch, tmp_path, capsys):
    # E25: a refused deploy moves nothing, so the record is written with the commit the services serve (it checks /health
    # against --commit), and the refusal goes into attempts; the record is kind refused_attempt. The record command is the
    # one the refusal prints, filled in.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch, _provenance(uri=ARCHIVE_URI, commit=OTHER_COMMIT, digest=OTHER_DIGEST))
    out_file = tmp_path / "refused.json"
    assert deploy.main(["--service", "qcai-api", "--commit", OTHER_COMMIT, "--digest", OTHER_DIGEST, "--provenance-out", str(out_file)]) == 3
    (instruction,) = [line for line in capsys.readouterr().err.splitlines() if line.startswith("Record the refusal before any retry: ")]
    command = instruction.removeprefix("Record the refusal before any retry: python scripts/deployment_record.py ")
    arguments = command.replace("<serving commit>", COMMIT).split()
    assert arguments[:2] == ["--commit", COMMIT] and arguments[-2:] == ["--write", "deploy/records"]
    code, saved = _record_run(monkeypatch, tmp_path, arguments[2:-2] + _supply_chain_arguments(tmp_path, []))
    refusal = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["commit"] == COMMIT and saved["kind"] == "refused_attempt"
    assert saved["attempts"] == [refusal]
    assert (refusal["digest"], refusal["commit"], refusal["refusal_reason"]) == (OTHER_DIGEST, OTHER_COMMIT, "archive_source")
    # The serving digest's own provenance is still unrecorded, and says so; the refusal itself is not a failed check.
    assert code == 1 and saved["services"][0]["problems"] == ["provenance not recorded for qcai-api-00037-abc"]
    # With the serving digest's result too, the record is a deployment record that also carries the attempt.
    code, saved = _record_run(monkeypatch, tmp_path / "both", _supply_chain_arguments(tmp_path / "both", [refusal, _bound_result()]))
    assert (code, saved["kind"], saved["attempts"]) == (0, "deployment", [refusal])


def test_record_flags_a_missing_sbom_digest(monkeypatch, tmp_path):
    code, saved = _record_run(monkeypatch, tmp_path / "none", _supply_chain_arguments(tmp_path / "none", [_bound_result()], sbom=False))
    assert (code, saved["services"][0]["problems"]) == (1, ["sbom digest not recorded"])
    assert saved["services"][0]["sbom_digest"] is None and saved["sbom_ci_run"] is None
    code, saved = _record_run(monkeypatch, tmp_path / "given", _supply_chain_arguments(tmp_path / "given", [_bound_result()]))
    assert (code, saved["services"][0]["sbom_digest"], saved["sbom_ci_run"]) == (0, SBOM_DIGEST, SBOM_CI_RUN)


def test_record_refuses_a_malformed_sbom_digest_or_run_id(monkeypatch):
    # The digests and the run id are the operator's copy of the check_sbom.py CI output: anything else is refused before
    # any read.
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: pytest.fail("nothing may be read"))
    base = ["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000"]
    good = f"qcai-api={SBOM_DIGEST}"
    for arguments in (
        ["--sbom-digest", "qcai-api=sha256:short", "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", f"qcai-api={SBOM_DIGEST.upper()}", "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", f"qcai-api=md5:{'5' * 32}", "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", SBOM_DIGEST, "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", f"={SBOM_DIGEST}", "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", f"qcai-frontend={SBOM_DIGEST}", "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", good, "--sbom-digest", good, "--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", good],
        ["--sbom-ci-run", SBOM_CI_RUN],
        ["--sbom-digest", good, "--sbom-ci-run", "run-1764"],
        ["--sbom-digest", good, "--sbom-ci-run", "0"],
        ["--sbom-digest", good, "--sbom-ci-run", ""],
        ["--sbom-digest", good, "--sbom-ci-run", "https://github.com/x/y/actions/runs/1"],
    ):
        with pytest.raises(SystemExit):
            record.main(base + arguments)


def test_record_refuses_a_malformed_provenance_result(monkeypatch, tmp_path):
    # The record reads the result contract deploy_by_digest.py writes (Phase 12 reads it too): a file that does not match it
    # is refused before any read, never guessed. The record's enumerations are the deploy script's.
    assert (record.REFUSAL_REASONS, record.SIGNATURE_NOT_VERIFIED) == (deploy.REFUSAL_REASONS, deploy.SIGNATURE_NOT_VERIFIED)
    assert record.OWNER_EXCEPTION_PATTERN.pattern == deploy.OWNER_EXCEPTION_PATTERN.pattern
    for document, exception in ((_provenance(), None), (_provenance(uri=ARCHIVE_URI), "FREEZE-R7"), (None, None),
                                (_provenance(commit=OTHER_COMMIT), None), (_provenance(branch="release"), None)):
        result = deploy.provenance_result(DIGEST, COMMIT, document, exception)
        assert record.provenance_result_problems(result) == [], result
        assert set(result) == record.PROVENANCE_RESULT_KEYS
        assert result["verification"] in record.VERIFICATIONS and result["binding"] in (*record.BINDINGS, None)
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: pytest.fail("nothing may be read"))
    bound = _bound_result()
    refused = deploy.provenance_result(DIGEST, COMMIT, None, None)
    for number, broken in enumerate((
        "{not json", "[]", {key: value for key, value in bound.items() if key != "signature"}, {**bound, "extra": 1},
        {**bound, "signature": "verified"}, {**bound, "verification": "passed"}, {**bound, "binding": "trusted"},
        {**bound, "digest": "latest"}, {**bound, "commit": COMMIT[:12]}, {**bound, "owner_exception": "FREEZE-R7"},
        {**bound, "binding": "unbound_owner_exception"}, {**bound, "refusal_reason": "wrong_commit"},
        {**refused, "refusal_reason": None}, {**refused, "refusal_reason": "looks_fine"}, {**refused, "binding": "bound"},
        {**bound, "source": "git"}, {**bound, "builder": 7},
        {**bound, "owner_exception": ""}, {**bound, "owner_exception": 5}, {**bound, "owner_exception": []},
        {**bound, "binding": "unbound_owner_exception", "owner_exception": "free text with spaces"},
        {**bound, "binding": "unbound_owner_exception", "owner_exception": "a@b.example"},
        {**bound, "binding": "unbound_owner_exception", "owner_exception": "x" * 500},
        {**refused, "owner_exception": ""},
    )):
        if isinstance(broken, dict):
            assert record.provenance_result_problems(broken), broken
        path = tmp_path / f"broken-{number}.json"
        path.write_text(broken if isinstance(broken, str) else json.dumps(broken), encoding="utf-8")
        with pytest.raises(SystemExit):
            record.main(["--commit", COMMIT, "--provenance-result", str(path)])
    # A missing file, and two results for one digest, are refused too.
    with pytest.raises(SystemExit):
        record.main(["--commit", COMMIT, "--provenance-result", str(tmp_path / "absent.json")])
    with pytest.raises(SystemExit):
        record.main(["--commit", COMMIT, *_supply_chain_arguments(tmp_path / "twice", [bound, refused], sbom=False)])


def test_record_makes_no_new_gcloud_call(monkeypatch, tmp_path):
    # Slice 11-E's fields come from the operator's files: the record's reads stay the two describes and the two fetches
    # (replaced here), and any other process or network call fails the test.
    calls = []
    monkeypatch.setattr(record, "gcloud_json", lambda arguments: pytest.fail(f"no other gcloud call: {arguments}"))
    monkeypatch.setattr(record.subprocess, "run", lambda *args, **kwargs: pytest.fail("no process may run"))
    monkeypatch.setattr(record.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("no network call"))
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: calls.append(("service", name)) or _service(latest=False))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: calls.append(("revision", name)) or _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: calls.append(("health", url)) or {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: calls.append(("ready", url)) or READY)
    arguments = _supply_chain_arguments(tmp_path, [_bound_result(), deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)])
    assert record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                        *arguments]) == 0
    assert calls == [("service", "qcai-api"), ("revision", "qcai-api-00037-abc"), ("health", "https://api.qantumlearn.academy"),
                     ("ready", "https://api.qantumlearn.academy")]


def test_the_record_steps_name_the_provenance_and_sbom_inputs(monkeypatch, tmp_path, capsys):
    # A record without the provenance result and the SBOM digest fails, so the deploy's step 5 and the rollback's step 3
    # name them; filled in, each printed command is one the record accepts.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch)
    result_file = tmp_path / "result.json"
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--provenance-out", str(result_file)]) == 0
    lines = capsys.readouterr().out.splitlines()
    step = lines[lines.index(next(line for line in lines if line.startswith("5. record: "))) + 1]
    assert step.startswith(f"   with --provenance-result {result_file.as_posix()} ") and "--sbom-digest <service>=<sbom sha256>" in step
    assert "--sbom-ci-run <CI run id>" in step and "without them the record fails" in step
    assert "--sbom-digest <service>=sha256:<hex> per service and --sbom-ci-run <run id>" in " ".join(deploy.__doc__.split())
    rollback = _load_rollback()
    lines = rollback.plan([("2026-11-17T000000Z.json", _release(OTHER_COMMIT, "sha256:" + "b" * 64, "qcai-frontend-00050-abc")),
                           ("2026-11-18T000000Z.json", _release(COMMIT, DIGEST, "qcai-frontend-00051-def"))],
                          "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    (step3,) = [line for line in lines if line.startswith("3. ")]
    command = step3.removeprefix("3. python scripts/deployment_record.py ").split(", then commit the record by PR")[0]
    filled = (command.replace("<backup id>", "1764000000000").replace("<the provenance result step 1 printed, saved to a file>", str(result_file))
              .replace("<service>=<sbom sha256>", f"qcai-frontend={SBOM_DIGEST}").replace("<CI run id>", SBOM_CI_RUN))
    called = {}

    class Stop(Exception):
        pass

    def no_read(commit, project, region, services, now, backup_id=None):
        called.update(commit=commit, backup_id=backup_id)
        return {}

    def stop_with_the_inputs(built, results, sbom_digests, sbom_ci_run):
        called.update(results=results, sbom_digests=sbom_digests, sbom_ci_run=sbom_ci_run)
        raise Stop

    monkeypatch.setattr(record, "build_record", no_read)
    monkeypatch.setattr(record, "add_supply_chain", stop_with_the_inputs)
    with pytest.raises(Stop):
        record.main(filled.split())
    assert called == {"commit": OTHER_COMMIT, "backup_id": "1764000000000", "results": [json.loads(result_file.read_text(encoding="utf-8"))],
                      "sbom_digests": {"qcai-frontend": SBOM_DIGEST}, "sbom_ci_run": SBOM_CI_RUN}


# --- Deploying by digest ---

# Provenance fixtures (design E17f; build plan C9; SC-11E-49). `_provenance` is an in-toto statement with a SLSA v0.1
# predicate, whose shape and builder id are INFERRED (SC-11E-21); `_provenance_v1` is the SLSA v1 output Google's
# documentation page shows, with this repository's names; `_document` puts entries in one `--show-provenance` document.
REPOSITORY = deploy.source_repository()
ARCHIVE_URI = f"gs://{deploy.DEFAULT_PROJECT}_cloudbuild/source/1764000000.123-abc.tgz#1764000000123456"
BUILD_ID = "e73ca1d4-ec4a-4ea6-acdd-ac8bb16dcc79"
STEP_IMAGE = "154fcd4d2d65c6a35b06b98053a0829c581e223d530be5719326f5d85d680e8d"


def _document(*documents: dict, digest: str = DIGEST) -> dict:
    """One document holding a copy of every entry of the given ones."""
    return {"image_summary": {"digest": digest},
            "provenance_summary": {"provenance": [json.loads(json.dumps(entry)) for document in documents
                                                      for entry in document["provenance_summary"]["provenance"]]}}


def _subjects(digest: str, image: str, tag: str) -> list[dict]:
    sha = digest.removeprefix("sha256:")
    return [{"digest": {"sha256": sha}, "name": f"https://{image}"}, {"digest": {"sha256": sha}, "name": f"https://{image}:{tag}"}]


def _provenance(*, builder: str = deploy.CLOUD_BUILD_BUILDER_ID, uri: str | None = None, branch: str = "main", commit: str = COMMIT,
                digest: str = DIGEST, image: str = IMAGE) -> dict:
    uri = f"git+{REPOSITORY}" if uri is None else uri
    material = {"sha1": commit} if uri.startswith("git+") else {"sha256": "1" * 64}
    substitutions = {"BRANCH_NAME": branch, "COMMIT_SHA": commit} if uri.startswith("git+") else {"_GIT_SHA": commit}
    statement = {
        "_type": "https://in-toto.io/Statement/v0.1",
        "predicateType": "https://slsa.dev/provenance/v0.1",
        "subject": _subjects(digest, image, commit),
        "slsaProvenance": {
            "builder": {"id": builder},
            "recipe": {"type": "https://cloudbuild.googleapis.com/CloudBuildYaml@v0.1", "arguments": {"substitutions": substitutions}},
            "materials": [{"uri": uri, "digest": material}],
            "metadata": {"buildInvocationId": BUILD_ID},
        },
    }
    return {"image_summary": {"digest": digest}, "provenance_summary": {"provenance": [{"kind": "BUILD", "build": {"intotoStatement": statement}}]}}


def _provenance_v1(*, commit: str = COMMIT, branch: str = "main", uri: str | None = None, digest: str = DIGEST, image: str = IMAGE) -> dict:
    """Google's documented `--show-provenance` output (SLSA v1), or the INFERRED archive form when `uri` is an archive."""
    archive = uri is not None and not uri.startswith("git+")
    external: dict = {"substitutions": {"_GIT_SHA": commit}} if archive else {
        "buildConfigSource": {"path": "infra/cloudbuild/api-image.yaml", "ref": f"refs/heads/{branch}", "repository": f"git+{REPOSITORY}"},
        "substitutions": {}}
    system = {"BUILD_ID": BUILD_ID, "LOCATION": "global", "PROJECT_NUMBER": "1"}
    if not archive:
        system.update(BRANCH_NAME=branch, COMMIT_SHA=commit, REF_NAME=branch, REVISION_ID=commit, SHORT_SHA=commit[:7])
    source = ({"digest": {"sha256": "1" * 64}, "uri": uri} if archive
              else {"digest": {"gitCommit": commit}, "uri": uri or f"git+{REPOSITORY}@refs/heads/{branch}"})
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "predicateType": "https://slsa.dev/provenance/v1",
        "subject": _subjects(digest, image, "latest"),
        "predicate": {
            "buildDefinition": {
                "buildType": "https://cloud.google.com/build/gcb-buildtypes/google-worker/v1",
                "externalParameters": external, "internalParameters": {"systemSubstitutions": system},
                "resolvedDependencies": [source, {"digest": {"sha256": STEP_IMAGE},
                                                  "uri": f"gcr.io/cloud-builders/docker@sha256:{STEP_IMAGE}"}]},
            "runDetails": {"builder": {"id": "https://cloudbuild.googleapis.com/GoogleHostedWorker"}, "byproducts": [{}],
                           "metadata": {"invocationId": f"https://cloudbuild.googleapis.com/v1/projects/{deploy.DEFAULT_PROJECT}/locations/global/builds/{BUILD_ID}"}}},
    }
    return {"image_summary": {"digest": digest}, "provenance_summary": {"provenance": [
        {"kind": "BUILD", "build": {"inTotoSlsaProvenanceV1": statement}, "resourceUri": f"https://{image}@{digest}"}]}}


TRIGGER_URI = "projects/1/locations/us-central1/triggers/b9ad69cf-a773-45a1-96a7-5418b91b95c4"


def _provenance_trigger(*, commit: str = COMMIT, branch: str = "main", digest: str = DIGEST, image: str = IMAGE) -> dict:
    """A repository-connected trigger build's document, in the shape of the first real one (P2-12-D-37; build 352c86e2,
    2026-12-03; DI-170): a SLSA v0.1 statement as `_provenance` (builder `...@v0.3`) and a SLSA v1 statement whose git
    dependency URI has no `@refs/heads/` suffix, with no `buildConfigSource`, the branch and commit stated in the system
    substitutions beside the trigger's build configuration path, a `triggerUri`, and the trigger's declared substitution
    unexpanded (`_GIT_SHA: $COMMIT_SHA`)."""
    service = image.rsplit("/", 1)[-1]
    config, trigger = deploy.TRIGGER_BUILD_CONFIG_PATHS[service], deploy.TRIGGER_NAMES[service]
    v01 = _provenance(commit=commit, branch=branch, digest=digest, image=image)
    v01_statement = v01["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]
    v01_statement["slsaProvenance"]["recipe"]["arguments"]["substitutions"].update(
        REF_NAME=branch, REVISION_ID=commit, SHORT_SHA=commit[:7], _GIT_SHA=commit, TRIGGER_NAME=trigger,
        TRIGGER_BUILD_CONFIG_PATH=config)
    v1 = _provenance_v1(commit=commit, branch=branch, digest=digest, image=image)
    definition = v1["provenance_summary"]["provenance"][0]["build"]["inTotoSlsaProvenanceV1"]["predicate"]["buildDefinition"]
    definition["externalParameters"] = {"substitutions": {"_GIT_SHA": "$COMMIT_SHA"}}
    definition["internalParameters"]["systemSubstitutions"].update(TRIGGER_BUILD_CONFIG_PATH=config, TRIGGER_NAME=trigger)
    definition["internalParameters"]["triggerUri"] = TRIGGER_URI
    definition["resolvedDependencies"][0] = {"digest": {"gitCommit": commit}, "uri": f"git+{REPOSITORY}.git"}
    return _document(v01, v1, digest=digest)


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
        assert runs[0][4]["source"] == {"kind": "archive", "uri": uri, "branch": None, "commit": None, "digest": {"sha256": "1" * 64}}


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
            deploy.verify_provenance(_provenance(), COMMIT, allow_unbound=False, digest=DIGEST)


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
        return {"record_version": 2, "commit": commit, "project": deploy.DEFAULT_PROJECT, "region": deploy.DEFAULT_REGION,
                "ok": True, "services": [{"service": "qcai-frontend", "problems": [], "traffic": [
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
    _provenance_seam(monkeypatch, _provenance(uri=ARCHIVE_URI, commit=OTHER_COMMIT, digest=target_digest, image=frontend), reads=reads)
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    assert deploy.main([argument for argument in arguments if argument != "--execute"]) == 0
    assert reads == [(frontend, target_digest, deploy.DEFAULT_PROJECT)]
    assert "commit binding unverified" in capsys.readouterr().out


# --- Rollback over record version 3 (build plan C10, SC-11E-10 (ii)) ---
# In this module, not test_rollback_by_digest.py: slice 11-A's strategy-map test pins that module's test functions to
# 11-A's "New tests" table (the C9 precedent).


def _load_rollback():
    spec = importlib.util.spec_from_file_location("rollback_by_digest_for_records", REPO_ROOT / "scripts" / "rollback_by_digest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _release(commit: str, digest: str, revision: str, **fields) -> dict:
    """A qcai-frontend deployment record serving `digest` (record version 2 unless `fields` say otherwise)."""
    frontend = IMAGE.replace("qcai-api", "qcai-frontend")
    entry = {"service": "qcai-frontend", "problems": [], "traffic": [{"revision": revision, "percent": 100, "image_digest": f"{frontend}@{digest}"}]}
    return {"record_version": 2, "commit": commit, "project": deploy.DEFAULT_PROJECT, "region": deploy.DEFAULT_REGION,
            "ok": True, "services": [entry], **fields}


def test_rollback_skips_a_refused_attempt_record(monkeypatch):
    # A refused deploy is recorded with the serving commit and kind refused_attempt (E25): it records a refusal, not a
    # release, so the rollback never targets it, wherever it sits; a record of an unknown kind is refused, never guessed.
    rollback = _load_rollback()
    digests = ["sha256:" + digit * 64 for digit in "abc"]
    refusal = _release(OTHER_COMMIT, digests[1], "qcai-frontend-00051-def", record_version=3, kind="refused_attempt",
                       attempts=[deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)])
    records = [("2026-11-16T000000Z.json", _release("1" * 40, digests[0], "qcai-frontend-00050-abc")),
               ("2026-11-17T000000Z.json", _release(OTHER_COMMIT, digests[1], "qcai-frontend-00051-def", record_version=3, kind="deployment")),
               ("2026-11-17T120000Z.json", refusal),
               ("2026-11-18T000000Z.json", _release(COMMIT, digests[2], "qcai-frontend-00052-ghi"))]
    lines = rollback.plan(records, "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    assert lines[0] == "Rollback plan for qcai-frontend: target 2026-11-17T000000Z.json (the latest is 2026-11-18T000000Z.json)."
    # Only refusals before the latest: the release before them is the target, never a refusal.
    lines = rollback.plan(records[:2] + [records[2], ("2026-11-17T130000Z.json", refusal), records[3]], "qcai-frontend", None, [],
                          deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    assert "target 2026-11-17T000000Z.json" in lines[0]
    with pytest.raises(rollback.RollbackRefused, match="no record before"):
        rollback.plan([("2026-11-17T120000Z.json", refusal), records[3]], "qcai-frontend", None, [], deploy.DEFAULT_PROJECT,
                      deploy.DEFAULT_REGION)
    for kind in ("refused", "", None):
        odd = ("2026-11-17T120000Z.json", {**refusal, "kind": kind})
        with pytest.raises(rollback.RollbackRefused, match="has kind"):
            rollback.plan(records[:2] + [odd, records[3]], "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)


def test_record_version_is_above_11a_and_every_version_reads():
    # Slice 11-A wrote version 2; 11-E bumps it once. The reader reads every version from the first (no record_version) to
    # the current one, so a later bump (Phase 12) needs no edit here, and refuses what is not a version number.
    rollback = _load_rollback()
    assert record.RECORD_VERSION > 2 and record.RECORD_VERSION >= rollback.PROVENANCE_RECORD_VERSION == 3
    latest = ("2026-11-18T000000Z.json", _release(COMMIT, DIGEST, "qcai-frontend-00052-ghi"))
    target_digest = "sha256:" + "b" * 64
    for version in range(1, record.RECORD_VERSION + 2):
        fields = {"record_version": version} if version > 1 else {}
        target = _release(OTHER_COMMIT, target_digest, "qcai-frontend-00051-def", **fields)
        if version == 1:
            del target["record_version"]
        if version >= rollback.PROVENANCE_RECORD_VERSION:
            target["services"][0].update(verification="fields_verified", binding="bound")
        lines = rollback.plan([("2026-11-17T000000Z.json", target), latest], "qcai-frontend", None, [], deploy.DEFAULT_PROJECT,
                              deploy.DEFAULT_REGION)
        assert f"  image digest: {IMAGE.replace('qcai-api', 'qcai-frontend')}@{target_digest}" in lines, version
        expected = ("  provenance: fields_verified, binding bound" if version >= rollback.PROVENANCE_RECORD_VERSION
                    else "  provenance: not recorded (a record before slice 11-E)")
        assert expected in lines, (version, lines)
    for version in (0, -1, "3", True, 2.0, None):
        with pytest.raises(rollback.RollbackRefused, match="record_version"):
            rollback.plan([("2026-11-17T000000Z.json", _release(OTHER_COMMIT, target_digest, "r", record_version=version)), latest],
                          "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)


def test_the_committed_2026_11_18_record_stays_readable():
    # The four records of 2026-11-17/18 predate record_version: they read as version 1, kind deployment, with
    # slice 11-E's fields "not recorded", never as a failure, and the rollback still plans over them.
    rollback = _load_rollback()
    directory = REPO_ROOT / "deploy" / "records"
    committed = rollback.load_records(directory)
    for name, entry in committed:  # every later release's record reads as well
        assert rollback.record_version(name, entry) >= 1 and rollback.record_kind(name, entry) in rollback.RECORD_KINDS, name
    records = [(name, entry) for name, entry in committed if name < "2026-11-19"]
    assert [name for name, _ in records] == ["2026-11-17T124046Z.json", "2026-11-17T144502Z.json", "2026-11-18T051305Z.json",
                                             "2026-11-18T063307Z.json"]
    name, newest = records[-1]
    assert "record_version" not in newest and "kind" not in newest
    assert (rollback.record_version(name, newest), rollback.record_kind(name, newest)) == (1, "deployment")
    for service in ("qcai-api", "qcai-frontend"):
        assert rollback.provenance_state(name, newest, service) == "not recorded (a record before slice 11-E)"
        lines = rollback.plan(records, service, {"items": []} if service == "qcai-api" else None, [], deploy.DEFAULT_PROJECT,
                              deploy.DEFAULT_REGION)
        assert "target 2026-11-18T051305Z.json (the latest is 2026-11-18T063307Z.json)" in lines[0]
        assert "  provenance: not recorded (a record before slice 11-E)" in lines


def test_rollback_reads_the_new_record_version(monkeypatch, tmp_path):
    # A record deployment_record.py writes now (version 3, an owner-exception deploy) is a rollback target whose provenance
    # the plan states, "commit binding unverified" included; a version-3 record without a result says so.
    rollback = _load_rollback()
    unbound = deploy.provenance_result(DIGEST, COMMIT, _provenance(uri=ARCHIVE_URI), "FREEZE-R7")
    code, written = _record_run(monkeypatch, tmp_path / "unbound", _supply_chain_arguments(tmp_path / "unbound", [unbound]))
    assert code == 0 and written["record_version"] == record.RECORD_VERSION and written["kind"] == "deployment"
    latest = ("2026-12-02T000000Z.json", {"record_version": record.RECORD_VERSION, "kind": "deployment", "commit": OTHER_COMMIT,
                                          "project": deploy.DEFAULT_PROJECT, "region": deploy.DEFAULT_REGION, "services": [{"service": "qcai-api", "traffic": [
                                              {"revision": "qcai-api-00038-def", "percent": 100, "image_digest": f"{IMAGE}@{OTHER_DIGEST}"}]}]})
    lines = rollback.plan([("2026-12-01T000000Z.json", written), latest], "qcai-api", {"corpus_version": READY["corpus_version"]}, [],
                          deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    assert f"  image digest: {IMAGE}@{DIGEST}" in lines and f"  commit: {COMMIT}" in lines
    assert ("  provenance: fields_verified, binding unbound_owner_exception (commit binding unverified; owner exception FREEZE-R7)"
            in lines), lines
    code, unrecorded = _record_run(monkeypatch, tmp_path / "none", _supply_chain_arguments(tmp_path / "none", []))
    lines = rollback.plan([("2026-12-01T000000Z.json", unrecorded), latest], "qcai-api", {"corpus_version": READY["corpus_version"]}, [],
                          deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    assert "  provenance: not recorded (the record names no provenance result for the serving digest)" in lines
    assert "  the target record's own checks: FAILED (read its problems first)" in lines


def test_rollback_redeploys_a_bound_target_without_the_owner_exception(monkeypatch, capsys):
    # Since P2-12-D-37 releases are built by the repository-connected triggers and their records state binding bound. The
    # redeploy of such a target needs no owner exception: the plan omits both flags and says why, and deploy_by_digest.py
    # accepts the step as written and binds the digest. The same command without the flags is refused for an archive-built
    # image, and a target recorded under the exception, with no result, refused, or before slice 11-E keeps both flags.
    rollback = _load_rollback()
    frontend = IMAGE.replace("qcai-api", "qcai-frontend")
    target_digest = "sha256:" + "b" * 64
    latest = ("2026-12-03T000000Z.json", _release(COMMIT, DIGEST, "qcai-frontend-00052-ghi", record_version=3, kind="deployment"))
    prefix, mark = "1. python scripts/deploy_by_digest.py ", f"  {rollback.WRITE_MARK}"
    flags = " --allow-unbound-provenance --owner-exception <owner approval reference>"

    def step_one(target: dict) -> tuple[str, str]:
        lines = rollback.plan([("2026-12-02T000000Z.json", target), latest], "qcai-frontend", None, [], deploy.DEFAULT_PROJECT,
                              deploy.DEFAULT_REGION)
        index = next(number for number, line in enumerate(lines) if line.startswith("1. "))
        return lines[index], lines[index + 1]

    def version_3(**entry_fields) -> dict:
        target = _release(OTHER_COMMIT, target_digest, "qcai-frontend-00051-def", record_version=3, kind="deployment")
        target["services"][0].update(entry_fields)
        return target

    step, why = step_one(version_3(verification="fields_verified", binding="bound", owner_exception=None))
    assert step.startswith(prefix) and step.endswith(mark), step
    invocation = step.removeprefix(prefix).removesuffix(mark)
    assert "--allow-unbound-provenance" not in invocation and "--owner-exception" not in invocation, invocation
    assert "no owner exception is needed" in why and "refuses anything but bound" in why
    parsed = deploy.build_parser().parse_args(invocation.split())
    assert (parsed.service, parsed.commit, parsed.digest, parsed.execute, parsed.no_pin) == ("qcai-frontend", OTHER_COMMIT, target_digest, True, True)
    assert (parsed.allow_unbound_provenance, parsed.owner_exception) == (False, None)
    plan_only = [argument for argument in invocation.split() if argument != "--execute"]
    reads: list = []
    _provenance_seam(monkeypatch, _provenance(commit=OTHER_COMMIT, digest=target_digest, image=frontend), reads=reads)
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    assert deploy.main(plan_only) == 0
    assert reads == [(frontend, target_digest, deploy.DEFAULT_PROJECT)]
    out = capsys.readouterr().out
    assert '"binding": "bound"' in out and "commit binding unverified" not in out
    # Control: without the flags an archive-built image of the same digest is refused (exit 3), so leaving them out
    # admits nothing the gate would not bind.
    _provenance_seam(monkeypatch, _provenance(uri=ARCHIVE_URI, commit=OTHER_COMMIT, digest=target_digest, image=frontend))
    assert deploy.main(plan_only) == 3
    # Every other target keeps both flags.
    for fields in ({"verification": "fields_verified", "binding": "unbound_owner_exception", "owner_exception": "P2-12-D-32"},
                   {"verification": "fields_verified", "binding": "bound", "owner_exception": "P2-12-D-32"},
                   {"verification": "refused", "binding": "bound"}, {"binding": "bound"}, {}):
        step, why = step_one(version_3(**fields))
        assert step.endswith(flags + mark), (fields, step)
        assert "the exception is never a pass" in why, fields
    before_11e = _release(OTHER_COMMIT, target_digest, "qcai-frontend-00051-def")
    before_11e["services"][0].update(verification="fields_verified", binding="bound")
    step, _ = step_one(before_11e)
    assert step.endswith(flags + mark), step


# --- Review fixes after C13 (SC-11E-43, SC-11E-44, SC-11E-45) --------------------------------------------------------
# A record is a refused_attempt only when every result is refused, and a verified result for a digest nothing serves is
# refused (F4); the rollback plan names each refused_attempt record it skips (F4); an archive admitted under the owner
# exception is this project's Cloud Build source archive with its material digest (F5); a build runbook that does not
# name exactly one repository stops the run before any read (F6).


def _served(commit: str, digest: str, results: list[dict]) -> dict:
    """A version-3 qcai-api record serving `digest` at `commit`, its supply-chain fields from `results` (no read)."""
    entry = {"service": "qcai-api", "problems": [], "ready": {}, "traffic": [
        {"revision": f"qcai-api-{digest[7:12]}", "percent": 100, "latest_revision": False, "tag": None,
         "image_digest": f"{IMAGE}@{digest}", "created_utc": None}]}
    base = {"record_version": record.RECORD_VERSION, "recorded_utc": "2026-12-02T00:00:00Z", "commit": commit,
            "project": deploy.DEFAULT_PROJECT, "region": deploy.DEFAULT_REGION, "backup_id": "1", "services": [entry],
            "problems": [], "ok": True}
    return record.add_supply_chain(base, results, {"qcai-api": SBOM_DIGEST}, SBOM_CI_RUN)


def test_a_record_is_a_refused_attempt_only_when_every_result_is_refused():
    digests = ["sha256:" + digit * 64 for digit in "abc"]
    commits = [digit * 40 for digit in "123"]
    # The repro: release 2 serves digest b, and the operator passes the verified result of release 1's digest a.
    mistaken = _served(commits[1], digests[1], [_bound_result(digests[0], commits[1])])
    assert mistaken["kind"] == "deployment" and mistaken["ok"] is False
    assert (f"provenance result for {digests[0]} is fields_verified, but no recorded service serves that digest "
            "(only a refused result records an attempt)") in mistaken["problems"]
    # A refused result alone, for a digest that does not serve, is a refused_attempt; a refused and a verified one for
    # digests that do not serve are not.
    refusal = deploy.provenance_result(digests[2], commits[1], None, None)
    attempt = _served(commits[0], digests[0], [refusal])
    assert (attempt["kind"], attempt["attempts"]) == ("refused_attempt", [refusal])
    mixed = _served(commits[0], digests[0], [refusal, _bound_result(digests[1], commits[0])])
    assert mixed["kind"] == "deployment" and mixed["ok"] is False
    # The rollback from release 3 now targets release 2, the true previous release.
    rollback = _load_rollback()
    records = [("r1.json", _served(commits[0], digests[0], [_bound_result(digests[0], commits[0])])), ("r2.json", mistaken),
               ("r3.json", _served(commits[2], digests[2], [_bound_result(digests[2], commits[2])]))]
    name, target = rollback.previous_record(records, "qcai-api")
    assert name == "r2.json" and rollback.serving_digest(target, "qcai-api") == f"{IMAGE}@{digests[1]}"


def test_record_refuses_a_verified_result_for_a_digest_no_service_serves(monkeypatch, tmp_path, capsys):
    # A tagged revision at 0% has no digest in the record; it serves nothing, so what the service serves is still known.
    routes = [*_service(latest=False)["status"]["traffic"], {"percent": 0, "revisionName": "qcai-api-00038-def", "tag": "c-27ff1da105ed"}]
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False, routes=routes))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"status": "ok", "commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)
    for number, results in enumerate(([_bound_result(digest=OTHER_DIGEST)], [_bound_result(), _bound_result(digest=OTHER_DIGEST)])):
        directory = tmp_path / str(number)
        arguments = ["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                     *_supply_chain_arguments(directory / "in", results), "--write", str(directory / "records")]
        with pytest.raises(SystemExit) as stopped:
            record.main(arguments)
        assert stopped.value.code == 2 and not (directory / "records").exists()
        assert f"names {OTHER_DIGEST} (fields_verified), which no recorded service serves" in capsys.readouterr().err


def test_rollback_plan_names_each_refused_attempt_it_skips():
    rollback = _load_rollback()
    digests = ["sha256:" + digit * 64 for digit in "abc"]
    refusal = _release(OTHER_COMMIT, digests[1], "qcai-frontend-00051-def", record_version=3, kind="refused_attempt",
                       attempts=[deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)])
    release = ("2026-11-17T000000Z.json", _release(OTHER_COMMIT, digests[1], "qcai-frontend-00051-def", record_version=3, kind="deployment"))
    latest = ("2026-11-18T000000Z.json", _release(COMMIT, digests[2], "qcai-frontend-00052-ghi"))
    records = [("2026-11-16T000000Z.json", _release("1" * 40, digests[0], "qcai-frontend-00050-abc")), release,
               ("2026-11-17T120000Z.json", refusal), ("2026-11-17T130000Z.json", refusal), latest]
    lines = rollback.plan(records, "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    assert "target 2026-11-17T000000Z.json" in lines[0]
    assert ("  skipped refused_attempt record(s): 2026-11-17T120000Z.json, 2026-11-17T130000Z.json (each records a refusal, "
            "not a release)") in lines
    lines = rollback.plan(records[:2] + [latest], "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    assert not [line for line in lines if "skipped" in line]


def test_an_archive_exception_binds_this_project_s_build_source_archive(monkeypatch, tmp_path, capsys):
    project = deploy.DEFAULT_PROJECT
    assert ARCHIVE_URI.startswith(f"gs://{project}_cloudbuild/source/")
    for uri in (ARCHIVE_URI, f"https://storage.googleapis.com/{project}_cloudbuild/source/1764000000.123-abc.tgz"):
        result = deploy.provenance_result(DIGEST, COMMIT, _provenance(uri=uri), "FREEZE-R7")
        assert (result["verification"], result["binding"]) == ("fields_verified", "unbound_owner_exception"), uri
        assert result["source"] == {"kind": "archive", "uri": uri, "branch": None, "commit": None, "digest": {"sha256": "1" * 64}}
    # The repro (another bucket), another project's bucket, a path outside source/ and a lookalike bucket are refused.
    for uri in ("gs://some-other-project-bucket/anything.tgz", "gs://other-project_cloudbuild/source/x.tgz",
                f"gs://{project}_cloudbuild/other/x.tgz", f"gs://{project}_cloudbuild-x/source/x.tgz",
                "https://storage.googleapis.com/some-bucket/source/x.tgz"):
        result = deploy.provenance_result(DIGEST, COMMIT, _provenance(uri=uri), "FREEZE-R7")
        assert (result["verification"], result["refusal_reason"], result["binding"]) == ("refused", "archive_source", None), uri
    # An archive whose material digest is empty, or holds no hex value, names no exact archive: an unknown shape.
    for digest in ({}, {"sha256": ""}, {"md5": 5}, {"sha256": "not hex"}):
        document = _provenance(uri=ARCHIVE_URI)
        document["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]["slsaProvenance"]["materials"][0]["digest"] = digest
        result = deploy.provenance_result(DIGEST, COMMIT, document, "FREEZE-R7")
        assert (result["verification"], result["refusal_reason"]) == ("refused", "unknown_shape"), digest
    # main binds the bucket of its --project.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    flags = ["--allow-unbound-provenance", "--owner-exception", "FREEZE-R7"]
    _provenance_seam(monkeypatch, _provenance(uri="gs://qcai-other_cloudbuild/source/x.tgz", image=IMAGE.replace("naylinnaung", "qcai-other")))
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--project", "qcai-other", *flags]) == 0
    _provenance_seam(monkeypatch, _provenance(uri="gs://qcai-other_cloudbuild/source/x.tgz"))
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, *flags]) == 3
    capsys.readouterr()


def test_a_build_runbook_without_one_repository_stops_before_any_read(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    monkeypatch.setattr(deploy, "read_provenance", lambda *arguments: pytest.fail("the provenance must not be read"))
    monkeypatch.setattr(deploy, "resolve_digest", lambda *arguments: pytest.fail("the digest must not be resolved"))
    two = f"git clone {REPOSITORY}.git build-src\ngit clone https://github.com/a/b.git build-src\n"
    for number, text in enumerate(("no clone line\n", two, None)):
        fake = tmp_path / f"runbook{number}.md"
        if text is not None:
            fake.write_text(text, encoding="utf-8")
        monkeypatch.setattr(deploy, "BUILD_RUNBOOK", fake)
        for extra in ([], ["--digest", DIGEST]):
            with pytest.raises(SystemExit) as stopped:
                deploy.main(["--service", "qcai-api", "--commit", COMMIT, *extra])
            assert stopped.value.code == 2
            assert "the provenance gate cannot run" in capsys.readouterr().err


# --- The Codex review of slice 11-E (SC-11E-49 to SC-11E-53) ----------------------------------------------------------
# The provenance gate reads Google's two documented statement formats and refuses statements that contradict each other or
# the image (M1); the rollback plan and the printed record commands keep the selected project and region (M2); every refused
# attempt is recorded whatever the traffic snapshot shows (M3); the rollback starts from the newest deployment with a known
# serving digest (M4); a record never overwrites another (M5).


def _verdict(document: dict, exception: str | None = None, digest: str = DIGEST) -> tuple:
    result = deploy.provenance_result(digest, COMMIT, document, exception, REPOSITORY, deploy.DEFAULT_PROJECT, IMAGE)
    assert record.provenance_result_problems(result) == [], result
    assert (deploy.refusal_detail(digest, COMMIT, document, exception, REPOSITORY, deploy.DEFAULT_PROJECT, IMAGE) is None) == (
        result["verification"] == "fields_verified")
    return result["verification"], result["refusal_reason"], result["binding"]


BOUND = ("fields_verified", None, "bound")


def _v1(document: dict) -> dict:
    return document["provenance_summary"]["provenance"][-1]["build"]["inTotoSlsaProvenanceV1"]


def _v01(document: dict) -> dict:
    return document["provenance_summary"]["provenance"][0]["build"]["intotoStatement"]


def test_the_gate_reads_the_documented_v1_statement(monkeypatch, capsys):
    assert deploy.CLOUD_BUILD_BUILDER_ID_V1 == "https://cloudbuild.googleapis.com/GoogleHostedWorker"
    assert _verdict(_provenance_v1()) == BOUND
    result = deploy.provenance_result(DIGEST, COMMIT, _provenance_v1(), None)
    assert (result["builder"], result["source"]) == (deploy.CLOUD_BUILD_BUILDER_ID_V1, {
        "kind": "git", "uri": f"git+{REPOSITORY}@refs/heads/main", "branch": "main", "commit": COMMIT})
    # The archive form admits nothing without the owner exception, and then only this project's archive with a digest.
    archive = _provenance_v1(uri=ARCHIVE_URI)
    assert _verdict(archive) == ("refused", "archive_source", None)
    assert _verdict(archive, "FREEZE-R7") == ("fields_verified", None, "unbound_owner_exception")
    assert _verdict(_provenance_v1(uri="gs://other_cloudbuild/source/x.tgz"), "FREEZE-R7") == ("refused", "archive_source", None)
    empty = _provenance_v1(uri=ARCHIVE_URI)
    _v1(empty)["predicate"]["buildDefinition"]["resolvedDependencies"][0]["digest"] = {}
    assert _verdict(empty, "FREEZE-R7") == ("refused", "unknown_shape", None)
    # An archive whose build configuration came from a repository says two things about its source.
    configured = _provenance_v1(uri=ARCHIVE_URI)
    _v1(configured)["predicate"]["buildDefinition"]["externalParameters"]["buildConfigSource"] = {
        "path": "x.yaml", "ref": "refs/heads/main", "repository": f"git+{REPOSITORY}"}
    assert _verdict(configured, "FREEZE-R7") == ("refused", "unknown_shape", None)
    # main passes the gate with it, and a refusal says why on its own line.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    _provenance_seam(monkeypatch, _provenance_v1())
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST]) == 0
    capsys.readouterr()
    _provenance_seam(monkeypatch, _provenance_v1(image=IMAGE.replace("qcai-api", "qcai-frontend")))
    assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST]) == 3
    assert "why: an entry is not the build record of this image digest" in capsys.readouterr().err.splitlines()


def _set(document: dict, path: str, value) -> dict:
    """A copy of a v1 document with one field of its statement set (or deleted: value is ...)."""
    copy = json.loads(json.dumps(document))
    node = _v1(copy)
    keys = [int(key) if key.isdigit() else key for key in path.split("/")]
    for key in keys[:-1]:
        node = node[key]
    if value is ...:
        del node[keys[-1]]
    else:
        node[keys[-1]] = value
    return copy


_DEFINITION = "predicate/buildDefinition"
_SYSTEM = f"{_DEFINITION}/internalParameters/systemSubstitutions"
_INVOCATION = "predicate/runDetails/metadata/invocationId"


@pytest.mark.parametrize("path, value, reason", [
    ("predicate/runDetails/builder/id", "https://example.org/builder", "wrong_builder"),
    # The v0.1 builder id is not the one documented for v1.
    ("predicate/runDetails/builder/id", deploy.CLOUD_BUILD_BUILDER_ID, "wrong_builder"),
    ("predicate/runDetails/builder", ..., "unknown_shape"),
    ("_type", "https://in-toto.io/Statement/v0.1", "unknown_shape"),
    ("predicateType", "https://slsa.dev/provenance/v0.1", "unknown_shape"),
    (f"{_DEFINITION}/buildType", "https://example.org/type", "unknown_shape"),
    ("subject", ..., "unknown_shape"), ("subject", [], "unknown_shape"),
    ("subject/0/digest", {"sha256": "f" * 64}, "unknown_shape"), ("subject/1/digest", {}, "unknown_shape"),
    ("subject/1/name", f"https://{IMAGE}-other", "unknown_shape"), ("subject/0/name", f"https://{IMAGE}@sha256:{'f' * 64}", "unknown_shape"),
    ("subject/0/name", f"https://{IMAGE.replace('qcai-api', 'qcai-frontend')}", "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies", [], "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/0/digest", {"gitCommit": OTHER_COMMIT}, "wrong_commit"),
    (f"{_DEFINITION}/resolvedDependencies/0/digest", {"sha1": COMMIT}, "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/0/digest", {"gitCommit": COMMIT, "sha1": OTHER_COMMIT}, "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/0/uri", "git+https://github.com/someone-else/x@refs/heads/main", "wrong_repository"),
    (f"{_DEFINITION}/resolvedDependencies/0/uri", f"git+{REPOSITORY}@refs/heads/release", "wrong_branch"),
    (f"{_DEFINITION}/resolvedDependencies/0/uri", f"git+{REPOSITORY}@refs/tags/main", "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/0/uri", f"git+{REPOSITORY}", "unknown_shape"),
    # A second source, and a step image that is not pinned to the digest it states.
    (f"{_DEFINITION}/resolvedDependencies/1", {"uri": "git+https://github.com/someone-else/x@refs/heads/main", "digest": {"gitCommit": COMMIT}}, "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/1", {"uri": ARCHIVE_URI, "digest": {"sha256": "1" * 64}}, "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/1/digest", {"sha256": "f" * 64}, "unknown_shape"),
    (f"{_DEFINITION}/resolvedDependencies/1/uri", "gcr.io/cloud-builders/docker:latest", "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/buildConfigSource", ..., "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/buildConfigSource/repository", "git+https://github.com/someone-else/x", "wrong_repository"),
    (f"{_DEFINITION}/externalParameters/buildConfigSource/ref", "refs/heads/release", "wrong_branch"),
    (f"{_DEFINITION}/externalParameters/substitutions", {"_GIT_SHA": OTHER_COMMIT}, "wrong_commit"),
    (f"{_DEFINITION}/internalParameters/systemSubstitutions/BRANCH_NAME", ..., "unknown_shape"),
    (f"{_DEFINITION}/internalParameters/systemSubstitutions/BRANCH_NAME", "release", "wrong_branch"),
    (f"{_DEFINITION}/internalParameters/systemSubstitutions/REF_NAME", "release", "wrong_branch"),
    (f"{_DEFINITION}/internalParameters/systemSubstitutions/COMMIT_SHA", OTHER_COMMIT, "wrong_commit"),
    (f"{_DEFINITION}/internalParameters/systemSubstitutions/REVISION_ID", OTHER_COMMIT, "wrong_commit"),
    (f"{_DEFINITION}/internalParameters/systemSubstitutions/BUILD_ID", "another-build", "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/buildConfigSource/repository", REPOSITORY, "unknown_shape"),
    ("subject/1/name", f"https://{IMAGE}:", "unknown_shape"), ("subject/1/name", f"https://{IMAGE}:a/b", "unknown_shape"),
    # Evidence beside the source that contradicts it: the repository, the commit, a tag build, the build's project.
    (f"{_SYSTEM}/REPO_FULL_NAME", "evil/other", "wrong_repository"), (f"{_SYSTEM}/REPO_FULL_NAME", None, "wrong_repository"),
    (f"{_SYSTEM}/REPO_NAME", "other", "wrong_repository"), (f"{_SYSTEM}/REPO_NAME", "", "wrong_repository"),
    (f"{_SYSTEM}/SHORT_SHA", "deadbee", "wrong_commit"), (f"{_SYSTEM}/SHORT_SHA", "", "wrong_commit"),
    (f"{_SYSTEM}/SHORT_SHA", COMMIT[:6], "wrong_commit"), (f"{_SYSTEM}/SHORT_SHA", 7, "wrong_commit"),
    (f"{_SYSTEM}/TAG_NAME", "v9", "wrong_branch"), (f"{_SYSTEM}/PROJECT_ID", "evil", "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/substitutions", {"TAG_NAME": "v9"}, "wrong_branch"),
    (f"{_DEFINITION}/internalParameters/triggerUri", "projects/evil/locations/global/triggers/x", "unknown_shape"),
    (f"{_DEFINITION}/internalParameters/triggerUri", "projects/2/locations/global/triggers/x", "unknown_shape"),
    (f"{_DEFINITION}/internalParameters/triggerUri", ["x"], "unknown_shape"),
    (_INVOCATION, f"https://cloudbuild.googleapis.com/v1/projects/evil/locations/global/builds/{BUILD_ID}", "unknown_shape"),
    (_INVOCATION, f"https://cloudbuild.googleapis.com/v1/projects/2/locations/global/builds/{BUILD_ID}", "unknown_shape"),
    (_INVOCATION, f"https://example.org/projects/{deploy.DEFAULT_PROJECT}/builds/{BUILD_ID}", "unknown_shape"),
    (_INVOCATION, f"projects/{deploy.DEFAULT_PROJECT}/builds/{BUILD_ID}/steps/1", "unknown_shape"),
    (_INVOCATION, "", "unknown_shape"), (_INVOCATION, [BUILD_ID], "unknown_shape"),
])
def test_the_gate_refuses_a_v1_statement_that_differs(path, value, reason):
    document = _set(_provenance_v1(), path, value)
    # Alone, beside a verified v0.1 statement, and with the owner exception, which lifts none of these.
    for candidate in (document, _document(_provenance(), document)):
        for exception in (None, "FREEZE-R7"):
            assert _verdict(candidate, exception) == ("refused", reason, None)


def test_the_gate_binds_a_repository_connected_trigger_build():
    # P2-12-D-37; DI-170: the first real document (build 352c86e2, 2026-12-03) of a trigger build on the GitHub connection
    # holds a v0.1 statement the gate already verified and a v1 statement in the trigger shape (`_provenance_trigger`).
    # Both, and the v1 statement alone, bind main@commit; the owner exception changes nothing for a git source.
    document = _provenance_trigger()
    v1_only = _document({"provenance_summary": {"provenance": document["provenance_summary"]["provenance"][1:]}})
    for candidate in (document, v1_only):
        for exception in (None, "FREEZE-R7"):
            assert _verdict(candidate, exception) == BOUND
    result = deploy.provenance_result(DIGEST, COMMIT, v1_only, None, REPOSITORY, deploy.DEFAULT_PROJECT, IMAGE)
    assert result["source"] == {"kind": "git", "uri": f"git+{REPOSITORY}.git", "branch": "main", "commit": COMMIT}
    # The configuration path is the image's own service's: the frontend image binds with the frontend config, and an API
    # image whose trigger read the frontend config is refused.
    assert _verdict(_set(document, f"{_SYSTEM}/TRIGGER_BUILD_CONFIG_PATH", "infra/cloudbuild/frontend-image.yaml")) == (
        "refused", "unknown_shape", None)
    front_image = IMAGE.replace("qcai-api", "qcai-frontend")

    def front_verdict(document):
        result = deploy.provenance_result(DIGEST, COMMIT, document, None, REPOSITORY, deploy.DEFAULT_PROJECT, front_image)
        return result["verification"], result["refusal_reason"], result["binding"]

    front = _provenance_trigger(image=front_image)
    assert front_verdict(front) == BOUND
    # Each service's image with the other service's configuration path or trigger name, in either statement, is refused.
    for image, check in ((IMAGE, _verdict), (front_image, front_verdict)):
        other = "qcai-frontend" if image == IMAGE else "qcai-api"
        for key, value in (("TRIGGER_BUILD_CONFIG_PATH", deploy.TRIGGER_BUILD_CONFIG_PATHS[other]), ("TRIGGER_NAME", deploy.TRIGGER_NAMES[other])):
            v1_wrong = _set(_provenance_trigger(image=image), f"{_SYSTEM}/{key}", value)
            assert check(v1_wrong) == ("refused", "unknown_shape", None), (image, key)
            v01_wrong = _provenance_trigger(image=image)
            _v01(v01_wrong)["slsaProvenance"]["recipe"]["arguments"]["substitutions"][key] = value
            assert check(v01_wrong) == ("refused", "unknown_shape", None), (image, key, "v0.1")


def test_a_malformed_trigger_field_is_a_recorded_refusal_not_a_crash(monkeypatch, tmp_path, capsys):
    # Codex review of 023075a: a list-valued TRIGGER_BUILD_CONFIG_PATH raised TypeError; it is a refusal like any other,
    # exit 3 with the refusal saved for deployment_record.py.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    for value in (["infra/cloudbuild/api-image.yaml"], {"path": "x"}, 7):
        _provenance_seam(monkeypatch, _set(_provenance_trigger(), f"{_SYSTEM}/TRIGGER_BUILD_CONFIG_PATH", value))
        out = tmp_path / "refusal.json"
        assert deploy.main(["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--provenance-out", str(out)]) == 3
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert (saved["verification"], saved["refusal_reason"], saved["binding"]) == ("refused", "unknown_shape", None)
        assert record.provenance_result_problems(saved) == []
        capsys.readouterr()


_TRIGGER_GIT = f"{_DEFINITION}/resolvedDependencies/0"


@pytest.mark.parametrize(("path", "value", "reason"), [
    # The branch, the commit and the repository the trigger build states.
    (f"{_SYSTEM}/BRANCH_NAME", "release", "wrong_branch"), (f"{_SYSTEM}/BRANCH_NAME", ..., "unknown_shape"),
    (f"{_SYSTEM}/REF_NAME", "release", "wrong_branch"),
    (f"{_SYSTEM}/COMMIT_SHA", OTHER_COMMIT, "unknown_shape"), (f"{_SYSTEM}/COMMIT_SHA", ..., "unknown_shape"),
    (f"{_TRIGGER_GIT}/digest", {"gitCommit": OTHER_COMMIT}, "unknown_shape"),
    (f"{_TRIGGER_GIT}/digest", {"gitCommit": COMMIT, "sha1": COMMIT}, "unknown_shape"),
    (f"{_TRIGGER_GIT}/uri", "git+https://github.com/evil/qcai-studio.git", "wrong_repository"),
    (f"{_TRIGGER_GIT}/uri", f"git+{REPOSITORY}.git@refs/heads/main", "unknown_shape"),
    # Where the build configuration came from: only the two image configs, read by a trigger of this project.
    (f"{_SYSTEM}/TRIGGER_BUILD_CONFIG_PATH", "cloudbuild.yaml", "unknown_shape"),
    (f"{_SYSTEM}/TRIGGER_BUILD_CONFIG_PATH", ..., "unknown_shape"),
    (f"{_SYSTEM}/TRIGGER_BUILD_CONFIG_PATH", ["infra/cloudbuild/api-image.yaml"], "unknown_shape"),
    (f"{_SYSTEM}/TRIGGER_BUILD_CONFIG_PATH", {"path": "infra/cloudbuild/api-image.yaml"}, "unknown_shape"),
    (f"{_SYSTEM}/TRIGGER_NAME", "qcai-frontend-image-main", "unknown_shape"), (f"{_SYSTEM}/TRIGGER_NAME", ["x"], "unknown_shape"),
    (f"{_DEFINITION}/internalParameters/triggerUri", ..., "unknown_shape"),
    (f"{_DEFINITION}/internalParameters/triggerUri", "projects/evil/locations/us-central1/triggers/x", "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/buildConfigSource", {"path": "x.yaml", "ref": "refs/heads/main",
                                                             "repository": f"git+{REPOSITORY}"}, "unknown_shape"),
    # The trigger's declared substitutions are exactly the one this repository's triggers declare.
    (f"{_DEFINITION}/externalParameters/substitutions", {"_GIT_SHA": COMMIT}, "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/substitutions", {"_GIT_SHA": "$COMMIT_SHA", "_EXTRA": "1"}, "unknown_shape"),
    (f"{_DEFINITION}/externalParameters/substitutions", {}, "unknown_shape"),
    (f"{_DEFINITION}/externalParameters", ..., "unknown_shape"),
])
def test_the_gate_refuses_a_trigger_build_that_differs(path, value, reason):
    document = _set(_provenance_trigger(), path, value)
    v1_only = _document({"provenance_summary": {"provenance": document["provenance_summary"]["provenance"][1:]}})
    for candidate in (document, v1_only):
        for exception in (None, "FREEZE-R7"):
            assert _verdict(candidate, exception) == ("refused", reason, None)


def test_the_gate_accepts_the_documented_evidence_beside_the_source():
    owner, name = REPOSITORY.rsplit("/", 2)[1:]
    document = _provenance_v1()
    registry, project, repository = IMAGE.split("/")[:3]
    document["image_summary"] = {"digest": DIGEST, "fully_qualified_digest": f"{IMAGE}@{DIGEST}", "registry": registry,
                                 "repository": repository, "slsa_build_level": 0}
    for path, value in ((f"{_SYSTEM}/REPO_FULL_NAME", f"{owner}/{name}"), (f"{_SYSTEM}/REPO_NAME", name), (f"{_SYSTEM}/TAG_NAME", ""),
                        (f"{_SYSTEM}/SHORT_SHA", COMMIT[:7]), (f"{_SYSTEM}/PROJECT_ID", project),
                        (f"{_DEFINITION}/internalParameters/triggerUri", "projects/1/locations/global/triggers/x")):
        document = _set(document, path, value)
    assert _verdict(document) == BOUND
    # A project number equals the one the statement names; with none named it has nothing to be compared with.
    numbered = _set(document, _INVOCATION, f"https://cloudbuild.googleapis.com/v1/projects/1/locations/global/builds/{BUILD_ID}")
    assert _verdict(numbered) == BOUND
    assert _verdict(_set(numbered, f"{_SYSTEM}/PROJECT_NUMBER", 1)) == BOUND
    assert _verdict(_set(numbered, f"{_SYSTEM}/PROJECT_NUMBER", ...)) == BOUND
    assert _verdict(_document(_provenance(), numbered)) == BOUND


@pytest.mark.parametrize("summary", [
    None, [], [{"digest": DIGEST}], "x", {"digest": None}, {"digest": OTHER_DIGEST},
    {"digest": DIGEST, "fully_qualified_digest": f"us-central1-docker.pkg.dev/evil/x/y@sha256:{'f' * 64}"},
    {"digest": DIGEST, "fully_qualified_digest": f"{IMAGE}@sha256:{'f' * 64}"},
    {"digest": DIGEST, "fully_qualified_digest": f"{IMAGE.replace('qcai-api', 'qcai-frontend')}@{DIGEST}"},
    {"digest": DIGEST, "fully_qualified_digest": None}, {"digest": DIGEST, "registry": "gcr.io"}, {"digest": DIGEST, "repository": "other"},
])
def test_the_gate_refuses_an_image_summary_of_another_image(summary):
    for document in (_provenance(), _provenance_v1(), _document(_provenance(), _provenance_v1())):
        document["image_summary"] = summary
        for exception in (None, "FREEZE-R7"):
            assert _verdict(document, exception) == ("refused", "unknown_shape", None)


def test_subjects_of_both_services_are_refused_without_an_image():
    frontend = IMAGE.replace("qcai-api", "qcai-frontend")
    for make, statement in ((_provenance, _v01), (_provenance_v1, _v1)):
        for image, expected in ((IMAGE, "fields_verified"), (frontend, "fields_verified"), (None, "refused")):
            document = make(image=image or IMAGE)
            if image is None:
                statement(document)["subject"][1]["name"] = f"https://{frontend}"
            verdict = deploy.verify_provenance(document, COMMIT, False, REPOSITORY, digest=DIGEST)
            assert (verdict["verification"], verdict["refusal_reason"]) == (expected, None if image else "unknown_shape")


def test_the_gate_checks_the_v0_1_evidence_beside_the_source():
    for key, value, reason in (("REPO_FULL_NAME", "evil/other", "wrong_repository"), ("REPO_NAME", "other", "wrong_repository"),
                               ("SHORT_SHA", "deadbee", "wrong_commit"), ("TAG_NAME", "v9", "wrong_branch"), ("PROJECT_ID", "evil", "unknown_shape")):
        for uri, exception in ((None, None), (ARCHIVE_URI, "FREEZE-R7")):
            document = _provenance(uri=uri)
            _v01(document)["slsaProvenance"]["recipe"]["arguments"]["substitutions"][key] = value
            assert _verdict(document, exception) == ("refused", reason, None), key
    for build_id in ("projects/evil/locations/global/builds/x", "", 7):
        document = _provenance()
        _v01(document)["slsaProvenance"]["metadata"]["buildInvocationId"] = build_id
        assert _verdict(document) == ("refused", "unknown_shape", None), build_id
    # The build id in the long form, in this project, is the same build as the v1 statement's.
    document = _document(_provenance(), _provenance_v1())
    _v01(document)["slsaProvenance"]["metadata"]["buildInvocationId"] = f"projects/{deploy.DEFAULT_PROJECT}/builds/{BUILD_ID}"
    assert _verdict(document) == BOUND


def test_the_gate_checks_the_v0_1_subject_and_substitutions():
    for field, value, reason in (("subject", None, "unknown_shape"), ("subject", [], "unknown_shape"),
                                 ("subject", _subjects(OTHER_DIGEST, IMAGE, "x"), "unknown_shape"),
                                 ("subject", _subjects(DIGEST, IMAGE + "-other", "x"), "unknown_shape"),
                                 ("subject", "all", "unknown_shape"), ("predicateType", None, "unknown_shape"),
                                 ("predicateType", "https://slsa.dev/provenance/v1", "unknown_shape")):
        document = _provenance()
        _v01(document)[field] = value
        assert _verdict(document) == ("refused", reason, None), (field, value)
    for uri, exception in ((None, None), (ARCHIVE_URI, "FREEZE-R7")):
        document = _provenance(uri=uri)
        _v01(document)["slsaProvenance"]["recipe"]["arguments"]["substitutions"]["_GIT_SHA"] = OTHER_COMMIT
        assert _verdict(document, exception) == ("refused", "wrong_commit", None)
    # v0.1 writes a digest in base64: the same bytes are the same digest, other bytes are not.
    import base64

    for digest, expected in ((DIGEST, BOUND), (OTHER_DIGEST, ("refused", "unknown_shape", None))):
        document = _provenance()
        encoded = base64.b64encode(bytes.fromhex(digest.removeprefix("sha256:"))).decode("ascii")
        _v01(document)["subject"] = [{"name": f"https://{IMAGE}", "digest": {"sha256": encoded}}]
        assert _verdict(document) == expected
    # Another digest than the one asked for, anywhere in the document; and no digest to compare with verifies nothing.
    assert _verdict(_provenance(), digest=OTHER_DIGEST)[:2] == ("refused", "unknown_shape")
    document = _provenance()
    document["image_summary"]["digest"] = OTHER_DIGEST
    assert _verdict(document)[:2] == ("refused", "unknown_shape")
    del document["image_summary"]
    for nothing in (None, "", "latest", DIGEST.removeprefix("sha256:")):
        verdict = deploy.verify_provenance(document, COMMIT, False, REPOSITORY, digest=nothing)
        assert (verdict["verification"], verdict["refusal_reason"]) == ("refused", "unknown_shape"), nothing
    assert _verdict(document) == BOUND


def test_the_gate_reads_both_formats_of_one_build():
    dual, reverse = _document(_provenance(), _provenance_v1()), _document(_provenance_v1(), _provenance())
    for document in (dual, reverse):
        assert _verdict(document) == BOUND
        # The v1 statement's builder and source are the ones the result names, in either order.
        assert deploy.provenance_result(DIGEST, COMMIT, document, None)["builder"] == deploy.CLOUD_BUILD_BUILDER_ID_V1
    archives = _document(_provenance(uri=ARCHIVE_URI), _provenance_v1(uri=ARCHIVE_URI))
    assert _verdict(archives) == ("refused", "archive_source", None)
    assert _verdict(archives, "FREEZE-R7") == ("fields_verified", None, "unbound_owner_exception")
    # The same archive under its other URI form; the same digest in base64.
    other_form = ARCHIVE_URI.replace("gs://", "https://storage.googleapis.com/")
    assert _verdict(_document(_provenance(uri=other_form), _provenance_v1(uri=ARCHIVE_URI)), "FREEZE-R7")[2] == "unbound_owner_exception"


def test_the_gate_refuses_contradictory_or_repeated_statements():
    v01, v1 = _provenance(), _provenance_v1()
    both_in_one = _document(v1)
    both_in_one["provenance_summary"]["provenance"][0]["build"]["intotoStatement"] = _v01(_document(v01))
    other_archive = ARCHIVE_URI.replace("123-abc", "456-def")
    for document in (
        _document(v01, v01), _document(v1, v1), _document(v01, v1, v1), both_in_one,
        {"provenance_summary": {"provenance": [*v1["provenance_summary"]["provenance"], {"kind": "BUILD", "build": {}}]}},
        {"provenance_summary": {"provenance": [*v1["provenance_summary"]["provenance"], "x"]}},
        # One format names the repository and the other an uploaded archive, in either direction.
        _document(_provenance(uri=ARCHIVE_URI), v1), _document(v01, _provenance_v1(uri=ARCHIVE_URI)),
        # Two archives.
        _document(_provenance(uri=ARCHIVE_URI), _provenance_v1(uri=other_archive)),
    ):
        assert _verdict(document, "FREEZE-R7") == ("refused", "unknown_shape", None)
        assert _verdict(document)[0] == "refused"
    # Two builds, or a build one of them does not name.
    for build_id in ("another-build", "", None):
        document = _document(_provenance(), _provenance_v1())
        _v01(document)["slsaProvenance"]["metadata"]["buildInvocationId"] = build_id
        assert _verdict(document) == ("refused", "unknown_shape", None), build_id
    neither = _document(_provenance(), _provenance_v1())
    del _v01(neither)["slsaProvenance"]["metadata"], _v1(neither)["predicate"]["runDetails"]["metadata"]
    assert _verdict(neither) == ("refused", "unknown_shape", None)
    # The same archive with digests that differ, or that share no algorithm.
    for digest in ({"sha256": "2" * 64}, {"md5": "2" * 32}):
        document = _document(_provenance(uri=ARCHIVE_URI), _provenance_v1(uri=ARCHIVE_URI))
        _v01(document)["slsaProvenance"]["materials"][0]["digest"] = digest
        assert _verdict(document, "FREEZE-R7") == ("refused", "unknown_shape", None), digest
    # A refused statement is never outvoted, and the reason no exception lifts is the one reported.
    assert _verdict(_document(_provenance(commit=OTHER_COMMIT), v1)) == ("refused", "wrong_commit", None)
    assert _verdict(_document(_provenance(uri=ARCHIVE_URI), _provenance_v1(commit=OTHER_COMMIT))) == ("refused", "wrong_commit", None)
    # The record of another image, or of another kind.
    for key, value in (("resourceUri", f"https://{IMAGE}@{OTHER_DIGEST}"), ("kind", "ATTESTATION")):
        document = _document(_provenance_v1())
        document["provenance_summary"]["provenance"][0][key] = value
        assert _verdict(document) == ("refused", "unknown_shape", None)


def test_the_rollback_plan_keeps_the_selected_project_and_region(monkeypatch, capsys):
    rollback = _load_rollback()
    project, region = "qcai-other", "europe-west1"
    image = IMAGE.replace("naylinnaung", project)
    target_digest = "sha256:" + "b" * 64

    def release(commit: str, digest: str, revision: str) -> dict:
        return {"record_version": 2, "commit": commit, "project": project, "region": region,
                "ok": True, "services": [{"service": "qcai-api", "ready": {}, "traffic": [
            {"revision": revision, "percent": 100, "image_digest": f"{image}@{digest}"}]}]}

    records = [("1.json", release(OTHER_COMMIT, target_digest, "qcai-api-00001-abc")), ("2.json", release(COMMIT, DIGEST, "qcai-api-00002-def"))]
    lines = rollback.plan(records, "qcai-api", {"items": []}, [], project, region)
    commands = [line for line in lines if re.search(r"\b(?:gcloud run|python scripts/)", line)]
    # Step 0, the two commands for the startup probe, step 1 and the command it runs, both forms of step 2, and step 3: each names the selection, none the default.
    assert len(commands) == 8, commands
    for line in commands:
        assert f"--project {project} --region {region}" in line and "naylinnaung" not in line and "us-central1 " not in line, line
    (step1,) = [line for line in lines if line.startswith("1. ")]
    invocation = step1.removeprefix("1. python scripts/deploy_by_digest.py ").removesuffix(f"  {rollback.WRITE_MARK}")
    parsed = deploy.build_parser().parse_args(invocation.replace("<owner approval reference>", "FREEZE-R7").split())
    assert (parsed.project, parsed.region, parsed.commit, parsed.digest) == (project, region, OTHER_COMMIT, target_digest)
    (step3,) = [line for line in lines if line.startswith("3. ")]
    arguments = step3.removeprefix("3. python scripts/deployment_record.py ").split(" --provenance-result")[0].replace("<backup id>", "1").split()
    seen = {}

    def stop(commit, chosen_project, chosen_region, services, now, backup_id=None):
        seen.update(project=chosen_project, region=chosen_region)
        raise RuntimeError("stop")

    monkeypatch.setattr(record, "build_record", stop)
    with pytest.raises(RuntimeError, match="stop"):
        record.main(arguments)
    assert seen == {"project": project, "region": region}
    # The default selection is named too; an image outside the selected project's registry is refused, never planned.
    records = [(name, {**entry, "project": deploy.DEFAULT_PROJECT, "region": deploy.DEFAULT_REGION}) for name, entry in records]
    with pytest.raises(rollback.RollbackRefused, match="registry"):
        rollback.plan(records, "qcai-api", {"items": []}, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    # The deploy plan's record step and a refusal's record command keep a non-default selection as well.
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: pytest.fail(f"gcloud must not run: {arguments}"))
    base = ["--service", "qcai-api", "--commit", COMMIT, "--digest", DIGEST, "--project", project, "--region", region]
    _provenance_seam(monkeypatch, _provenance(image=image))
    assert deploy.main(base) == 0
    (step5,) = [line for line in capsys.readouterr().out.splitlines() if line.startswith("5. ")]
    assert f" --project {project} --region {region} --write deploy/records" in step5
    _provenance_seam(monkeypatch, None)
    assert deploy.main(base) == 3
    (instruction,) = [line for line in capsys.readouterr().err.splitlines() if line.startswith("Record the refusal")]
    assert instruction.endswith(f" --project {project} --region {region} --write deploy/records")


def test_a_refused_retry_of_the_serving_digest_is_a_recorded_attempt(monkeypatch, tmp_path):
    refused = deploy.provenance_result(DIGEST, COMMIT, None, None)
    code, saved = _record_run(monkeypatch, tmp_path, _supply_chain_arguments(tmp_path, [refused]))
    assert (code, saved["kind"], saved["attempts"]) == (1, "refused_attempt", [refused])
    # The service entry still states the refusal of the digest it serves.
    assert saved["services"][0]["problems"] == ["provenance refused (missing_provenance)"]
    # Beside a verified result of another service's serving digest, the record is a deployment that carries the attempt.
    mixed = _served(COMMIT, DIGEST, [refused, _bound_result(OTHER_DIGEST)])
    assert (mixed["kind"], mixed["attempts"][0]) == ("deployment", refused)


def test_a_refused_attempt_is_recorded_when_the_traffic_cannot_be_read(monkeypatch, tmp_path):
    import subprocess

    refused = deploy.provenance_result(DIGEST, COMMIT, None, None)
    arguments = ["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                 *_supply_chain_arguments(tmp_path, [refused]), "--write", str(tmp_path / "records")]
    monkeypatch.setattr(record, "fetch_health", lambda url: {"commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)

    def unreadable(name, project, region):
        raise subprocess.CalledProcessError(1, ["gcloud"])

    for service, revision in ((unreadable, None), (lambda name, project, region: _service(latest=False), unreadable)):
        directory = tmp_path / "records"
        monkeypatch.setattr(record, "describe_service", service)
        monkeypatch.setattr(record, "describe_revision", revision)
        assert record.main(arguments) == 1
    for path in sorted(directory.glob("*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert (saved["kind"], saved["attempts"], saved["ok"]) == ("refused_attempt", [refused], False)
        assert saved["services"][0]["problems"][0] == "traffic could not be read (CalledProcessError)"
        assert saved["services"][0]["traffic"] == []
    assert len(list(directory.glob("*.json"))) == 2


def _unread_run(monkeypatch, directory: Path, results: list[dict], service, revision=None) -> tuple[int, dict]:
    """deployment_record.main with `service` and `revision` as the two gcloud describes: (exit code, the one record)."""
    directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: service(name))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: revision(name) if revision else _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: {"commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: READY)
    code = record.main(["--commit", COMMIT, "--service", "qcai-api=https://api.qantumlearn.academy", "--backup-id", "1764000000000",
                        *_supply_chain_arguments(directory / "in", results), "--write", str(directory / "records")])
    (written,) = (directory / "records").glob("*.json")
    return code, json.loads(written.read_text(encoding="utf-8"))


def _raise(error: Exception):
    def call(name):
        raise error

    return call


def test_a_mixed_run_is_recorded_when_the_traffic_cannot_be_read(monkeypatch, tmp_path, capsys):
    from datetime import UTC, datetime
    import subprocess

    refused = deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)
    unread = _raise(subprocess.CalledProcessError(1, ["gcloud"]))
    # A serving revision without a digest leaves what serves unknown too.
    for number, (service, revision) in enumerate(((unread, None), (lambda name: _service(latest=False), lambda name: _revision(None)))):
        code, saved = _unread_run(monkeypatch, tmp_path / str(number), [_bound_result(), refused], service, revision)
        # The verified result is a failed check, the refused one an attempt; a record of a verified result is no refusal.
        assert (code, saved["ok"], saved["kind"], saved["attempts"]) == (1, False, "deployment", [refused])
        assert saved["problems"] == [f"provenance result for {DIGEST} is fields_verified, but what qcai-api serves is not known, "
                                     "so nothing shows that its digest serves"]
        assert saved["services"][0]["provenance"] is None
        assert "which no recorded service serves" not in capsys.readouterr().err
    # One service read and one not: the verified result may be the unread one's, and the read one's is still bound.
    monkeypatch.setattr(record, "describe_service", lambda name, project, region: _service(latest=False) if name == "qcai-api" else unread(name))
    monkeypatch.setattr(record, "describe_revision", lambda name, project, region: _revision())
    third = "sha256:" + "d" * 64
    both = record.build_record(COMMIT, "p", "r", [("qcai-api", "https://a.example"), ("qcai-frontend", "https://b.example")],
                               datetime.now(UTC), "1")
    record.add_supply_chain(both, [_bound_result(), _bound_result(third), refused], {}, None)
    assert both["services"][0]["verification"] == "fields_verified" and both["attempts"] == [refused]
    assert both["problems"] == [f"provenance result for {third} is fields_verified, but what qcai-frontend serves is not known, "
                                "so nothing shows that its digest serves"]


@pytest.mark.parametrize("output", [
    None, [], "x", {}, {"status": None}, {"status": []}, {"status": {}}, {"status": {"traffic": None}}, {"status": {"traffic": {}}},
    {"status": {"traffic": [None]}}, {"status": {"traffic": [{"revisionName": ["x"], "percent": 100}]}},
    {"status": {"traffic": [{"revisionName": "r", "percent": "all"}]}}, {"status": {"traffic": [{"revisionName": "r", "percent": [1]}]}},
    {"status": {"traffic": [{"revisionName": "r", "percent": True}]}}, {"status": {"traffic": [{"revisionName": "r", "percent": -1}]}},
    {"status": {"traffic": [{"revisionName": "r", "percent": 101}]}},
], ids=json.dumps)
def test_a_service_description_of_another_shape_is_unread(monkeypatch, tmp_path, output):
    refused = deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)
    code, saved = _unread_run(monkeypatch, tmp_path / "a", [refused], lambda name: output)
    assert (code, saved["kind"], saved["attempts"], saved["ok"]) == (1, "refused_attempt", [refused], False)
    assert saved["services"][0]["problems"][0] == "traffic could not be read (unexpected describe output)"
    assert saved["services"][0]["traffic"] == []
    code, saved = _unread_run(monkeypatch, tmp_path / "b", [refused, _bound_result()], lambda name: output)
    assert (code, saved["kind"], saved["attempts"]) == (1, "deployment", [refused])


@pytest.mark.parametrize("output", [None, [], "x", {"status": None}, {"status": []}, {"status": {"imageDigest": 7}},
                                    {"metadata": None, "status": {"imageDigest": f"{IMAGE}@{DIGEST}"}}], ids=json.dumps)
def test_a_revision_description_of_another_shape_is_unread(monkeypatch, tmp_path, output):
    refused = deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)
    code, saved = _unread_run(monkeypatch, tmp_path, [refused], lambda name: _service(latest=False), lambda name: output)
    assert (code, saved["kind"], saved["attempts"]) == (1, "refused_attempt", [refused])
    assert saved["services"][0]["problems"][0] == "traffic could not be read (unexpected describe output)"


@pytest.mark.parametrize("failure, named", [
    ("missing", "FileNotFoundError"), ("not json", "JSONDecodeError"), ("timeout", "TimeoutExpired"), ("exit", "CalledProcessError")])
def test_each_failed_gcloud_read_is_recorded(monkeypatch, tmp_path, failure, named):
    import subprocess

    def run(arguments, **options):
        if failure == "missing":
            raise FileNotFoundError("gcloud")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(arguments, 120)
        if failure == "exit":
            raise subprocess.CalledProcessError(1, arguments)
        return subprocess.CompletedProcess(arguments, 0, stdout="Listed 0 items.", stderr="")

    monkeypatch.setattr(record.subprocess, "run", run)
    refused = deploy.provenance_result(OTHER_DIGEST, COMMIT, None, None)
    code, saved = _unread_run(monkeypatch, tmp_path, [refused], lambda name: record.gcloud_json(["run"]))
    assert (code, saved["kind"], saved["attempts"]) == (1, "refused_attempt", [refused])
    assert saved["services"][0]["problems"][0] == f"traffic could not be read ({named})"


def test_a_health_body_that_is_not_an_object_is_a_read_error(monkeypatch):
    for body in (b"null", b"[]", b'"ok"'):
        monkeypatch.setattr(record.urllib.request, "urlopen", lambda request, timeout, body=body: io.BytesIO(body))
        assert record.fetch_health("https://api.qantumlearn.academy") == {"error": "the /health response is not a JSON object"}


def test_rollback_starts_from_the_newest_deployment_with_a_known_digest():
    rollback = _load_rollback()
    digests = ["sha256:" + digit * 64 for digit in "abc"]
    first = ("1.json", _release("1" * 40, digests[0], "qcai-frontend-00001-a", record_version=3, kind="deployment"))
    second = ("2.json", _release("2" * 40, digests[1], "qcai-frontend-00002-b", record_version=3, kind="deployment"))

    def attempt(name: str, digest: str | None) -> tuple[str, dict]:
        entry = _release("2" * 40, digest or digests[1], "qcai-frontend-00002-b", record_version=3, kind="refused_attempt", attempts=[])
        if digest is None:
            entry["services"][0]["traffic"] = []
        return name, entry

    def plan(*records):
        return rollback.plan(list(records), "qcai-frontend", None, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)

    # Trailing attempts, with the serving snapshot, without one and with no service entry: the target stays the release
    # before the current one. Only attempts whose snapshot includes this service belong to its history.
    no_service = ("5.json", {**attempt("x", None)[1], "services": []})
    for trailing in ([attempt("3.json", digests[1])], [attempt("3.json", None)], [attempt("3.json", None), attempt("4.json", digests[1]), no_service]):
        lines = plan(first, second, *trailing)
        assert lines[0] == "Rollback plan for qcai-frontend: target 1.json (the latest is 2.json)."
        assert f"  skipped refused_attempt record(s): {', '.join(name for name, entry in trailing if entry['services'])} (each records a refusal, not a release)" in lines
    assert rollback.previous_record([first, second, attempt("3.json", None)], "qcai-frontend")[0] == "1.json"
    assert rollback.current_record([first, second, attempt("3.json", None)], "qcai-frontend") == (
        1, f"{IMAGE.replace('qcai-api', 'qcai-frontend')}@{digests[1]}")
    # Ambiguous: the newest deployment has no single serving digest; a trailing attempt shows a digest no record explains;
    # an attempt in the middle does; there is no deployment at all.
    unknown = ("3.json", _release("3" * 40, digests[2], "r"))
    unknown[1]["services"][0]["traffic"][0]["percent"] = 50
    absent = ("3.json", {**_release("3" * 40, digests[2], "r"), "services": []})
    # A trailing or middle attempt whose snapshot splits traffic with a digest no record explains.
    split = attempt("3.json", digests[1])
    split[1]["services"][0]["traffic"] = [{**split[1]["services"][0]["traffic"][0], "percent": 50, "image_digest": image}
                                          for image in (f"x/y@{digests[0]}", f"x/y@sha256:{'d' * 64}")]
    third = ("4.json", _release("3" * 40, digests[2], "qcai-frontend-00003-c", record_version=3, kind="deployment"))
    assert plan(first, second, absent)[0] == plan(first, second)[0]
    for records in ((first, second, unknown), (first, second, unknown, attempt("4.json", digests[1])),
                    (first, second, split), (first, split, third),
                    (first, second, attempt("3.json", digests[2])), (first, attempt("2.json", digests[1]), third),
                    (attempt("1.json", digests[0]), attempt("2.json", None))):
        with pytest.raises(rollback.RollbackRefused, match="ambiguous"):
            plan(*records)
    # A 0% route of another digest (a tagged revision) serves nothing, so it makes nothing ambiguous.
    tagged = attempt("3.json", digests[1])
    tagged[1]["services"][0]["traffic"].append({"revision": "r", "percent": 0, "latest_revision": False, "tag": "c-1",
                                                "image_digest": f"x/y@{digests[2]}", "created_utc": None})
    assert "target 1.json" in plan(first, second, tagged)[0] and "target 2.json" in plan(first, second, tagged, third)[0]
    # An attempt in the middle that shows the target, the current release or nothing explains itself.
    for snapshot in (digests[1], digests[2], None):
        assert "target 2.json" in plan(first, second, attempt("3.json", snapshot), third)[0]


def test_two_records_of_one_second_are_both_kept_in_order(monkeypatch, tmp_path):
    from datetime import UTC, datetime

    rollback = _load_rollback()
    directory = tmp_path / "records"
    legacy = directory / "2026-12-02T120000Z.json"
    directory.mkdir()
    legacy.write_text('{"n": "legacy"}', encoding="utf-8")
    written = []
    for number, microsecond in enumerate((5, 5, 5, 123456, 999999)):
        written.append(record.write_record(directory, json.dumps({"n": number}), "2026-12-02T12:00:00Z", microsecond))
    later = record.write_record(directory, '{"n": "later"}', "2026-12-02T12:00:01Z")
    assert len({legacy, *written, later}) == 7 and legacy.read_text(encoding="utf-8") == '{"n": "legacy"}'
    assert [entry["n"] for _, entry in rollback.load_records(directory)] == ["legacy", 0, 1, 2, 3, 4, "later"]
    assert written[1].name == "2026-12-02T120000Z_000005_0001.json"

    # main writes two records in one frozen microsecond: two files, the first unchanged.
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 12, 0, 0, 7, tzinfo=UTC)

    monkeypatch.setattr(record, "datetime", Frozen)
    arguments = _supply_chain_arguments(tmp_path / "in", [_bound_result()])
    code, _ = _record_run(monkeypatch, tmp_path / "main", arguments)
    (first,) = (tmp_path / "main" / "records").glob("*.json")
    before = first.read_bytes()
    with pytest.raises(ValueError):  # the helper expects one file; the second run wrote another
        _record_run(monkeypatch, tmp_path / "main", arguments)
    names = sorted(path.name for path in (tmp_path / "main" / "records").glob("*.json"))
    assert code == 0 and names == ["2026-12-02T120000Z_000007_0000.json", "2026-12-02T120000Z_000007_0001.json"] and first.read_bytes() == before
    # The committed records, written before this, stay readable by name and in order.
    committed = [name for name, _ in rollback.load_records(REPO_ROOT / "deploy" / "records")]
    assert committed[:5] == ["2026-11-17T124046Z.json", "2026-11-17T144502Z.json", "2026-11-18T051305Z.json",
                             "2026-11-18T063307Z.json", "2026-12-01T211502Z.json"] and committed == sorted(committed)


@pytest.mark.parametrize("newer", ["other-region", "other-project", "unscoped", "absent-service",
                                   "ambiguous-service", "duplicate-service", "no-history"])
def test_rollback_uses_only_the_requested_service_history(newer):
    rollback = _load_rollback()
    project, region = rollback.DEFAULT_PROJECT, rollback.DEFAULT_REGION
    history = [("1.json", _release(OTHER_COMMIT, OTHER_DIGEST, "previous", project=project, region=region)),
               ("2.json", _release(COMMIT, DIGEST, "current", project=project, region=region))]
    latest = _release(OTHER_COMMIT, OTHER_DIGEST, "unrelated", project=project, region=region)
    if newer == "other-region":
        latest["region"] = "europe-west1"
    elif newer == "other-project":
        latest["project"] = "other-project"
    elif newer == "unscoped":
        del latest["region"]
    elif newer == "duplicate-service":
        latest["services"].append(history[1][1]["services"][0])
    elif newer == "absent-service":
        latest["services"][0]["service"] = "qcai-api"
    elif newer == "ambiguous-service":
        latest["services"][0]["traffic"] = []
    elif newer == "no-history":
        region = "europe-west1"
    history.append(("3.json", latest))
    if newer in {"ambiguous-service", "duplicate-service", "no-history"}:
        with pytest.raises(rollback.RollbackRefused, match="ambiguous|no .*record"):
            rollback.plan(history, "qcai-frontend", None, [], project, region)
    else:
        plan = rollback.plan(history, "qcai-frontend", None, [], project, region)
        assert plan[0] == "Rollback plan for qcai-frontend: target 1.json (the latest is 2.json)."


@pytest.mark.parametrize("available", [True, False])
def test_nondefault_record_probes_only_discovered_service_urls(monkeypatch, capsys, available):
    scoped = ["https://sandbox-api.example.test", "https://sandbox-frontend.example.test"]
    observed = []

    def service(name, project, region):
        assert (project, region) == ("sandbox", "europe-west1")
        if not available:
            raise OSError("discovery unavailable")
        result = _service(latest=False)
        result["status"]["url"] = scoped[0 if name == "qcai-api" else 1]
        return result

    monkeypatch.setattr(record, "describe_service", service)
    monkeypatch.setattr(record, "describe_revision", lambda *args: _revision())
    monkeypatch.setattr(record, "fetch_health", lambda url: observed.append(url) or {"commit": COMMIT})
    monkeypatch.setattr(record, "fetch_ready", lambda url: observed.append(url) or READY)
    record.main(["--commit", COMMIT, "--project", "sandbox", "--region", "europe-west1"])
    result = json.loads(capsys.readouterr().out)
    assert observed == ([url for url in scoped for _ in range(2)] if available else [])
    assert [s["public_url"] for s in result["services"]] == (scoped if available else [None, None])
    if not available:
        assert not result["ok"] and all(s["problems"] for s in result["services"])


def test_record_publication_exposes_only_complete_json(tmp_path):
    rollback = _load_rollback()
    stamp = "2026-12-03T00:00:00Z"
    first = record.write_record(tmp_path, '{"sequence": 1}', stamp, 1)

    class ObservedText(str):
        def __add__(self, suffix):
            assert rollback.load_records(tmp_path) == [(first.name, {"sequence": 1})]
            return super().__add__(suffix)

    second = record.write_record(tmp_path, ObservedText('{"sequence": 2}'), stamp, 1)
    assert rollback.load_records(tmp_path) == [(first.name, {"sequence": 1}), (second.name, {"sequence": 2})]

    class FailedWrite(str):
        def __add__(self, suffix):
            raise OSError("interrupted serialization")

    with pytest.raises(OSError, match="interrupted"):
        record.write_record(tmp_path, FailedWrite(""), stamp)
    assert sorted(tmp_path.iterdir()) == [first, second]


def test_concurrent_record_publications_preserve_every_payload(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    def write(sequence):
        return record.write_record(tmp_path, json.dumps({"sequence": sequence}), "2026-12-03T00:00:00Z", 7)

    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(write, range(24)))
    assert len(set(paths)) == 24
    assert [json.loads(path.read_bytes())["sequence"] for path in paths] == list(range(24))
    assert set(paths) == set(tmp_path.iterdir())


# --- Rollback across the paid-dispatch cutover (Slice A step 2; Codex's review of PR #70, finding 1) ---
# Slice A's steps 1 and 2 serve one API image: step 2 set TUTOR_PROVIDER_ATTEMPTS_ENABLED, TUTOR_PROVIDER_ATTEMPTS_CUTOVER
# and TUTOR_PROVIDER_ANALYTICS_KEY_ID on a new revision. The digest walk skipped step 1's record and planned the stock
# qcai-api-00068-qep, which predates the paid-dispatch interlock. The two step records are fixtures here; the step 2 record
# reaches deploy/records with PR #70.

SLICE_A_RECORDS = REPO_ROOT / "apps" / "api" / "tests" / "data" / "slice_a_cutover_records"
SLICE_A_STEPS = ("2026-12-04T152711Z_084198_0000.json", "2026-12-04T161650Z_923264_0000.json")
API_REVISION = re.compile(r"qcai-api-(\d{5})-[a-z]{3}")


def test_rollback_refuses_the_stock_api_revision_across_the_slice_a_cutover(monkeypatch, tmp_path, capsys):
    rollback = _load_rollback()
    committed = REPO_ROOT / "deploy" / "records"
    # Each fixture is the committed record wherever deploy/records holds it (step 1 since PR #69, step 2 once #70 merges).
    assert (committed / SLICE_A_STEPS[0]).exists()
    for name in SLICE_A_STEPS:
        if (committed / name).exists():
            assert json.loads((committed / name).read_bytes()) == json.loads((SLICE_A_RECORDS / name).read_bytes()), name
    # The history the planner read after step 2: every committed record before step 1, then the two steps.
    history = [(name, entry) for name, entry in rollback.load_records(committed) if name < SLICE_A_STEPS[0]]
    history += rollback.load_records(SLICE_A_RECORDS)
    (_, step1), (_, step2) = history[-2:]
    assert rollback.serving_digest(step1, "qcai-api") == rollback.serving_digest(step2, "qcai-api") is not None
    assert [rollback.serving_route(entry, "qcai-api")["revision"] for entry in (step1, step2)] == ["qcai-api-00071-tag", "qcai-api-00075-yer"]
    assert [rollback.submission_mode(entry) for entry in (step1, step2)] == [(None, "no mode"), ("uuidv7", "uuidv7")]
    # The digest walk alone passes over step 1 (same digest) to the stock revision; without the guard, that is the plan.
    target_name, target = rollback.previous_record(history, "qcai-api")
    assert (target_name, rollback.serving_route(target, "qcai-api")["revision"]) == ("2026-12-04T133010Z_620438_0000.json", "qcai-api-00068-qep")
    manifest = {"corpus_version": rollback._entry(target, "qcai-api")["ready"]["corpus_version"], "items": []}
    with monkeypatch.context() as patch:
        patch.setattr(rollback, "paid_dispatch_problems", lambda records, name: [])
        assert "  revision: qcai-api-00068-qep" in rollback.plan(history, "qcai-api", manifest, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)

    # The planner itself, run on those records: refused with no plan, and no revision at or before 00068 named anywhere.
    directory = tmp_path / "records"
    directory.mkdir()
    for name, entry in history:
        (directory / name).write_text(json.dumps(entry), encoding="utf-8")
    # Slice 11-D (R79-01, SC-11D-32): the planner reads --manifest through corpus governance, so it is given a governed
    # manifest, the committed one; the paid-request refusal comes before any corpus_version comparison.
    (tmp_path / "manifest.json").write_bytes((REPO_ROOT / "corpus" / "public" / "manifest.json").read_bytes())
    # Slice 11-D: a qcai-api plan needs the withdrawals list (an empty one here), never a missing file.
    (tmp_path / "withdrawals.json").write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    common = ["--records", str(directory), "--withdrawals", str(tmp_path / "withdrawals.json")]
    code = rollback.main(["--service", "qcai-api", "--manifest", str(tmp_path / "manifest.json"), *common])
    out, err = capsys.readouterr()
    assert (code, out) == (1, "") and err.startswith("Rollback refused: paid-request protection: "), err
    assert (f"({target_name}: no mode; {SLICE_A_STEPS[0]}: no mode; {SLICE_A_STEPS[1]}: uuidv7)" in err
            and f"{SLICE_A_STEPS[1]} serves the image of {SLICE_A_STEPS[0]} under a new revision "
                "(qcai-api-00071-tag to qcai-api-00075-yer)" in err and "keeping the stored cutover marker" in err), err
    assert API_REVISION.findall(out + err) and all(int(number) > 68 for number in API_REVISION.findall(out + err)), err
    # The frontend has no paid dispatch: its plan over the same records is unchanged.
    code = rollback.main(["--service", "qcai-frontend", *common])
    out, err = capsys.readouterr()
    assert (code, err) == (0, "") and out.startswith(f"Rollback plan for qcai-frontend: target {target_name} ")
    assert "  revision: qcai-frontend-00079-foj" in out.splitlines()


def _api_release(index: int, revision: str, mode: str | None, digest: int | None = None) -> dict:
    """A version 3 qcai-api deployment record of commit `index` serving digest `digest` (default `index`) as `revision`;
    its /health names `mode` when one is given."""
    commit = str(index + 1) * 40
    health = {"status": "ok", "commit": commit, **({"tutor_submission_keys": mode} if mode else {})}
    entry = {"service": "qcai-api", "problems": [], "health": health,
             "ready": {"status": "ready", "commit": commit, "revision": revision, "corpus_version": "corpus-test", "asset_source": "mount"},
             "traffic": [{"revision": revision, "percent": 100, "image_digest": f"{IMAGE}@sha256:{'abcd'[index if digest is None else digest] * 64}"}]}
    return {"record_version": 3, "kind": "deployment", "commit": commit, "project": deploy.DEFAULT_PROJECT,
            "region": deploy.DEFAULT_REGION, "ok": True, "services": [entry]}


# Each case: (index, revision, /health mode, digest when not the index's own) oldest first, and the target revision a
# plan names, or None when the plan is refused.
PAID_DISPATCH_HISTORIES = {
    "before-slice-a": ([(0, "r0", None), (1, "r1", None), (2, "r2", None)], "r1"),
    "settings-only-before-slice-a": ([(0, "r0", None), (1, "r1", None), (2, "r1b", None, 1)], "r0"),
    "protected-throughout": ([(0, "r0", "uuidv7"), (1, "r1", "uuidv7"), (2, "r2", "uuidv7")], "r1"),
    "replay-only-throughout": ([(1, "r1", "replay-only"), (2, "r2", "replay-only")], "r1"),
    "re-recorded-current": ([(1, "r1", "uuidv7"), (2, "r2", "uuidv7"), (2, "r2", "uuidv7")], "r1"),
    "settings-only-before-the-target": ([(0, "r0", "uuidv7"), (1, "r0b", "uuidv7", 0), (2, "r2", "uuidv7")], "r0b"),
    "slice-a-cutover-on-one-image": ([(0, "r0", None), (1, "r1", None), (2, "r1b", "uuidv7", 1)], None),
    "stock-target-new-image": ([(1, "r1", None), (2, "r2", "uuidv7")], None),
    "settings-only-same-mode": ([(1, "r1", "uuidv7"), (2, "r2", "uuidv7"), (3, "r2b", "uuidv7", 2)], None),
    "switched-off": ([(1, "r1", "uuidv7"), (2, "r2", "replay-only")], None),
    "switched-on": ([(1, "r1", "replay-only"), (2, "r2", "uuidv7")], None),
    "stock-current": ([(0, "r0", "uuidv7"), (1, "r1", "uuidv7"), (2, "r2", None)], None),
    "unknown-mode": ([(1, "r1", "uuidv8"), (2, "r2", "uuidv8")], None),
    # Codex's recheck of 07dba9cb, minor: a blank name in both /ready and the route is no revision identity.
    "blank-revision-re-record": ([(1, "r1", "uuidv7"), (2, "", "uuidv7"), (2, "", "uuidv7")], None),
    "whitespace-revision-re-record": ([(1, "r1", "uuidv7"), (2, "  ", "uuidv7"), (2, "  ", "uuidv7")], None),
}


@pytest.mark.parametrize("case", sorted(PAID_DISPATCH_HISTORIES))
def test_api_rollback_needs_one_verified_submission_mode_and_no_settings_only_revision(case):
    # Once a record names a paid-request protection mode, every record from the target through the current release names
    # the same verified one, and no image of those records appears under a second revision (a settings change no record
    # holds, such as the key ID); a history from before Slice A plans as before.
    rollback = _load_rollback()
    rows, expected = PAID_DISPATCH_HISTORIES[case]
    history = [(f"2026-12-0{number + 1}T000000Z.json", _api_release(*row)) for number, row in enumerate(rows)]
    arguments = (history, "qcai-api", {"corpus_version": "corpus-test", "items": []}, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    if expected:
        assert f"  revision: {expected}" in rollback.plan(*arguments)
        return
    with pytest.raises(rollback.RollbackRefused, match="^paid-request protection: ") as refused:
        rollback.plan(*arguments)
    message = str(refused.value)
    assert message.endswith("keeping the stored cutover marker (infra/cloudrun/deployment.md, \"Paid tutor submissions at package v11 (D-30)\")")
    assert ("under a new revision" in message) is case.startswith(("slice-a", "settings-only"))
    assert ("do not show one verified paid-request protection mode" in message) is (case != "settings-only-same-mode")


@pytest.mark.parametrize("fault", ["health-not-ok", "ready-not-ready", "health-of-another-commit", "short-commit",
                                   "ready-of-another-revision", "no-ready-revision", "blank-revision", "no-health",
                                   "seen-in-a-refused-attempt", "seen-in-another-region", "frontend-only-release"])
def test_the_paid_dispatch_guard_reads_verified_health_in_the_selected_history(fault):
    # A mode counts only when the API entry's own responses agree: /health ok, /ready ready at the same full commit, and
    # /ready naming the revision that serves. The record's top-level commit and checks cover every service and are not read:
    # a frontend-only release, recorded at the frontend's commit and failing the API's commit check, keeps the API's mode.
    # A refused attempt's /health shows what served, so it starts the check too; another region is outside the history.
    rollback = _load_rollback()
    history = [("2026-12-01T000000Z.json", _api_release(0, "r0", "uuidv7")), ("2026-12-02T000000Z.json", _api_release(1, "r1", "uuidv7"))]
    target = history[0][1]
    health, ready = target["services"][0]["health"], target["services"][0]["ready"]
    if fault == "health-not-ok":
        health["status"] = "unavailable"
    elif fault == "ready-not-ready":
        ready["status"] = "starting"
    elif fault == "health-of-another-commit":
        health["commit"] = history[1][1]["commit"]
    elif fault == "short-commit":
        health["commit"] = ready["commit"] = target["commit"][:12]
    elif fault == "ready-of-another-revision":
        ready["revision"] = "r1"
    elif fault == "no-ready-revision":
        del ready["revision"]
    elif fault == "blank-revision":
        ready["revision"] = target["services"][0]["traffic"][0]["revision"] = " "
    elif fault == "no-health":
        del target["services"][0]["health"]
    elif fault == "frontend-only-release":
        # The API is unchanged (r1 serves at its own commit); the record's commit is the frontend's, so the record fails.
        release = _api_release(1, "r1", "uuidv7")
        release.update(commit="9" * 40, ok=False)
        release["services"][0]["problems"] = [f"/health reports commit {'2' * 40!r}, expected {'9' * 40}"]
        history.append(("2026-12-03T000000Z.json", release))
    else:
        for _name, entry in history:
            del entry["services"][0]["health"]["tutor_submission_keys"]
        seen = _api_release(1, "r1", "uuidv7")
        seen.update(kind="refused_attempt", **({"region": "europe-west1"} if fault == "seen-in-another-region" else {}))
        history.append(("2026-12-02T120000Z.json", seen))
    arguments = (history, "qcai-api", {"corpus_version": "corpus-test", "items": []}, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    if fault in {"seen-in-another-region", "frontend-only-release"}:
        assert "  revision: r0" in rollback.plan(*arguments)
        return
    with pytest.raises(rollback.RollbackRefused, match="do not show one verified paid-request protection mode") as refused:
        rollback.plan(*arguments)
    shown = "no mode" if fault in {"no-health", "seen-in-a-refused-attempt"} else "uuidv7, not verified"
    assert f"(2026-12-01T000000Z.json: {shown}" in str(refused.value)


def _refused(record: dict) -> dict:
    """`record` as a refused attempt: its snapshot is what served when the refusal was recorded."""
    attempt = json.loads(json.dumps(record))
    attempt.update(kind="refused_attempt", ok=False)
    return attempt


@pytest.mark.parametrize("unexplained", [True, False])
def test_a_return_to_the_target_digest_preserves_revision_evidence(unexplained):
    # Codex's recheck of PR #71 at e6d20a42, major (its patch): an observation of the target's image between two of the
    # current image's must not hide that the current image was seen under another revision first.
    rollback = _load_rollback()
    target = _api_release(0, "r0", "uuidv7")
    current = _api_release(1, "r1", "uuidv7")
    first_observation = _refused(current)
    if unexplained:
        api = first_observation["services"][0]
        api["traffic"][0]["revision"] = api["ready"]["revision"] = "r1-other"
    history = [
        ("target", target),
        ("new-image-observed", first_observation),
        ("target-observed-again", _refused(target)),
        ("current", current),
    ]
    args = (history, "qcai-api", {"corpus_version": "corpus-test", "items": []}, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    if unexplained:
        with pytest.raises(rollback.RollbackRefused, match="under a new revision"):
            rollback.plan(*args)
    else:
        assert "  revision: r0" in rollback.plan(*args)


def test_every_observation_sequence_around_the_current_release_plans_only_when_consistent():
    # Codex's recheck of PR #71 at e6d20a42 enumerated refused-attempt observations between the target (image a, r0) and
    # the current release (image b, r1). Each sees image a or b at its known revision and mode, at an unexplained revision
    # or at replay-only. Here every sequence of up to three observations, with the current release at each position among
    # them, plans exactly when every observation is the known one and none after the current release sees image a. A
    # refusal names each kind of inconsistency the sequence holds; an observation of image a after the current release is
    # refused before the guard, as an ambiguous current release (previous_record).
    from itertools import product

    rollback = _load_rollback()
    target, current = _api_release(0, "r0", "uuidv7"), _api_release(1, "r1", "uuidv7")
    observations = {}
    for image, release in (("a", target), ("b", current)):
        for kind in ("known", "unexplained", "replay-only"):
            attempt = _refused(release)
            entry = attempt["services"][0]
            if kind == "unexplained":
                entry["traffic"][0]["revision"] = entry["ready"]["revision"] = entry["ready"]["revision"] + "x"
            elif kind == "replay-only":
                entry["health"]["tutor_submission_keys"] = "replay-only"
            observations[(image, kind)] = attempt
    judged = {"planned": 0, "refused": 0}
    for count in range(4):
        for seen in product(sorted(observations), repeat=count):
            kinds = {kind for _image, kind in seen}
            for position in range(count + 1):
                rows = [target, *(observations[key] for key in seen[:position]), current, *(observations[key] for key in seen[position:])]
                history = [(f"2026-12-04T{index:06d}Z.json", row) for index, row in enumerate(rows)]
                case, ambiguous = (seen, position), any(image == "a" for image, _kind in seen[position:])
                try:
                    lines = rollback.plan(history, "qcai-api", {"corpus_version": "corpus-test", "items": []}, [],
                                          deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
                except rollback.RollbackRefused as refused:
                    message = str(refused)
                    if ambiguous:
                        assert message.startswith("the current release is ambiguous: "), (case, message)
                    else:
                        assert kinds - {"known"} and message.startswith("paid-request protection: "), (case, message)
                        assert ("under a new revision" in message) is ("unexplained" in kinds), (case, message)
                        assert (": replay-only" in message) is ("replay-only" in kinds), (case, message)
                    judged["refused"] += 1
                else:
                    assert not ambiguous and kinds <= {"known"} and "  revision: r0" in lines, case
                    judged["planned"] += 1
    # 985 sequences: 1 + 6 * 2 + 36 * 3 + 216 * 4. The planned ones are known before the current release (a or b) and
    # known b after it: 1 + (1 + 2) + (1 + 2 + 4) + (1 + 2 + 4 + 8).
    assert judged == {"planned": 26, "refused": 959}


@pytest.mark.parametrize("case", ["consistent-trailing", "trailing-new-revision-and-mode", "trailing-mode-change",
                                  "consistent-intervening", "intervening-new-revision-and-mode", "unread-trailing",
                                  "split-trailing"])
def test_a_refused_attempt_s_observation_must_agree_with_the_releases_around_it(case):
    # Codex's review of PR #71, major 2 (open at 07dba9cb): a refused attempt is never a target, but its snapshot observed
    # what served. One that read the traffic is evidence: it shows one revision serving 100%, and its revision and verified
    # mode agree with the records around it. One whose traffic was not read observed nothing.
    rollback = _load_rollback()
    target, current = _api_release(0, "r0", "uuidv7"), _api_release(1, "r1", "uuidv7")
    attempt = _refused(target if "intervening" in case else current)
    entry = attempt["services"][0]
    if "new-revision" in case:
        entry["traffic"][0]["revision"] = entry["ready"]["revision"] = entry["traffic"][0]["revision"] + "b"
    if "new-revision" in case or case == "trailing-mode-change":
        entry["health"]["tutor_submission_keys"] = "replay-only"
    if case == "unread-trailing":
        entry["traffic"] = []
        del entry["health"], entry["ready"]
    if case == "split-trailing":
        entry["traffic"] = [{**entry["traffic"][0], "percent": 50}, {**entry["traffic"][0], "revision": "r1b", "percent": 50}]
    names = ["2026-12-01T000000Z.json", "2026-12-02T000000Z.json", "2026-12-03T000000Z.json"]
    ordered = [target, attempt, current] if "intervening" in case else [target, current, attempt]
    history = list(zip(names, ordered))
    arguments = (history, "qcai-api", {"corpus_version": "corpus-test", "items": []}, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    if case in {"consistent-trailing", "consistent-intervening", "unread-trailing"}:
        lines = rollback.plan(*arguments)
        assert "  revision: r0" in lines and any(line.startswith("  skipped refused_attempt record(s): ") for line in lines)
        return
    with pytest.raises(rollback.RollbackRefused, match="^paid-request protection: ") as refused:
        rollback.plan(*arguments)
    message = str(refused.value)
    attempt_name = names[ordered.index(attempt)]
    if "new-revision" in case:
        old = "r0" if "intervening" in case else "r1"
        assert f"{attempt_name}: replay-only" in message and f"under a new revision ({old} to {old}b)" in message, message
    elif case == "trailing-mode-change":
        assert f"{attempt_name}: replay-only" in message and "under a new revision" not in message, message
    else:
        assert f"{attempt_name} (a refused attempt) shows qcai-api traffic that is not one revision serving 100%" in message


@pytest.mark.parametrize("case", ["api-target-recorded-by-a-frontend-release", "api-re-record", "frontend-target-recorded-by-an-api-release",
                                  "entry-commits-disagree", "failed-record-names-no-commit"])
def test_the_plan_names_the_service_s_own_commit(case):
    # Codex's recheck of PR #71 (07dba9cb), new major: a record's top-level commit is its release's, and deployment_record.py
    # checks every service against it, so a release of one service records the other at its earlier commit. The plan takes
    # the target service's commit from its own entry (/health, /ready, provenance) for every line that names one, and
    # refuses when the entry cannot establish it; the record's commit stands in only for a passing record whose entry
    # names none (the synthetic records of test_rollback_by_digest.py).
    rollback = _load_rollback()
    if case.startswith("frontend"):
        older = _release(OTHER_COMMIT, "sha256:" + "a" * 64, "qcai-frontend-00050-abc")
        older["services"][0]["health"] = {"status": "ok", "commit": OTHER_COMMIT}
        service, own, manifest = "qcai-frontend", OTHER_COMMIT, None
        newer = _release("3" * 40, "sha256:" + "b" * 64, "qcai-frontend-00052-ghi")
    else:
        older, newer = _api_release(0, "r0", "uuidv7"), _api_release(1, "r1", "uuidv7")
        service, own, manifest = "qcai-api", older["commit"], {"corpus_version": "corpus-test", "items": []}
    target = json.loads(json.dumps(older))
    if case.endswith("release"):
        # The other service's release: the record names its commit and fails this service's commit check.
        target.update(commit=COMMIT, ok=False)
        target["services"][0]["problems"] = [f"/health reports commit {own!r}, expected {COMMIT}"]
    elif case == "entry-commits-disagree":
        target["services"][0]["provenance"] = {"commit": COMMIT}
    elif case == "failed-record-names-no-commit":
        service, manifest = "qcai-frontend", None
        older = target = _release(OTHER_COMMIT, "sha256:" + "a" * 64, "qcai-frontend-00050-abc", ok=False)
        newer = _release("3" * 40, "sha256:" + "b" * 64, "qcai-frontend-00052-ghi")
    history = [("2026-12-01T000000Z.json", older), ("2026-12-02T000000Z.json", target), ("2026-12-03T000000Z.json", newer)]
    arguments = (history, service, manifest, [], deploy.DEFAULT_PROJECT, deploy.DEFAULT_REGION)
    if case == "entry-commits-disagree":
        with pytest.raises(rollback.RollbackRefused, match=f"names no full commit for qcai-api that its /health, /ready and provenance agree on .*'{COMMIT}'"):
            rollback.plan(*arguments)
        return
    if case == "failed-record-names-no-commit":
        with pytest.raises(rollback.RollbackRefused, match="names no commit for qcai-frontend, and its checks failed"):
            rollback.plan(*arguments)
        return
    lines = rollback.plan(*arguments)
    text = "\n".join(lines)
    assert lines[0].startswith(f"Rollback plan for {service}: target 2026-12-02T000000Z.json ") and f"  commit: {own}" in lines
    (redeploy,) = [line for line in lines if line.startswith("1. python scripts/deploy_by_digest.py")]
    assert f" --commit {own} " in redeploy and f"--tag c-{own[:12]} " in text
    assert f"3. python scripts/deployment_record.py --commit {own} " in text
    if service == "qcai-api":
        assert f"  manifest: the target commit's corpus/public/manifest.json (git show {own}:corpus/public/manifest.json)" in lines
    if case.endswith("release"):
        # The record's own commit is named once, as what the service did not serve, and never in a command.
        assert [line for line in lines if COMMIT in line] == [
            f"  the record's release commit: {COMMIT} (not what {service} served; the commit above is {service}'s own)"]
    else:
        assert not any(line.startswith("  the record's release commit") for line in lines)
