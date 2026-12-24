"""Rollback by digest, plan only (plan G L1772, 13.6; Phase 11 design E2, E14e, E20). Offline, on synthetic records.

The plan targets the previous release's digest, corpus_version and configuration package sha256, refuses a record without
a digest and a target whose manifest approves a withdrawn item, refuses a qcai-api plan when the withdrawals file is
missing or not the PD-116 shape (slice 11-D: app.core.withdrawals), and prints its Cloud Run commands, each marked as a
cloud write, without running any. A split (canary) record is never a release (DI-198): as the newest record it is
refused, before it it is skipped, over the Phase 12 brief's three split sequences and the committed records. Records the
real writer makes when what serves is not known (scripts/deployment_record.py with only its gcloud and HTTP reads
stubbed) plan as the runbook states. The planner reads a qcai-api target manifest through corpus governance (R79-01,
SC-11D-32), so every target manifest here is the committed manifest with some approvals taken away and the
corpus_version its items compute; test_phase11_media_delivery.py holds the stale-copy regression.
"""

import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.core.manifest_v2 import compute_corpus_version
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


def _governed_manifests() -> tuple[dict, ...]:
    """Three target manifests that corpus governance reads (the planner reads --manifest through it: R79-01,
    SC-11D-32): the committed manifest with none, one and two of its approved items unapproved, each with the
    corpus_version its items compute."""
    committed = json.loads((REPO_ROOT / "corpus" / "public" / "manifest.json").read_text(encoding="utf-8"))
    approved = [item["id"] for item in committed["items"]
                if item["public_service"] is True and item["kind"] == "video" and item["plane"] == "public" and item["bound"]]
    manifests = []
    for count in range(3):
        manifest = copy.deepcopy(committed)
        for item in manifest["items"]:
            if item["id"] in approved[:count]:
                item["public_service"] = False
        manifest["corpus_version"] = compute_corpus_version(manifest["items"], manifest["span_scheme"])
        manifests.append(manifest)
    return tuple(manifests)


MANIFESTS = _governed_manifests()
CORPUS = tuple(manifest["corpus_version"] for manifest in MANIFESTS)
# The middle release's manifest (CORPUS[1]), the target of most tests below, approves APPROVED and not UNAPPROVED, which
# the manifest of CORPUS[0] approves.
_APPROVED_IDS = [[item["id"] for item in manifest["items"] if item["public_service"] is True] for manifest in MANIFESTS]
APPROVED = next(item for item in MANIFESTS[1]["items"] if item["kind"] == "video" and item["id"] in _APPROVED_IDS[1])
UNAPPROVED = next(item for item in MANIFESTS[0]["items"] if item["id"] in set(_APPROVED_IDS[0]) - set(_APPROVED_IDS[1]))


def _manifest(corpus_version: str) -> dict:
    """The governed target manifest whose corpus_version is `corpus_version` (one of CORPUS)."""
    return copy.deepcopy(MANIFESTS[CORPUS.index(corpus_version)])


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
    # A split or partial traffic route is no release at all (DI-198): skipped, never a target, so the plan targets the
    # release before it (test_a_split_record_is_never_a_release_and_the_target_skips_it).
    split, partial = _record(1), _record(1)
    split["services"][0]["traffic"][0]["percent"] = partial["services"][0]["traffic"][0]["percent"] = 50
    split["services"][0]["traffic"].append({**split["services"][0]["traffic"][0], "revision": "other"})
    for name, record in (("split", split), ("partial", partial)):
        code, out, err = run(tmp_path / name, [_record(0), record, _record(2)], _manifest(CORPUS[0]))
        assert (code, err) == (0, "") and "target 2026-11-10T000000Z.json" in out, name
    # Only one record: there is nothing to roll back to.
    code, _, err = run(tmp_path / "one", [_record(2)], _manifest(CORPUS[2]))
    assert code == 1 and "no record before" in err


def test_refuses_a_target_approving_a_withdrawn_item(tmp_path, run):
    records = [_record(0), _record(1), _record(2)]
    # PD-116 entries: one matched by its item id (another sha256), one by its sha256 (a re-ingest under another id).
    by_id = _withdrawals({"item_id": APPROVED["id"], "sha256": "6" * 64})
    by_sha256 = _withdrawals({"item_id": "re-ingested-document", "sha256": APPROVED["sha256"]})
    for name, withdrawals in (("by-id", by_id), ("by-sha256", by_sha256)):
        code, out, err = run(tmp_path / name, records, _manifest(CORPUS[1]), withdrawals)
        assert (code, out) == (1, "")
        assert f"Rollback refused: the target's manifest approves withdrawn item(s): {APPROVED['id']}" in err
    # A withdrawn item the target does not approve does not block it.
    code, out, _ = run(tmp_path / "unapproved", records, _manifest(CORPUS[1]), _withdrawals({"item_id": UNAPPROVED["id"]}))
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
    with pytest.raises(rollback.RollbackRefused, match="a qcai-api rollback needs the withdrawals list") as refused:
        rollback.load_withdrawals(tmp_path / "absent.json")
    # The refusal names the file once: the parser names it, missing or malformed, and the planner adds no name of its own.
    assert str(refused.value).count("absent.json") == 1
    (tmp_path / "malformed.json").write_text(json.dumps({"schema_version": "1.0", "withdrawals": "x"}), encoding="utf-8")
    with pytest.raises(rollback.RollbackRefused) as refused:
        rollback.load_withdrawals(tmp_path / "malformed.json")
    assert str(refused.value).count("malformed.json") == 1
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


def test_an_api_plan_has_the_check_of_the_startup_probe_before_the_digest_deploy(tmp_path, run):
    # LIVE-02: a digest deploy keeps the service's probe, and an image from before GET /startup never starts under a probe
    # of that route. No record holds the probe, so every qcai-api plan asks for it, whatever the target reports.
    records = [_record(0), _record(1), _record(2)]
    for name, asset_source in (("before-v1", None), ("v1", "mount")):
        if asset_source:
            records[1]["services"][0]["ready"]["asset_source"] = asset_source
        code, out, _ = run(tmp_path / name, records, _manifest(CORPUS[1]))
        lines = out.splitlines()
        assert code == 0
        (read,) = [index for index, line in enumerate(lines) if line.startswith("Before step 1, read the startup probe: ")]
        assert " gcloud run services describe qcai-api --project naylinnaung --region us-central1 --format=" in lines[read]
        assert "startupProbe" in lines[read] and rollback.WRITE_MARK not in lines[read]
        reset, reason, deploy = lines[read + 1:read + 4]
        assert reset.startswith("   Only when it shows httpGet with path /startup, set the TCP probe again: ")
        command = f"gcloud run services update qcai-api --no-traffic --startup-probe={rollback.TCP_PROBE}"
        assert f"{command} --project naylinnaung --region us-central1 --quiet  {rollback.WRITE_MARK}" in reset
        assert "never starts under that probe" in reason and "Step 2's second form keeps the target revision's own probe" in reason
        assert deploy.startswith("1. python scripts/deploy_by_digest.py")
        assert not any("startup" in line.lower() for line in lines[:read] if not line.startswith("   then confirm /ready"))
        # The runbook has the same command, so both ways lead to one probe.
        assert f"`{command}`" in (REPO_ROOT / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    code, out, _ = run(tmp_path / "frontend", [_record(0), _record(1)], None, service="qcai-frontend")
    assert code == 0 and "startup" not in out.lower()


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


def _split(incumbent: int, candidate: int, *, frontend: bool = True) -> dict:
    """A split (canary) record: the incumbent's release serving 90% of each service and the candidate's 10% (with frontend
    False, the API's alone). Its top-level commit is the incumbent's, as Phase 12 writes one (P2-12-D-44)."""
    record, canary = _record(incumbent), _record(candidate)
    for entry, other in zip(record["services"], canary["services"]):
        if entry["service"] == "qcai-api" or frontend:
            entry["traffic"] = [{**entry["traffic"][0], "percent": 90}, {**other["traffic"][0], "percent": 10}]
    return record


def test_a_split_record_is_never_a_release_and_the_target_skips_it(tmp_path, run):
    # DI-198 (P2-12-D-44) over the Phase 12 brief's three W12-07 split sequences: a record without one route serving 100%
    # of the service is never the current release (refused, as before) and never the target (skipped, and named).
    # 1. Two consecutive split records: the current release is ambiguous.
    code, out, err = run(tmp_path / "two-splits", [_record(0), _record(1), _split(1, 2), _split(1, 2)], _manifest(CORPUS[1]))
    assert (code, out) == (1, "")
    assert "the current release is ambiguous: 2026-11-13T000000Z.json, the newest deployment record, has no single serving digest" in err
    # 2. A split, then the candidate at 100%: the last single-100% release with another digest (the incumbent).
    code, out, err = run(tmp_path / "promoted", [_record(0), _record(1), _split(1, 2), _record(2)], _manifest(CORPUS[1]))
    assert (code, err) == (0, "")
    assert "target 2026-11-11T000000Z.json (the latest is 2026-11-13T000000Z.json)" in out and f"{IMAGE}@{DIGESTS[1]}" in out
    assert ("  skipped split record(s): 2026-11-12T000000Z.json (no single route serving 100% of qcai-api: a canary, never "
            "a release; DI-198)") in out.splitlines()
    # 3. A split, then the incumbent back at 100%: the release before the incumbent; the candidate is never named.
    code, out, err = run(tmp_path / "rolled-back", [_record(0), _record(1), _split(1, 2), _record(1)], _manifest(CORPUS[0]))
    assert (code, err) == (0, "") and "target 2026-11-10T000000Z.json" in out and f"{IMAGE}@{DIGESTS[0]}" in out
    assert DIGESTS[2] not in out
    # The frontend reads the same rule, per service: a split of the API alone is still a frontend release.
    code, out, _ = run(tmp_path / "frontend", [_record(0), _record(1), _split(1, 2), _record(2)], None, service="qcai-frontend")
    assert code == 0 and "target 2026-11-11T000000Z.json" in out and f"{FRONTEND_IMAGE}@{DIGESTS[1]}" in out
    code, out, _ = run(tmp_path / "api-only", [_record(0), _record(1), _split(1, 2, frontend=False), _record(2)], None,
                       service="qcai-frontend")
    assert code == 0 and "target 2026-11-12T000000Z.json" in out and "skipped split" not in out
    # The selection the plan and PD-123's retention share (release_pair) skips the split too.
    records = [(f"{number}.json", record) for number, record in enumerate([_record(0), _record(1), _split(1, 2), _record(1)])]
    (current, _), (previous, _) = rollback.release_pair(records, "qcai-api")
    assert (current, previous) == ("3.json", "0.json")


def _attempt(incumbent: int, candidate: int | None = None) -> dict:
    """A refused_attempt record (slice 11-E) whose traffic snapshot shows the incumbent's release alone, or the split of
    _split(incumbent, candidate) when a candidate is given (an attempt recorded while a canary served)."""
    record = _record(incumbent) if candidate is None else _split(incumbent, candidate)
    return {**record, "kind": "refused_attempt"}


def test_a_refused_attempt_taken_mid_canary_is_explained_by_the_split(tmp_path, run):
    # DI-198 (P2-12-D-44): the Phase 12 brief's sequence 3 (a split, then the incumbent back at 100%) with a refused
    # attempt recorded while the canary served, before or after the split record. Its snapshot shows exactly the split's
    # digests, and the candidate served beside the incumbent and was never released, so the split explains it.
    for order, history in (("attempt-first", [_record(0), _record(1), _attempt(1, 2), _split(1, 2), _record(1)]),
                           ("split-first", [_record(0), _record(1), _split(1, 2), _attempt(1, 2), _record(1)])):
        code, out, err = run(tmp_path / order, history, _manifest(CORPUS[0]))
        assert (code, err) == (0, ""), (order, err)
        assert "target 2026-11-10T000000Z.json" in out and f"{IMAGE}@{DIGESTS[0]}" in out and DIGESTS[2] not in out, order
    # An attempt that shows the candidate alone at 100%, which no deployment record released, is no split's: refused.
    code, out, err = run(tmp_path / "unrecorded", [_record(0), _record(1), _split(1, 2), _attempt(2), _record(1)],
                         _manifest(CORPUS[0]))
    assert (code, out) == (1, "")
    assert ("the previous release is ambiguous: 2026-11-13T000000Z.json (a refused attempt) shows a digest of qcai-api "
            "serving that no deployment record after 2026-11-10T000000Z.json records") in err
    # A split's digests explain only an attempt that shows exactly them: one that also shows a third digest is refused.
    third = _attempt(1, 2)
    third["services"][0]["traffic"].append({**_record(0)["services"][0]["traffic"][0], "percent": 5})
    code, out, _ = run(tmp_path / "third", [_record(0), _record(1), _split(1, 2), third, _record(1)], _manifest(CORPUS[0]))
    assert (code, out) == (1, "")


def test_a_refused_attempt_taken_mid_canary_of_the_frontend_is_explained_by_its_split(tmp_path, run):
    # DI-198 per service: the same sequences for qcai-frontend, whose split record covers the frontend too. The frontend's
    # plan reads no manifest.
    for order, history in (("attempt-first", [_record(0), _record(1), _attempt(1, 2), _split(1, 2), _record(1)]),
                           ("split-first", [_record(0), _record(1), _split(1, 2), _attempt(1, 2), _record(1)])):
        code, out, err = run(tmp_path / order, history, None, service="qcai-frontend")
        assert (code, err) == (0, ""), (order, err)
        assert "target 2026-11-10T000000Z.json" in out and f"{FRONTEND_IMAGE}@{DIGESTS[0]}" in out and DIGESTS[2] not in out, order
    code, out, err = run(tmp_path / "unrecorded", [_record(0), _record(1), _split(1, 2), _attempt(2), _record(1)], None,
                         service="qcai-frontend")
    assert (code, out) == (1, "")
    assert ("the previous release is ambiguous: 2026-11-13T000000Z.json (a refused attempt) shows a digest of qcai-frontend "
            "serving that no deployment record after 2026-11-10T000000Z.json records") in err
    third = _attempt(1, 2)
    third["services"][1]["traffic"].append({**_record(0)["services"][1]["traffic"][0], "percent": 5})
    code, out, _ = run(tmp_path / "third", [_record(0), _record(1), _split(1, 2), third, _record(1)], None, service="qcai-frontend")
    assert (code, out) == (1, "")
    # A split of the API alone is a frontend release, never a frontend split: it explains no frontend attempt that shows
    # the candidate's frontend digest.
    code, out, err = run(tmp_path / "api-split", [_record(0), _record(1), _split(1, 2, frontend=False), _attempt(1, 2), _record(1)],
                         None, service="qcai-frontend")
    assert (code, out) == (1, "") and "(a refused attempt) shows a digest of qcai-frontend serving" in err


def test_a_record_whose_traffic_was_not_read_is_no_canary(tmp_path, run):
    # DI-198 skips a true split only: some route serving above 0% and no single route at 100% (is_split). An entry whose
    # traffic was not read, or with nothing serving, is no canary: it stays the target and is refused for its missing
    # digest, as before DI-198, and the plan never names it a split.
    unread, idle = _record(1), _record(1)
    unread["services"][0]["traffic"] = []
    idle["services"][0]["traffic"] = [{**idle["services"][0]["traffic"][0], "percent": 0}]
    for name, middle in (("unread", unread), ("idle", idle)):
        code, out, err = run(tmp_path / name, [_record(0), middle, _record(2)], _manifest(CORPUS[0]))
        assert (code, out) == (1, ""), name
        assert "Rollback refused: 2026-11-11T000000Z.json records no serving image digest for qcai-api" in err, name
    assert not rollback.is_split(unread, "qcai-api") and not rollback.is_split(idle, "qcai-api")
    assert rollback.is_split(_split(1, 2), "qcai-api") and not rollback.is_split(_record(1), "qcai-api")
    # The selection PD-123's retention shares chooses it too, never skipping to the release before it; the plan above and
    # stage_assets.release_manifests (no single route serving 100%) then refuse it.
    pair = rollback.release_pair([("0.json", _record(0)), ("1.json", unread), ("2.json", _record(2))], "qcai-api")
    assert (pair[0][0], pair[1][0]) == ("2.json", "1.json")


def test_after_an_unread_record_a_plan_needs_a_release_and_a_newer_one_of_another_digest(tmp_path, run):
    # P2-12-D-44 amendment (2): a record whose traffic was not read is no canary (DI-198), so it stays a candidate target
    # and is refused for its missing digest. One later record, whatever it serves, does not lift the stop; a release after
    # it and a newer release of another digest do (the newer is the current release and the older the target).
    unread = _record(1)
    unread["services"][0]["traffic"] = []
    for name, history in (("same", [_record(0), _record(1), unread, _record(1)]),
                          ("other", [_record(0), _record(1), unread, _record(2)]),
                          ("re-recorded", [_record(0), _record(1), unread, _record(1), _record(1)])):
        code, out, err = run(tmp_path / name, history, _manifest(CORPUS[1]))
        assert (code, out) == (1, ""), name
        assert "Rollback refused: 2026-11-12T000000Z.json records no serving image digest for qcai-api" in err, name
    code, out, err = run(tmp_path / "two", [_record(0), _record(1), unread, _record(1), _record(2)], _manifest(CORPUS[1]))
    assert (code, err) == (0, "") and "target 2026-11-13T000000Z.json (the latest is 2026-11-14T000000Z.json)" in out
    code, out, err = run(tmp_path / "newest", [_record(0), _record(1), unread], _manifest(CORPUS[1]))
    assert (code, out) == (1, "") and "the current release is ambiguous: 2026-11-12T000000Z.json" in err
    # The runbook states exactly this, and that a split with a digestless revision is read otherwise (the test below).
    runbook = " ".join((REPO_ROOT / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8").split())
    assert ("When its traffic is unread, or its one revision serving 100% has no digest, it is no canary (DI-198), any more "
            "than a record with nothing serving: it stays a candidate target, and the plan is refused for its missing digest. "
            "One later record, whatever it serves, does not lift that stop: a plan is possible again only once, after it, one "
            "deployment record releases a digest and a newer one releases another (the newer is then the current release "
            "and the older the target; P2-12-D-44 amendment (2)). When it is a split (two or more revisions serve and none "
            "serves 100%) in which a serving revision has no digest, it is a canary (DI-198): the planner skips it and names "
            "it, as any split, so one later release lifts the stop. After releases of digests A and B, the split and then a "
            "release of B plan to A; the split and then a release of C plan to B.") in runbook
    assert "until a later record states what serves" not in runbook
    assert "Once later records follow it, it is no canary (DI-198)" not in runbook


def _verified(index: int) -> dict:
    """A verified, bound provenance result for DIGESTS[index] at COMMITS[index] (the contract deployment_record.py reads)."""
    return {"digest": DIGESTS[index], "commit": COMMITS[index], "verification": "fields_verified", "refusal_reason": None,
            "binding": "bound", "owner_exception": None, "signature": "not_verified_od3", "builder": None, "source": None}


def _written_history(tmp_path: Path, monkeypatch, capsys, history: list[tuple[int, list | None, int]]) -> list[str]:
    """Records written by scripts/deployment_record.py, the real writer, with only its gcloud and HTTP reads stubbed
    (gcloud_json and urllib.request.urlopen). Each record is (the release index whose commit and /ready it reports, its
    qcai-api routes as (digest index or None, percent) or None when gcloud fails, the index of its verified result or
    None). The record names, oldest first."""
    spec = importlib.util.spec_from_file_location("deployment_record_for_unknown_traffic", REPO_ROOT / "scripts" / "deployment_record.py")
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    tmp_path.mkdir(parents=True, exist_ok=True)
    directory = tmp_path / "records"
    for number, (index, routes, result) in enumerate(history):
        revisions = {f"qcai-api-{number:03d}{slot}-abc": route for slot, route in enumerate(routes or [])}

        def gcloud_json(arguments, routes=routes, revisions=revisions):
            if routes is None:
                raise subprocess.CalledProcessError(1, ["gcloud", *arguments])
            if arguments[:3] == ["run", "services", "describe"]:
                return {"metadata": {"name": arguments[3]}, "status": {"url": "https://qcai-api.example.test", "traffic": [
                    {"revisionName": name, "percent": percent} for name, (_, percent) in revisions.items()]}}
            assert arguments[:3] == ["run", "revisions", "describe"], arguments
            digest = revisions[arguments[3]][0]
            return {"metadata": {"name": arguments[3], "creationTimestamp": "2026-12-05T00:00:00Z"},
                    "status": {} if digest is None else {"imageDigest": f"{IMAGE}@{DIGESTS[digest]}"}}

        def urlopen(request, timeout, index=index):
            body = {"status": "ok", "commit": COMMITS[index]} if request.full_url.endswith("/health") else {
                "status": "ready", "commit": COMMITS[index], "corpus_version": CORPUS[index], "config_package_sha256": CONFIG[index]}
            return io.BytesIO(json.dumps(body).encode("utf-8"))

        monkeypatch.setattr(writer, "gcloud_json", gcloud_json)
        monkeypatch.setattr(writer.urllib.request, "urlopen", urlopen)
        arguments = ["--commit", COMMITS[index], "--service", "qcai-api=https://api.example.test", "--backup-id", "1764000000000",
                     "--write", str(directory)]
        if result is not None:
            (tmp_path / "result.json").write_text(json.dumps(_verified(result)), encoding="utf-8")
            arguments += ["--provenance-result", str(tmp_path / "result.json")]
        writer.main(arguments)
    capsys.readouterr()
    names = sorted(path.name for path in directory.glob("*.json"))
    assert len(names) == len(history)
    return names


def test_records_the_writer_makes_of_unknown_traffic_plan_as_the_runbook_states(tmp_path, monkeypatch, capsys):
    # P2-12-D-44 amendment (2) and DI-198 over records the real writer makes when what qcai-api serves is not known and a
    # verified result names the candidate (index 2; a record with nothing serving has none, since the writer refuses a
    # verified result no known traffic serves): each is a deployment record that shows no serving digest. Unread
    # traffic, a lone digestless revision at 100% and nothing serving stay candidate targets, so one later record, of either
    # digest, still refuses the plan; a split in which a revision has no digest is a canary, skipped and named, so one later
    # release plans: to the release before the incumbent when the incumbent is back, to the incumbent when the candidate is.
    release = [(0, [(0, 100)], 0), (1, [(1, 100)], 1)]
    unknown = {"unread": (1, None, 2), "digestless": (1, [(None, 100)], 2), "idle": (1, [(1, 0), (2, 0)], None),
               "split": (1, [(1, 90), (None, 10)], 2)}
    for name, middle in unknown.items():
        for later in (1, 2):
            directory = tmp_path / f"{name}-{later}"
            names = _written_history(directory, monkeypatch, capsys, [*release, middle, (later, [(later, 100)], later)])
            records = rollback.load_records(directory / "records")
            written = records[2][1]
            assert (written["kind"], written["record_version"], written["ok"]) == ("deployment", 4, False), name
            assert rollback.serving_digest(written, "qcai-api") is None and written["attempts"] == [], name
            (directory / "withdrawals.json").write_text(EMPTY_FILE_TEXT, encoding="utf-8")
            target = 0 if later == 1 else 1
            (directory / "manifest.json").write_text(json.dumps(_manifest(CORPUS[target])), encoding="utf-8")
            code = rollback.main(["--service", "qcai-api", "--records", str(directory / "records"), "--withdrawals",
                                  str(directory / "withdrawals.json"), "--manifest", str(directory / "manifest.json")])
            out, err = capsys.readouterr()
            if name == "split":
                assert (code, err) == (0, ""), (name, later)
                assert f"target {names[target]} (the latest is {names[3]})" in out and f"{IMAGE}@{DIGESTS[target]}" in out
                assert f"  skipped split record(s): {names[2]} (no single route serving 100% of qcai-api" in out
            else:
                assert (code, out) == (1, ""), (name, later)
                assert f"Rollback refused: {names[2]} records no serving image digest for qcai-api" in err, (name, later)
        # As the newest deployment record, each leaves the current release ambiguous.
        directory = tmp_path / f"{name}-newest"
        names = _written_history(directory, monkeypatch, capsys, [*release, middle])
        (directory / "withdrawals.json").write_text(EMPTY_FILE_TEXT, encoding="utf-8")
        (directory / "manifest.json").write_text(json.dumps(_manifest(CORPUS[1])), encoding="utf-8")
        code = rollback.main(["--service", "qcai-api", "--records", str(directory / "records"), "--withdrawals",
                              str(directory / "withdrawals.json"), "--manifest", str(directory / "manifest.json")])
        assert code == 1 and f"the current release is ambiguous: {names[2]}" in capsys.readouterr().err, name


def test_a_split_record_after_paid_request_protection_still_refuses_an_api_plan(tmp_path, run):
    # DI-198 changes which record is the target, not PR #71's paid-dispatch rule: from the target on, a split record cannot
    # show one verified mode (no single revision serves), so a qcai-api plan across a canary stays refused and the API's
    # rollback is the revision-name one (infra/cloudrun/deployment.md); without the split the same history plans.
    def protected(record: dict) -> dict:
        api = record["services"][0]
        revision = api["traffic"][0]["revision"]
        api["health"] = {"status": "ok", "commit": api["ready"]["commit"], "tutor_submission_keys": "uuidv7"}
        api["ready"]["revision"] = revision
        return record

    code, out, _ = run(tmp_path / "plain", [protected(_record(0)), protected(_record(1)), protected(_record(2))], _manifest(CORPUS[1]))
    assert code == 0 and "target 2026-11-11T000000Z.json" in out
    history = [protected(_record(0)), protected(_record(1)), protected(_split(1, 2)), protected(_record(2))]
    code, out, err = run(tmp_path / "canary", history, _manifest(CORPUS[1]))
    assert (code, out) == (1, "") and "Rollback refused: paid-request protection: " in err
    assert "2026-11-12T000000Z.json: uuidv7, not verified" in err


def test_over_the_committed_records_a_release_is_never_a_split_record():
    # DI-198 over the real deploy/records: at every point of each service's history the planner's selection (release_pair)
    # is two records that each have one route serving 100%, the previous with another digest, or a refusal. Every record
    # committed when DI-198 was built is a single-100% record, so the skip changed no plan (checked then against the
    # planner before DI-198: the same target or refusal at every point, both services).
    records = rollback.load_records(REPO_ROOT / "deploy" / "records")
    scopes = {(record.get("project"), record.get("region")) for _name, record in records}
    chosen = 0
    for (project, region), service in [(scope, service) for scope in sorted(scopes, key=str) for service in rollback.SERVICES]:
        for end in range(1, len(records) + 1):
            history = rollback.scoped_records(records[:end], service, project, region)
            try:
                (_, current), (_, previous) = rollback.release_pair(history, service)
            except rollback.RollbackRefused:
                continue
            assert rollback.serving_route(current, service) and rollback.serving_route(previous, service)
            assert rollback.serving_digest(previous, service) != rollback.serving_digest(current, service)
            chosen += 1
    assert chosen > 0
