"""Exercise the freeze with synthetic histories and the committed release-record formats."""

from datetime import datetime, timedelta
from hashlib import sha1
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_phase12_stage_order import ORDER, SERVICE, TARGET, _record


ROOT = Path(__file__).resolve().parents[3]
SAMPLES = ROOT / "docs/evaluation/phase12"
CLEAR = "2026-11-01T000004Z.freeze-clearance"


def _event(second, stage="canary", outcome="rolled_back", release=2, service=SERVICE):
    stamp = f"2026-11-01T00:00:{second:02}Z"
    document = _record(stage, outcome=outcome, stamp=stamp)
    entry = document["services"][0]
    entry["service"] = service
    for key, row, number in zip(("candidate", "incumbent"), entry["traffic"], (release, 1)):
        rev = f"{service}-{number:05}-{'new' if key == 'candidate' else 'old'}"
        entry["stage"][key]["revision"] = row["revision"] = rev
        row["image_digest"] = row["image_digest"].replace("/qcai-api@", f"/{service}@")
    return {stamp.replace(":", "") + ".json": json.dumps(document)}


def _pin(files):
    # Independent Git tree encoding, including modes and sorted names.
    entries = []
    for name, source in sorted(files.items()):
        blob = source.encode()
        oid = sha1(b"blob %d\0" % len(blob) + blob).digest()
        entries.append(b"100644 " + name.encode() + b"\0" + oid)
    body = b"".join(entries)
    return sha1(b"tree %d\0" % len(body) + body).hexdigest()


def _cli(monkeypatch, capsys, files, action="canary", service=SERVICE, *, pin=None, extra=None):
    from scripts import rollout_stage

    packet = {"record_files": files} | (extra or {})
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(packet)))
    args = ["--check-freeze", "--action", action, "--service", service, "--records-tree", pin or _pin(files)]
    rc = rollout_stage.main(args)
    result = json.loads(capsys.readouterr().out)
    assert rc == int(bool(result["problems"]))
    assert result["promotion_authorized"] is False
    return result


def _clearing():
    return {CLEAR: (SAMPLES / CLEAR).read_text(encoding="utf-8")}


def test_plan_l_two_consecutive_canary_rollbacks_freeze_new_canaries_until_cleared(monkeypatch, capsys):
    first, second = _event(1), _event(3, release=3)
    for files, count in ((first, 1), (second | first, 2), (first | second | _clearing(), 0)):
        result = _cli(monkeypatch, capsys, files)
        assert result["consecutive_rollbacks"] == count
        assert result["frozen"] is (count == 2)
        assert bool(result["problems"]) is (count == 2)


@pytest.mark.parametrize("action", ["rollback", "safe-kill-switch", "fix-forward", "shadow", "internal", "opt-in-cohort"])
def test_plan_l_a_rollback_is_never_refused_by_the_freeze(monkeypatch, capsys, action):
    result = _cli(monkeypatch, capsys, {}, action=action, pin="unavailable")
    assert result["problems"] == [] and result["frozen"] is None


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_freeze_is_per_service_and_latched_until_a_clearance(monkeypatch, capsys, service):
    other = "qcai-frontend" if service == SERVICE else SERVICE
    records = _event(1, service=service) | _event(2, service=other) | _event(3, service=service, release=3)
    records.update(_event(4, "production", "passed", release=4, service=service))
    assert _cli(monkeypatch, capsys, records, "production", service)["frozen"] is True
    assert _cli(monkeypatch, capsys, records, "canary", other)["consecutive_rollbacks"] == 1


@pytest.mark.parametrize(("stage", "outcome", "expected"), [
    ("production", "passed", 1), ("canary", "passed", 2), ("production", "held", 2),
    ("internal", "rolled_back", 2), ("canary", "rolled_back", 3),
])
def test_only_a_successful_promotion_breaks_the_pre_freeze_streak(monkeypatch, capsys, stage, outcome, expected):
    records = _event(1) | _event(2, stage, outcome, release=3) | _event(3, release=4)
    assert _cli(monkeypatch, capsys, records)["consecutive_rollbacks"] == expected


def test_repeat_snapshots_count_once_and_a_restarted_attempt_can_count_again(monkeypatch, capsys):
    both = _event(1) | _event(2)
    assert _cli(monkeypatch, capsys, both)["consecutive_rollbacks"] == 1
    retry = both | _event(3, "shadow", "passed") | _event(4)
    assert _cli(monkeypatch, capsys, retry)["frozen"] is True


@pytest.mark.parametrize("outcome", ["passed", "held"])
def test_an_observed_new_ten_percent_split_proves_a_second_attempt(monkeypatch, capsys, outcome):
    name, text = next(iter(_event(2, "canary", "passed").items()))
    stage = json.loads(text)
    stage["services"][0]["stage"]["outcome"] = outcome
    records = _event(1) | {name: json.dumps(stage)} | _event(3)
    assert _cli(monkeypatch, capsys, records)["frozen"] is True


def test_previous_stage_label_cannot_hide_a_live_canary_rollback(monkeypatch, capsys):
    files = {}
    for split, release in ((1, 2), (4, 3)):
        name, source = next(iter(_event(split, "canary", "passed", release=release).items()))
        record = json.loads(source)
        record["services"][0]["stage"]["outcome"] = "held"
        files[name] = json.dumps(record)
        files.update(_event(split + 1, "opt-in-cohort", release=release))
        files.update(_event(split + 2, "opt-in-cohort", release=release))
    result = _cli(monkeypatch, capsys, files)
    assert result["consecutive_rollbacks"] == 2 and result["frozen"] is True


def test_production_pass_after_rollback_requires_a_new_attempt(monkeypatch, capsys):
    files = _event(1) | _event(2, "production", "passed") | _event(3, release=3)
    result = _cli(monkeypatch, capsys, files)
    assert result["frozen"] is None
    assert result["problems"] == ["promotion follows a rollback without a new stage attempt"]


@pytest.mark.parametrize("clearance", [False, True])
def test_deployment_and_clearance_suffixes_must_match_their_kind(monkeypatch, capsys, clearance):
    files = _event(1) | _event(3, release=3)
    if clearance:
        files[CLEAR.replace(".freeze-clearance", ".json")] = _clearing()[CLEAR]
    else:
        name, source = next(iter(_event(4, "production", "passed").items()))
        files[name.replace(".json", ".freeze-clearance")] = source
    result = _cli(monkeypatch, capsys, files)
    assert result["frozen"] is None
    assert result["problems"] == ["clearance and deployment record types differ"]


def test_inconclusive_rollback_counts_and_stale_clearance_cannot_clear_a_later_rollback(monkeypatch, capsys):
    first = _event(1)
    name, text = next(iter(_event(3, release=3).items()))
    stage = json.loads(text)
    stage["services"][0]["stage"]["reason"] = "inconclusive_soak"
    history = first | {name: json.dumps(stage)}
    assert _cli(monkeypatch, capsys, history)["trigger_record"] == name
    later = _event(5, release=4)
    old_clear = json.loads(_clearing()[CLEAR])
    old_clear["recorded_utc"] = "2026-11-01T00:00:06Z"
    history.update(later | {CLEAR.replace("04Z", "06Z"): json.dumps(old_clear)})
    assert _cli(monkeypatch, capsys, history)["trigger_record"] == next(iter(later))


def test_legacy_records_are_readable_but_cannot_break_a_streak(monkeypatch, capsys):
    legacy = {"recorded_utc": "2026-11-01T00:00:02Z", "services": [{"service": SERVICE}]}
    base = _event(1) | _event(3, release=3)
    for version in (1, 2, 3):
        history = base | {"2026-11-01T000002Z.json": json.dumps(legacy | {"record_version": version})}
        assert _cli(monkeypatch, capsys, history)["frozen"] is True


def test_a_refused_attempt_cannot_change_or_poison_later_deployment_history(monkeypatch, capsys):
    name, source = next(iter(_event(2, "production", "passed", release=4).items()))
    refused = json.loads(source) | {"kind": "refused_attempt", "ok": False}
    files = _event(1) | {name: json.dumps(refused)} | _event(3, release=3)
    result = _cli(monkeypatch, capsys, files)
    assert result["frozen"] is True and result["consecutive_rollbacks"] == 2


def test_an_unattributable_stage_cannot_be_counted_as_no_rollback(monkeypatch, capsys):
    name, source = next(iter(_event(2).items()))
    row = json.loads(source)
    del row["services"][0]["service"]
    result = _cli(monkeypatch, capsys, _event(1) | {name: json.dumps(row)})
    assert result["problems"] and result["frozen"] is None


def test_unfrozen_canary_entry_still_requires_the_ladder_in_the_trusted_history(monkeypatch, capsys):
    from scripts import rollout_stage

    complete = {}
    for index, stage in enumerate(ORDER[:3], 1):
        complete.update(_event(index, stage, "passed"))
    claim = [json.loads(s) for s in complete.values()]
    for files, expected in ((complete, 0), (_event(1, "shadow", "passed"), 1)):
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"record_files": files, "stage_records": claim})))
        args = ["--check-stage-order", "--stage", "canary", "--service", SERVICE, "--environment", "development",
                "--revision", TARGET["revision"], "--commit", TARGET["commit"], "--digest", TARGET["digest"],
                "--records-tree", _pin(files)]
        assert rollout_stage.main(args) == expected
        result = json.loads(capsys.readouterr().out)
        assert not result["freeze"]["frozen"] and result["promotion_authorized"] is False


@pytest.mark.parametrize("fault", ["omit", "edit", "rename", "packet_pin", "duplicate_json", "future", "bad_traffic"])
def test_untrustworthy_freeze_history_holds(monkeypatch, capsys, fault):
    files = _event(1, "production", "passed")
    name, source = next(iter(files.items()))
    pin = _pin(files)
    if fault == "omit":
        files.clear()
    elif fault == "edit":
        files[name] += " "
    elif fault == "rename":
        files = {name.replace("01Z", "02Z"): source}
    elif fault == "packet_pin":
        pin = "missing"
    elif fault == "duplicate_json":
        files[name] = source.replace('"ok": true', '"ok": false, "ok": true')
        pin = _pin(files)
    elif fault == "future":
        files = {name.replace("2026", "2099"): source.replace("2026", "2099")}
        pin = _pin(files)
    else:
        deployment = json.loads(source)
        traffic = deployment["services"][0]["traffic"]
        traffic[0]["percent"], traffic[1]["percent"] = 90, 10
        files[name] = json.dumps(deployment)
        pin = _pin(files)
    assert _cli(monkeypatch, capsys, files, pin=pin, extra={"records_tree": _pin(files)})["problems"]


@pytest.mark.parametrize(("field", "value"), [("clears", "2026-11-01T000001Z.json"), ("owner_role", "Reviewer"),
                                             ("service", "qcai-frontend"), ("decision", ""), ("recorded_utc", "2026-11-01T00:00:00Z")])
def test_only_a_dated_owner_clearance_for_this_freeze_reopens_canaries(monkeypatch, capsys, field, value):
    clear = json.loads(_clearing()[CLEAR])
    clear[field] = value
    records = _event(1) | _event(3, release=3) | {CLEAR: json.dumps(clear)}
    assert _cli(monkeypatch, capsys, records)["problems"]


@pytest.mark.parametrize("explicit_stage", [False, True])
def test_stage_order_cli_checks_the_entire_committed_history_before_a_new_canary(monkeypatch, capsys, explicit_stage):
    from scripts import rollout_stage

    files = _event(1, release=3) | _event(2, release=4)
    ladder = []
    for index, stage in enumerate(ORDER[:3], 3):
        row = _event(index, stage, "passed")
        ladder.append(json.loads(next(iter(row.values()))))
        files.update(row)
    args = ["--check-stage-order", "--environment", "development", "--service", SERVICE,
            "--revision", TARGET["revision"], "--commit", TARGET["commit"], "--digest", TARGET["digest"]]
    if explicit_stage:
        args.extend(["--stage", "canary"])
    for extra in ([], ["--records-tree", _pin(files)]):
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"stage_records": ladder, "record_files": files})))
        assert rollout_stage.main([*args, *extra]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["problems"] and result["promotion_authorized"] is False
        if extra:
            assert result["freeze"]["frozen"] is True
            assert "rollback_freeze" in result["conditions"]


def test_shadow_stage_cannot_accept_an_invalid_committed_records_tree(monkeypatch, capsys):
    from scripts import rollout_stage

    files = _event(1)
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"record_files": files})))
    args = ["--check-stage-order", "--stage", "shadow", "--environment", "development", "--service", SERVICE,
            "--revision", TARGET["revision"], "--commit", TARGET["commit"], "--digest", TARGET["digest"],
            "--records-tree", "f" * 40]
    assert rollout_stage.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["freeze"]["problems"] == ["deployment history differs from the trusted records tree"]


@pytest.fixture(scope="module")
def committed_records():
    tree = subprocess.check_output(["git", "rev-parse", "HEAD:deploy/records"], cwd=ROOT).decode().strip()
    paths = subprocess.check_output(["git", "ls-tree", "--name-only", tree], cwd=ROOT).decode().splitlines()
    files = {name: subprocess.check_output(["git", "cat-file", "blob", f"{tree}:{name}"], cwd=ROOT).decode()
             for name in paths}
    records = [json.loads(source) for name, source in files.items() if name.endswith(".json")]
    assert len(records) >= 16
    assert {1, 2, 3} <= {row.get("record_version", 1) for row in records}
    assert any(row.get("kind") == "refused_attempt" for row in records)
    assert any(route.get("image_digest") is None for record in records for service in record["services"]
               for route in service.get("traffic", []))
    return tree, files


def _expected_freeze(files, service):
    """Independent count of completed attempts since the last pass or applicable clearance."""
    streak, trigger = [], None
    completed, exposed = set(), set()
    for name, text in sorted(files.items()):
        record = json.loads(text)
        if record.get("kind") == "canary_freeze_clearance":
            if record.get("service") == service and trigger and record.get("clears") == trigger:
                streak.clear()
                trigger = None
            continue
        for row in record.get("services", []):
            if row.get("service") != service or "stage" not in row:
                continue
            stage = row["stage"]
            step, outcome, candidate = stage["name"], stage["outcome"], stage["candidate"]
            revision = candidate["revision"]
            if step == "shadow" and outcome == "passed":
                completed.discard(revision)
                exposed.discard(revision)
            if step == "canary" and candidate["percent"] == 10:
                exposed.add(revision)
                completed.discard(revision)
            if revision in completed:
                continue
            if outcome == "rolled_back" and (step in ("canary", "production") or revision in exposed):
                streak.append(name)
                if len(streak) >= 2:
                    trigger = name
            elif step == "production" and outcome == "passed":
                if not trigger:
                    streak.clear()
            else:
                continue
            completed.add(revision)
            exposed.discard(revision)
    return len(streak), trigger


def _through_full_release(rollback, records, service):
    """Prove the planner refuses a live split before exercising its last complete release."""
    deployments = [(i, name, row) for i, (name, row) in enumerate(records)
                   if rollback.record_kind(name, row) == "deployment"]
    _, name, newest = deployments[-1]
    if not rollback.is_split(newest, service):
        return records
    with pytest.raises(rollback.RollbackRefused) as refused:
        rollback.release_pair(records, service)
    assert str(refused.value) == (f"the current release is ambiguous: {name}, the newest deployment record, "
                                  f"has no single serving digest for {service}")
    end = next(i for i, _, row in reversed(deployments) if rollback.serving_route(row, service))
    return records[:end + 1]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_phase12_readers_accept_the_committed_v1_to_v3_records(monkeypatch, capsys, committed_records, service):
    from scripts import rollout_stage

    tree, files = committed_records
    count, trigger = _expected_freeze(files, service)
    for stage in ("canary", "production"):
        result = _cli(monkeypatch, capsys, files, pin=tree, service=service, action=stage)
        assert result["consecutive_rollbacks"] == count and result["trigger_record"] == trigger
        assert result["frozen"] is (trigger is not None)
        assert result["problems"] == (["service frozen after consecutive canary rollbacks"] if trigger else [])
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"record_files": files})))
    args = ["--check-stage-order", "--stage", "shadow", "--environment", "development", "--service", service,
            "--revision", f"{service}-00123-test", "--commit", TARGET["commit"], "--digest", TARGET["digest"],
            "--records-tree", tree]
    assert rollout_stage.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["next_stage"] == "shadow" and not result["problems"]


@pytest.fixture
def release_directory(committed_records, tmp_path):
    _, files = committed_records
    directory = tmp_path / "deploy" / "records"
    directory.mkdir(parents=True)
    for name, source in files.items():
        (directory / name).write_bytes(source.encode())
    return directory


def _add_clearance(directory, monkeypatch):
    # Put the clearance last in filename order so that a newest-file reader would encounter it.
    import builtins
    import io

    newest = max(path.name for path in directory.glob("*.json"))
    stamp = datetime.strptime(newest.split("Z", 1)[0], "%Y-%m-%dT%H%M%S") + timedelta(seconds=1)
    clearance = directory / stamp.strftime("%Y-%m-%dT%H%M%SZ.freeze-clearance")
    document = json.loads(_clearing()[CLEAR])
    document["recorded_utc"] = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    clearance.write_text(json.dumps(document), encoding="utf-8")

    def checked(opener):
        def open_record(file, *args, **kwargs):
            if isinstance(file, (str, Path)) and Path(file) == clearance:
                pytest.fail("a deployment reader opened a Phase 12 clearance")
            return opener(file, *args, **kwargs)

        return open_record

    monkeypatch.setattr(io, "open", checked(io.open))
    monkeypatch.setattr(builtins, "open", checked(builtins.open))


def _release_pairs(directory):
    from scripts import rollback_by_digest as rollback

    records = rollback.load_records(directory)
    pairs = {}
    for service in rollback.SERVICES:
        scoped = rollback.scoped_records(records, service, rollback.DEFAULT_PROJECT, rollback.DEFAULT_REGION)
        pairs[service] = rollback.release_pair(_through_full_release(rollback, scoped, service), service)
    return records, pairs


def test_existing_record_readers_ignore_the_phase12_clearance(release_directory, monkeypatch):
    from scripts import rollback_by_digest as rollback, synthetic_probe

    def read():
        records, pairs = _release_pairs(release_directory)
        expected = {}
        for service, (current, previous) in pairs.items():
            name, record = current
            expected[service] = (name, rollback.service_commit(name, record, service))
            assert rollback.serving_digest(record, service) != rollback.serving_digest(previous[1], service)
        assert synthetic_probe.release_commits(release_directory) == expected
        return records, pairs, synthetic_probe.latest_record(release_directory)

    before = read()
    _add_clearance(release_directory, monkeypatch)
    assert read() == before
    assert [p.name for p in sorted(release_directory.glob("*.json"))] == [name for name, _ in before[0]]


def test_inherited_record_guards_ignore_the_phase12_clearance(release_directory, tmp_path, monkeypatch):
    import test_deployment_pipeline as deployment
    import test_phase11_operations_docs as operations
    import test_rollback_by_digest as rollback

    # These guards locate their own scripts and runbook relative to REPO_ROOT.
    for name in ("scripts/rollback_by_digest.py", "infra/cloudrun/deployment.md"):
        copy = tmp_path / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes((ROOT / name).read_bytes())
    for module in (deployment, operations, rollback):
        monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    _add_clearance(release_directory, monkeypatch)
    deployment.test_the_committed_2026_11_18_record_stays_readable()
    operations.test_dr_runbook_names_rpo_rto_cadence_count_before_boot_erasure_gate_teardown_and_repoint()
    rollback.test_over_the_committed_records_a_release_is_never_a_split_record()


def test_pd123_readers_ignore_the_phase12_clearance(release_directory, tmp_path, monkeypatch):
    import os

    from scripts import check_asset_store, rollback_by_digest as rollback, stage_assets

    import shutil

    history, pairs = _release_pairs(release_directory)
    scope = rollback.DEFAULT_PROJECT, rollback.DEFAULT_REGION
    scoped = rollback.scoped_records(history, "qcai-api", *scope)
    prefix = _through_full_release(rollback, scoped, "qcai-api")
    directory = release_directory
    if len(prefix) < len(scoped):
        directory = tmp_path / "last-full"
        directory.mkdir()
        for name, _ in prefix:
            shutil.copyfile(release_directory / name, directory / name)
    releases = (directory, *scope)
    paths = []
    for name, record in pairs["qcai-api"]:
        commit = rollback.service_commit(name, record, "qcai-api")
        result = subprocess.run(["git", "cat-file", "blob", f"{commit}:corpus/public/manifest.json"],
                                cwd=ROOT, capture_output=True, timeout=60)
        if result.returncode:
            shallow = subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT)
            if shallow.strip() != b"true" or os.environ.get("QCAI_REQUIRE_BASE_COMPARISON") == "1":
                pytest.fail(f"missing historical release manifest for {commit}")
            pytest.skip("historical release manifests unavailable in shallow checkout")
        path = tmp_path / name
        path.write_bytes(result.stdout)
        paths.append(path)

    def read():
        current, previous, lines = stage_assets.bound_manifests(*paths, releases)
        for (name, record), manifest in zip(pairs["qcai-api"], (current, previous), strict=True):
            assert manifest.corpus_version == rollback.recorded_corpus_version(record, "qcai-api")
            assert any(name in line for line in lines)
        listing = {f"media/sha256/{item.sha256}" for item in current.videos}
        findings, report = check_asset_store.store_findings(listing, *paths, rollback.DEFAULT_WITHDRAWALS, releases)
        assert not findings
        assert all(line in report for line in lines)
        return lines, report

    before = read()
    _add_clearance(directory, monkeypatch)
    assert read() == before


def test_shadow_rollback_after_completed_production_is_not_a_second_canary_attempt(monkeypatch, capsys):
    files = (_event(1, "canary", "passed") | _event(2, "production", "passed")
             | _event(3, "shadow", "rolled_back") | _event(4, release=3))
    report = _cli(monkeypatch, capsys, files)
    assert report["consecutive_rollbacks"] == 1 and not report["frozen"]
