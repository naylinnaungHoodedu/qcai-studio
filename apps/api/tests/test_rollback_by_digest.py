"""Rollback by digest, plan only (plan G L1772, 13.6; Phase 11 design E2, E14e, E20). Offline, on synthetic records.

The plan targets the previous release's digest, corpus_version and configuration package sha256, refuses a record without
a digest and a target whose manifest approves a withdrawn item, refuses a qcai-api plan when the withdrawals file is
missing or not the PD-116 shape (slice 11-D: app.core.withdrawals), and prints its Cloud Run commands, each marked as a
cloud write, without running any.
"""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.core.withdrawals import EMPTY_FILE_TEXT

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("rollback_by_digest", REPO_ROOT / "scripts" / "rollback_by_digest.py")
rollback = importlib.util.module_from_spec(_spec)
sys.modules["rollback_by_digest"] = rollback
_spec.loader.exec_module(rollback)

IMAGE = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo/qcai-api"
FRONTEND_IMAGE = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo/qcai-frontend"
COMMITS = ("1" * 40, "2" * 40, "3" * 40)
DIGESTS = tuple(f"sha256:{digit * 64}" for digit in "abc")
CORPUS = tuple(f"sha256:{digit * 64}" for digit in "def")
CONFIG = tuple(digit * 64 for digit in "789")


def _record(index: int, *, digest: str | None = "default", ready: bool = True) -> dict:
    digest = DIGESTS[index] if digest == "default" else digest
    route = {"revision": f"qcai-api-0004{index}-abc", "percent": 100, "latest_revision": False, "tag": f"c-{COMMITS[index][:12]}",
             "image_digest": f"{IMAGE}@{digest}" if digest else None, "created_utc": "2026-11-18T06:27:03Z"}
    api = {"service": "qcai-api", "traffic": [route], "problems": []}
    if ready:
        api["ready"] = {"status": "ready", "commit": COMMITS[index], "corpus_version": CORPUS[index], "config_package_sha256": CONFIG[index]}
    frontend = {"service": "qcai-frontend", "problems": [], "traffic": [
        {"revision": f"qcai-frontend-0006{index}-sin", "percent": 100, "image_digest": f"{FRONTEND_IMAGE}@{DIGESTS[index]}"}]}
    return {"record_version": 2, "commit": COMMITS[index], "ok": True, "services": [api, frontend],
            "project": rollback.DEFAULT_PROJECT, "region": rollback.DEFAULT_REGION}


def _write_records(directory: Path, records: list[dict]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for number, record in enumerate(records):
        (directory / f"2026-11-1{number}T000000Z.json").write_text(json.dumps(record), encoding="utf-8")
    return directory


def _manifest(corpus_version: str, items: list[dict] | None = None) -> dict:
    return {"schema_version": "2.0", "corpus_version": corpus_version, "items": items or [
        {"id": "lesson-one-document", "plane": "public", "bound": True, "public_service": True, "sha256": "4" * 64},
        {"id": "lesson-two-video", "plane": "public", "bound": True, "public_service": False, "sha256": "5" * 64},
    ]}


def _withdrawals(*entries: dict) -> dict:
    """A PD-116 withdrawals document; each entry completed with a basis and a date (and a sha256 when absent)."""
    return {"schema_version": "1.0", "withdrawals": [
        {"sha256": f"{index + 7:x}" * 64, "basis": "D-16(b)", "withdrawn_on": "2026-12-05", **entry}
        for index, entry in enumerate(entries)]}


@pytest.fixture
def run(capsys):
    """Run the script on synthetic records and a manifest when given: (exit code, stdout, stderr). The withdrawals file is
    the given text or document, else the empty list (EMPTY_FILE_TEXT: the planner refuses a qcai-api plan without it)."""

    def run_script(tmp_path: Path, records: list[dict], manifest: dict | None, withdrawals=None, service: str = "qcai-api"):
        directory = _write_records(tmp_path / "records", records)
        arguments = ["--service", service, "--records", str(directory), "--withdrawals", str(tmp_path / "withdrawals.json")]
        text = EMPTY_FILE_TEXT if withdrawals is None else withdrawals if isinstance(withdrawals, str) else json.dumps(withdrawals)
        (tmp_path / "withdrawals.json").write_text(text, encoding="utf-8")
        if manifest is not None:
            (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            arguments += ["--manifest", str(tmp_path / "manifest.json")]
        code = rollback.main(arguments)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run_script


def test_targets_the_previous_record(tmp_path, run):
    code, out, err = run(tmp_path, [_record(0), _record(1), _record(2)], _manifest(CORPUS[1]))

    assert (code, err) == (0, "")
    # The middle record: not the latest (what serves now) and not the oldest.
    assert f"  image digest: {IMAGE}@{DIGESTS[1]}" in out and f"  commit: {COMMITS[1]}" in out
    assert f"  corpus_version: {CORPUS[1]}" in out and f"  config package sha256: {CONFIG[1]}" in out
    assert "  revision: qcai-api-00041-abc" in out and "target 2026-11-11T000000Z.json (the latest is 2026-11-12T000000Z.json)" in out
    assert DIGESTS[2] not in out and DIGESTS[0] not in out
    # A re-record of the serving release (same digest) is skipped: the target is the release before it.
    code, out, _ = run(tmp_path / "rerecord", [_record(0), _record(1), _record(2), _record(2)], _manifest(CORPUS[1]))
    assert code == 0 and f"{IMAGE}@{DIGESTS[1]}" in out
    # Per service: the frontend's previous digest, with no manifest needed.
    code, out, _ = run(tmp_path / "frontend", [_record(0), _record(1)], None, service="qcai-frontend")
    assert code == 0 and f"{FRONTEND_IMAGE}@{DIGESTS[0]}" in out and "corpus_version: not recorded" in out
    # A record from before slice 11-A has no /ready versions: the plan says so instead of inventing them.
    code, out, _ = run(tmp_path / "old", [_record(0, ready=False), _record(1)], _manifest(CORPUS[0]))
    assert code == 0 and "corpus_version: not recorded (a record before slice 11-A)" in out
    assert "confirm the manifest is the target commit's" in out


def test_refuses_a_record_without_a_digest(tmp_path, run):
    for number, digest in enumerate((None, "sha256:short")):
        code, out, err = run(tmp_path / f"case{number}", [_record(0), _record(1, digest=digest), _record(2)], _manifest(CORPUS[1]))
        assert code == 1 and out == ""
        assert "Rollback refused: 2026-11-11T000000Z.json records no serving image digest for qcai-api" in err
    # A split or partial traffic route is not a single serving digest either.
    split = _record(1)
    split["services"][0]["traffic"][0]["percent"] = 50
    split["services"][0]["traffic"].append({**split["services"][0]["traffic"][0], "revision": "other"})
    code, _, err = run(tmp_path / "split", [_record(0), split, _record(2)], _manifest(CORPUS[1]))
    assert code == 1 and "records no serving image digest" in err
    # Only one record: there is nothing to roll back to.
    code, _, err = run(tmp_path / "one", [_record(2)], _manifest(CORPUS[2]))
    assert code == 1 and "no record before" in err


def test_refuses_a_target_approving_a_withdrawn_item(tmp_path, run):
    records = [_record(0), _record(1), _record(2)]
    # PD-116 entries: one matched by its item id (another sha256), one by its sha256 (a re-ingest under another id).
    by_id = _withdrawals({"item_id": "lesson-one-document", "sha256": "6" * 64})
    by_sha256 = _withdrawals({"item_id": "re-ingested-document", "sha256": "4" * 64})
    for name, withdrawals in (("by-id", by_id), ("by-sha256", by_sha256)):
        code, out, err = run(tmp_path / name, records, _manifest(CORPUS[1]), withdrawals)
        assert (code, out) == (1, "")
        assert "Rollback refused: the target's manifest approves withdrawn item(s): lesson-one-document" in err
    # A withdrawn item the target does not approve does not block it.
    code, out, _ = run(tmp_path / "unapproved", records, _manifest(CORPUS[1]), _withdrawals({"item_id": "lesson-two-video"}))
    assert code == 0 and "none of the 1 listed is approved by the target manifest" in out
    # The manifest must be the target's: another corpus_version is refused, and qcai-api needs one at all.
    code, _, err = run(tmp_path / "other", records, _manifest(CORPUS[2]))
    assert code == 1 and f"is not the target's '{CORPUS[1]}'" in err
    code, _, err = run(tmp_path / "none", records, None)
    assert code == 1 and "qcai-api needs --manifest" in err
    # A withdrawals file that is not the PD-116 shape is refused, never read as empty: the older bare-list and one-key
    # forms included (one parser, app.core.withdrawals).
    entry = _withdrawals({"item_id": "lesson-two-video"})["withdrawals"][0]
    for broken in ("{not json", json.dumps({"withdrawals": "lesson-one-document"}), json.dumps([{"reason": "no id"}]),
                   json.dumps(["lesson-one-document"]), json.dumps([entry]), json.dumps({"withdrawals": [entry]}),
                   json.dumps({"schema_version": "1.0", "withdrawals": [{"item_id": "lesson-one-document"}]}),
                   json.dumps({"schema_version": "1.0", "withdrawals": [{"sha256": "4" * 64, "reason": "D-16(b)"}]})):
        code, out, err = run(tmp_path / f"broken{len(broken)}", records, _manifest(CORPUS[1]), broken)
        assert (code, out) == (1, "") and "a qcai-api rollback needs the withdrawals list" in err, broken


def test_a_missing_withdrawals_file_refuses_an_api_plan(tmp_path, run, capsys):
    # Slice 11-D adds the committed file (SC-11D-6): it exists, parses empty and is the planner's default.
    assert rollback.DEFAULT_WITHDRAWALS == REPO_ROOT / "corpus" / "public" / "withdrawals.json"
    assert rollback.load_withdrawals(rollback.DEFAULT_WITHDRAWALS) == []
    code, out, _ = run(tmp_path, [_record(0), _record(1), _record(2)], _manifest(CORPUS[1]))
    assert code == 0 and "none of the 0 listed is approved by the target manifest" in out
    # A missing file is no longer an empty list: a qcai-api plan is refused with no plan printed.
    with pytest.raises(rollback.RollbackRefused, match="a qcai-api rollback needs the withdrawals list"):
        rollback.load_withdrawals(tmp_path / "absent.json")
    directory = _write_records(tmp_path / "missing" / "records", [_record(0), _record(1), _record(2)])
    (tmp_path / "missing" / "manifest.json").write_text(json.dumps(_manifest(CORPUS[1])), encoding="utf-8")
    common = ["--records", str(directory), "--withdrawals", str(tmp_path / "missing" / "absent.json")]
    code = rollback.main(["--service", "qcai-api", "--manifest", str(tmp_path / "missing" / "manifest.json"), *common])
    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "") and "a qcai-api rollback needs the withdrawals list" in captured.err
    # A qcai-frontend plan never reads the list: it runs with no file (and with a broken one).
    code = rollback.main(["--service", "qcai-frontend", *common])
    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "") and captured.out.startswith("Rollback plan for qcai-frontend")
    (tmp_path / "missing" / "absent.json").write_text("{not json", encoding="utf-8")
    assert rollback.main(["--service", "qcai-frontend", *common]) == 0


def test_plan_prints_but_never_runs_a_write_verb(tmp_path, monkeypatch, run):
    calls = []

    def recorder(name):
        def record(*args, **kwargs):
            calls.append((name, args))
            raise AssertionError(f"{name} must not run")
        return record

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, recorder(f"subprocess.{name}"))
    for name in ("system", "popen", "execv", "execvp", "spawnv"):
        monkeypatch.setattr(os, name, recorder(f"os.{name}"))

    code, out, _ = run(tmp_path, [_record(0), _record(1), _record(2)], _manifest(CORPUS[1]))

    assert code == 0 and calls == []
    lines = out.splitlines()
    deploy = next(line for line in lines if line.startswith("1. python scripts/deploy_by_digest.py"))
    assert f"--service qcai-api --commit {COMMITS[1]} --digest {DIGESTS[1]} --execute --no-pin" in deploy
    run_deploy = next(line for line in lines if "gcloud run deploy" in line)
    assert f"--image {IMAGE}@{DIGESTS[1]}" in run_deploy and "--no-traffic" in run_deploy
    traffic = [line for line in lines if "gcloud run services update-traffic qcai-api" in line]
    assert len(traffic) == 2 and "qcai-api-00041-abc=100" in traffic[1]
    # Every command that changes Cloud Run carries the mark; the plan says it ran nothing.
    assert all(line.endswith(rollback.WRITE_MARK) for line in [deploy, run_deploy, *traffic])
    assert lines[-1] == "Plan only. Nothing was run."
    # The module imports no process API at all (the gate's plan-only class, test_cloud_write_gate.py).
    source = (REPO_ROOT / "scripts" / "rollback_by_digest.py").read_text(encoding="utf-8")
    assert "import subprocess" not in source and "os.system" not in source and "import os" not in source


def test_a_pre_v1_api_target_resets_asset_source_before_the_digest_deploy(tmp_path, run):
    # V1-R3-01: a pre-V-1 image refuses ASSET_SOURCE=mount at start-up in every environment, and step 1's
    # `gcloud run deploy --image` keeps the service's environment (ASSET_SOURCE=mount since V-1). A target whose record names
    # no asset_source is such an image, so the plan resets the setting first and checks /ready before the deploy.
    code, out, _ = run(tmp_path, [_record(0), _record(1), _record(2)], _manifest(CORPUS[1]))
    lines = out.splitlines()

    assert code == 0
    assert "  asset_source: not recorded (a pre-V-1 image: it refuses ASSET_SOURCE=mount, so step 0 comes first)" in lines
    reset = next(line for line in lines if line.startswith("0. "))
    assert reset.startswith("0. gcloud run services update qcai-api --update-env-vars ASSET_SOURCE=checkout ")
    assert reset.endswith(rollback.WRITE_MARK)
    confirm = lines[lines.index(reset) + 1]
    assert "/ready shows asset_source checkout and source_assets 0" in confirm and "before step 1" in confirm
    assert "needs no step 0" in confirm
    deploy = next(index for index, line in enumerate(lines) if line.startswith("1. python scripts/deploy_by_digest.py"))
    assert lines.index(reset) < deploy

    # A target recorded by a V-1 or later image reports asset_source and reads mount itself: no reset step.
    records = [_record(0), _record(1), _record(2)]
    records[1]["services"][0]["ready"]["asset_source"] = "mount"
    code, out, _ = run(tmp_path / "v1", records, _manifest(CORPUS[1]))
    assert code == 0 and "  asset_source: mount" in out.splitlines()
    assert not any(line.startswith("0. ") for line in out.splitlines()) and "ASSET_SOURCE=checkout" not in out
    # The frontend has no such setting.
    code, out, _ = run(tmp_path / "frontend", [_record(0), _record(1)], None, service="qcai-frontend")
    assert code == 0 and "asset_source" not in out and "ASSET_SOURCE" not in out


def test_deployment_records_keep_asset_source_for_the_rollback_plan():
    # The rollback plan reads asset_source from the target record (V1-R3-01), so a new record keeps it from /ready.
    spec = importlib.util.spec_from_file_location("deployment_record_for_rollback", REPO_ROOT / "scripts" / "deployment_record.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "asset_source" in module.READY_VERSION_KEYS
    assert module.ready_versions({"status": "ready", "asset_source": "mount"})["asset_source"] == "mount"
