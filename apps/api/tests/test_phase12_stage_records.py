"""Phase 12 stage evidence, including the real recorder, historical readers and PD-265 replay."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys

import pytest

from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
from app.services.rollout import rollback_freeze, stage_order
from app.services.rollout.cohort import cohort_observation
from app.services.rollout.stages import IMAGE_REGISTRY
from scripts import deployment_record as writer, rollback_by_digest as planner, rollout_stage, synthetic_probe


ROOT = Path(__file__).resolve().parents[3]
SERVICE = "qcai-api"
WEB = "qcai-frontend"
REPO = "https://github.com/example/qcai-studio"
SBOM = "sha256:" + "c" * 64
START = datetime(2026, 1, 1, tzinfo=UTC)
NOW = START + timedelta(days=10)
SIDES = ("candidate", "incumbent")
EARLY = ("shadow", "internal", "opt-in-cohort")


@pytest.fixture(scope="module")
def package():
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def _stamp(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _side(package, service, digit, percent):
    revision = f"{service}-0000{digit}-abc"
    commit = digit * 40
    digest = "sha256:" + digit * 64
    provenance = {"verification": "fields_verified", "binding": "bound", "signature": "not_verified_od3",
                  "owner_exception": None, "refusal_reason": None, "digest": digest, "commit": commit,
                  "builder": "https://cloudbuild.googleapis.com/GoogleHostedWorker",
                  "source": {"kind": "git", "uri": f"git+{REPO}.git", "commit": commit, "branch": "main"}}
    health = {"status": "ok", "commit": commit}
    ready = {"status": "ready", "commit": commit, "revision": revision}
    if service == SERVICE:
        health["tutor_submission_keys"] = "uuidv7"
        ready.update(config_package_sha256=package.sha256, corpus_version="corpus-" + "e" * 16,
                     config_package_version=package.package_version, asset_source="mount", governance_enforced=True,
                     source_assets=14, source_assets_approved=14)
    else:
        gap = {"not_measured": "not_reported_by_service"}
        ready.update(api_status="ready", config_package_sha256=gap, corpus_version=gap.copy())
    return {"revision": revision, "commit": commit, "digest": digest, "percent": percent,
            "provenance": provenance, "health": health, "ready": ready}


def _basis(reason):
    # Examples independent of the production allowlist.
    pair = {"stop_the_line": ("privacy_incident", "statement"), "sample_deadline": ("sample_deadline", "log_export"),
            "cusum_alarm": ("cusum_alarm", "log_export"), "smoke_failed": ("smoke_failed", "result")}.get(reason)
    return [{"trigger": pair[0], "basis": pair[1]}] if pair else []


def _example(package, name="canary", *, service=SERVICE, outcome="passed", reason="checks_passed", percent=None):
    if percent is None:
        percent = stage_order.STAGE_PERCENT[name] if outcome == "passed" else 0
    slis = {}
    for entry in package.operations.slo:
        target = entry.objective["target"]
        value = Fraction(target["numerator"], target["denominator"]) if isinstance(target, dict) else Fraction(target or 0)
        slis[entry.id] = dict.fromkeys(SIDES, f"{value.numerator}/{value.denominator}")
    stage = dict(service=service, environment="development", name=name, outcome=outcome, reason=reason,
                 stop_basis=_basis(reason), comparison_package={"version": package.package_version, "sha256": package.sha256},
                 candidate=_side(package, service, "2", percent), incumbent=_side(package, service, "1", 100-percent),
                 window={"since": _stamp(START), "until": _stamp(START + timedelta(days=1))},
                 answer_requests=200, timely_answer_requests=200, slis=slis)
    if service == WEB:
        for metric in slis.keys() - {"frontend-ready-availability", "privacy-incidents"}:
            slis[metric] = dict.fromkeys(SIDES, {"not_measured": "not_applicable"})
        slis["website-request-success"] = {"candidate": "199/200", "incumbent": "1998/1998"}
    if name in EARLY:
        for key in ("window", "answer_requests", "timely_answer_requests", "slis"):
            stage[key] = {"not_measured": "no_split"}
    if name == "opt-in-cohort":
        stage["cohort"] = cohort_observation("development", "on", "opted-in")
    return stage


def _observation(stage, now=NOW):
    rows = []
    for key in SIDES:
        side = stage[key]
        rows.append({"revision": side["revision"], "percent": side["percent"], "latest_revision": False,
                     "tag": "c-" + side["commit"][:12], "created_utc": _stamp(START) if side["percent"] else None,
                     "image_digest": f"{IMAGE_REGISTRY}/{stage['service']}@{side['digest']}" if side["percent"] else None})
    selected = stage["candidate" if stage["candidate"]["percent"] == 100 else "incumbent"]
    service = stage["service"]
    host = dict(pair.split("=") for pair in writer.DEFAULT_SERVICES)[service]
    return dict(commit=selected["commit"], project=writer.DEFAULT_PROJECT, region=writer.DEFAULT_REGION,
                backup_id="12345", recorded_utc=_stamp(now), sbom_digest=SBOM, sbom_ci_run="123",
                public_url=host, run_url=f"https://{service}-abcdef-uc.a.run.app",
                health=deepcopy(selected["health"]), ready=deepcopy(selected["ready"]), traffic=rows)


def _build(package, stage, observed=None):
    from app.services.rollout import records
    return records.build_stage_record(stage, observed or _observation(stage), package=package.raw, repository=REPO)


def _history(records, service=SERVICE):
    stage = records[0]["services"][0]["stage"]
    identity = {k: stage["candidate"][k] for k in ("revision", "commit", "digest")}
    return stage_order.assess_stage_order(records, service=service, environment=stage["environment"], **identity)


def test_real_deployment_history_retains_all_known_versions():
    from test_phase12_rollback_freeze import _expected_freeze, _through_full_release

    directory = ROOT / "deploy" / "records"
    files = {path.name: path.read_text(encoding="utf-8") for path in directory.iterdir()
             if path.suffix in (".json", ".freeze-clearance")}
    complete = [(name, json.loads(source)) for name, source in sorted(files.items())]
    history = planner.load_records(directory)
    assert {1, 2, 3} <= {planner.record_version(name, row) for name, row in history}
    for name, row in history:
        assert planner.record_version(name, row) in (1, 2, 3, 4)
    for service, (latest, commit) in synthetic_probe.release_commits(directory).items():
        scoped = planner.scoped_records(history, service, writer.DEFAULT_PROJECT, writer.DEFAULT_REGION)
        (current, row), (previous, old) = planner.release_pair(_through_full_release(planner, scoped, service), service)
        assert latest == current and commit == planner.service_commit(current, row, service)
        assert previous != latest and planner.serving_digest(row, service) != planner.serving_digest(old, service)
        count, trigger = _expected_freeze(files, service)
        frozen = rollback_freeze.assess_freeze(complete, service)
        assert frozen["frozen"] is (trigger is not None)
        assert (frozen["consecutive_rollbacks"], frozen["trigger_record"]) == (count, trigger)


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_stage_records_round_trip_through_order_and_freeze(package, service):
    history = []
    for i, name in enumerate(stage_order.STAGES):
        stage = _example(package, name, service=service)
        history.append(_build(package, stage, _step_observation(stage, i)))
        assert _history(history, service)["problems"] == []
        assert rollback_freeze.assess_freeze(list(enumerate(history)), service)["frozen"] is False
    assert _history(history, service)["recorded_passes"] == list(stage_order.STAGES)


@pytest.mark.parametrize("days,count,timely,outcome,reason", [
    (8, 200, 199, "rolled_back", "sample_deadline"),
    (8, 200, 200, "passed", "checks_passed"),
    (7, 199, 199, "rolled_back", "sample_deadline"),
    (7 - 1/86400, 199, 199, "held", "evidence_missing"),
    (1, 0, 0, "held", "evidence_missing"),
    (1, 200, 200, "passed", "checks_passed"),
])
def test_exact_deadline(package, days, count, timely, outcome, reason):
    stage = _example(package, outcome=outcome, reason=reason)
    stage["window"]["until"] = _stamp(START + timedelta(days=days))
    stage.update(answer_requests=count, timely_answer_requests=timely)
    assert _build(package, stage)["ok"]
    stage.update(reason="operator_decision", stop_basis=[])
    with pytest.raises(ValueError):
        _build(package, stage)


def test_measured_hold_and_rollback_precedence(package):
    stage = _example(package)
    stage["slis"]["escalation-share"]["candidate"] = "11/100"
    with pytest.raises(ValueError):
        _build(package, stage)
    stage.update(outcome="held", reason="operator_decision")
    with pytest.raises(ValueError):
        _build(package, stage)
    stage.update(reason="hold_sli_miss")
    assert _build(package, stage)["ok"]
    stage["slis"]["answer-rate"] = dict.fromkeys(SIDES, "0/1")
    with pytest.raises(ValueError):
        _build(package, stage)
    stage.update(reason="shared_ot_miss")
    assert _build(package, stage)["ok"]
    stage["slis"]["privacy-incidents"]["candidate"] = "1/1"
    with pytest.raises(ValueError):
        _build(package, stage)
    stage.update(reason="stop_the_line", outcome="rolled_back", stop_basis=_basis("stop_the_line"))
    stage["candidate"]["percent"], stage["incumbent"]["percent"] = 0, 100
    assert _build(package, stage)["ok"]


def test_two_rollbacks_survive_missing_candidate(package):
    history = []
    for attempt in range(2):
        for name in (*EARLY, "canary"):
            stage = _example(package, name)
            if name == "canary":
                stage.update(reason="smoke_failed", outcome="rolled_back", stop_basis=_basis("smoke_failed"))
                stage["candidate"]["percent"], stage["incumbent"]["percent"] = 0, 100
                for field in ("health", "ready"):
                    stage["candidate"][field] = {"not_measured": "unreachable"}
                for field in ("window", "slis", "answer_requests", "timely_answer_requests"):
                    stage[field] = {"not_measured": "not_established"}
            history.append(_build(package, stage, _observation(stage, NOW + timedelta(seconds=len(history)))))
    assert _history(history)["rolled_back_attempts"] == 2
    assert rollback_freeze.assess_freeze(list(enumerate(history)), SERVICE)["frozen"]
    assert not rollback_freeze.assess_freeze(list(enumerate(history)), WEB)["frozen"]


def test_split_each_public_endpoint_can_answer_independently(package):
    stage = _example(package)
    for health in SIDES:
        for ready in SIDES:
            seen = _observation(stage)
            seen.update(health=stage[health]["health"], ready=stage[ready]["ready"])
            row = _build(package, stage, seen)
            assert row["services"][0]["health"] == stage["incumbent"]["health"]
            assert row["services"][0]["ready"] == stage["incumbent"]["ready"]
    for key in ("health", "ready"):
        seen = _observation(stage)
        seen[key]["commit"] = "f" * 40
        with pytest.raises(ValueError):
            _build(package, stage, seen)


@pytest.mark.parametrize("key,value", [
    ("answer_requests", True), ("timely_answer_requests", -1), ("answer_requests", 199),
    ("timely_answer_requests", 199), ("timely_answer_requests", 201), ("answer_requests", 201),
    ("window", {"since": "2026-01-01T00:00:00.000Z", "until": "2026-01-02T00:00:00Z"}),
    ("window", {"not_measured": "not_established"}), ("reason", "cohort_held"),
    ("slis", {}), ("outcome", "unknown"), ("environment", "text with spaces"),
])
def test_invalid_stage_evidence(package, key, value):
    stage = _example(package)
    stage[key] = value
    with pytest.raises(ValueError):
        _build(package, stage)


def test_same_digest_requires_the_same_build_and_distinct_revisions(package):
    stage = _example(package, "shadow")
    other = stage["incumbent"]
    stage["candidate"]["digest"] = other["digest"]
    stage["candidate"]["provenance"]["digest"] = other["digest"]
    with pytest.raises(ValueError):
        _build(package, stage)
    stage["candidate"] = deepcopy(other)
    stage["candidate"]["percent"] = 0
    with pytest.raises(ValueError):
        _build(package, stage)
    stage["candidate"]["revision"] = stage["candidate"]["ready"]["revision"] = "qcai-api-00003-new"
    seen = _observation(stage)
    seen["traffic"][0]["tag"] += "-t1"
    assert _build(package, stage, seen)["ok"]


def _run_writer(tmp_path, monkeypatch, capsys, stage, seen, *, services=None, change=None):
    work = tmp_path / "incoming.json"
    directory = tmp_path / "records"
    work.write_text(json.dumps(stage), encoding="utf-8")
    calls = []
    service = stage["service"]
    routes, descriptions = [], {}
    for row in seen["traffic"]:
        revision = row["revision"]
        routes.append({"revisionName": revision, "latestRevision": row["latest_revision"],
                       "percent": row["percent"], "tag": row["tag"]})
        descriptions[revision] = {"metadata": {"name": revision, "creationTimestamp": row["created_utc"]},
                                  "status": {"imageDigest": row["image_digest"]}}
    export = {"metadata": {"name": service}, "status": {"traffic": routes, "url": seen["run_url"]}}
    if change:
        change(export, descriptions, work)

    def observe(key, value):
        calls.append(key)
        return deepcopy(value)

    monkeypatch.setattr(writer, "describe_service", lambda *args: observe("service", export))
    monkeypatch.setattr(writer, "describe_revision", lambda name, *args: observe(name, descriptions[name]))
    monkeypatch.setattr(writer, "fetch_health", lambda url: observe("health", seen["health"]))
    monkeypatch.setattr(writer, "fetch_ready", lambda url: observe("ready", seen["ready"]))
    monkeypatch.setattr(writer, "gcloud_json", lambda *args: pytest.fail("unexpected read"))
    monkeypatch.setattr(writer, "_stage_now", lambda: datetime.fromisoformat(seen["recorded_utc"]))
    names = [service] if services is None else services
    args = ["--stage-input", str(work), "--repository", REPO, "--commit", seen["commit"],
            "--backup-id", seen["backup_id"], "--sbom-digest", f"{names[0] if names else service}={SBOM}",
            "--sbom-ci-run", "123", "--write", str(directory)]
    for name in names:
        args.extend(["--service", f"{name}={dict(p.split('=') for p in writer.DEFAULT_SERVICES)[name]}"])
    try:
        code = writer.main(args)
    except SystemExit as exc:
        code = exc.code
    out, error = capsys.readouterr()
    return code, out, error, calls


@pytest.mark.parametrize("service", (SERVICE, WEB))
def test_ac_12_2_a_stage_record_names_both_digests(package, tmp_path, monkeypatch, capsys, service):
    from app.services.rollout import records
    history = []
    for i, name in enumerate(stage_order.STAGES):
        stage = _example(package, name, service=service)
        seen = _step_observation(stage, i)
        if name == "canary":
            seen["health"] = stage["candidate"]["health"]
        code, out, error, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
        assert code == 0 and not error, error
        data = json.loads(out)
        history.append(data)
        assert data["record_version"] == writer.RECORD_VERSION == 4
        assert data == _build(package, stage, seen)
        records.check_stage_record(data, package=package.raw, repository=REPO)
        entry = data["services"][0]
        assert calls.count("service") == calls.count("health") == calls.count("ready") == 1
        for key in SIDES:
            side = stage[key]
            assert calls.count(side["revision"]) == int(side["percent"] > 0)
            assert any(route["revision"] == side["revision"] and route["image_digest"].endswith(side["digest"])
                       for route in entry["traffic"])
        assert not _history(history, service)["problems"]
        assert not rollback_freeze.assess_freeze(list(enumerate(history)), service)["problems"]
        directory = tmp_path / "records"
        assert [record for _, record in planner.load_records(directory)] == history
        path, latest = synthetic_probe.latest_record(directory, service)
        selected = planner.service_commit(path.name, latest, service)
        assert selected == stage["candidate" if name == "production" else "incumbent"]["commit"]


@pytest.mark.parametrize("choices", [[], [SERVICE, WEB], [WEB], [SERVICE, SERVICE]])
def test_stage_needs_one_matching_service(package, tmp_path, monkeypatch, capsys, choices):
    stage = _example(package)
    code, out, err, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage), services=choices)
    if choices == [WEB]:
        assert "stage service or commit differs" in err
    assert (code, out, calls) == (2, "", [])
    assert not (tmp_path / "records").exists()


@pytest.mark.parametrize("key", SIDES)
@pytest.mark.parametrize("field", ["image_digest", "revision", "percent", "latest_revision", "health", "ready", "absent"])
def test_live_disagreement_writes_nothing(package, tmp_path, monkeypatch, capsys, key, field):
    stage = _example(package)
    seen = _observation(stage)
    route = seen["traffic"][SIDES.index(key)]
    if field in ("health", "ready"):
        seen[field] = {**stage[key][field], "commit": "0" * 40}
    elif field == "absent":
        seen["traffic"].remove(route)
    else:
        route[field] = {"image_digest": "other", "revision": f"{SERVICE}-wrong", "percent": 8, "latest_revision": True}[field]
    code, out, _, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
    assert code and not out and not (tmp_path / "records").exists()


def test_stage_second_is_exclusive(package, tmp_path, monkeypatch, capsys):
    stage = _example(package, "shadow")
    seen = _observation(stage)
    assert _run_writer(tmp_path, monkeypatch, capsys, stage, seen)[0] == 0
    before = list((tmp_path / "records").glob("*.json"))
    content = before[0].read_bytes()
    stage.update(name="internal")
    code, out, error, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
    assert code and not out and "second" in error
    assert before == list((tmp_path / "records").iterdir()) and before[0].read_bytes() == content


def _assert_rejected(stage, seen, package):
    from app.services.rollout import records

    for implementation in (writer, records):
        with pytest.raises(implementation.StageRefused) as refused:
            implementation.build_stage_record(stage, seen, package=package.raw, repository=REPO)
        assert "private-marker" not in str(refused.value)


def test_both_contracts_reject_each_missing_stage_field(package):
    from app.services.rollout import records

    for key in ("STAGE_KEYS", "SIDE_KEYS", "MINIMUM_SOAK", "MINIMUM_ANSWER_REQUESTS", "SAMPLE_DEADLINE",
                "ROLLBACK_ORDER", "HOLD_ORDER", "STAGE_PERCENT"):
        assert getattr(writer, key) == getattr(records, key)
    from app.services.rollout import triggers
    assert records.STAGE_PERCENT == stage_order.STAGE_PERCENT
    for name in ("MINIMUM_SOAK", "MINIMUM_ANSWER_REQUESTS", "SAMPLE_DEADLINE"):
        assert getattr(records, name) == getattr(triggers, name)
    # The writer is standalone and the pure module cannot import a process-capable script.
    kernel = Path(records.__file__).read_text(encoding="utf-8").split("# PD-265.", 1)[1].split("def _remember_release", 1)[0].strip()
    assert kernel == Path(writer.__file__).read_text(encoding="utf-8").split("# PD-265.", 1)[1].split("def _stage_now", 1)[0].strip()
    stage = _example(package)
    seen = _observation(stage)

    def omissions(data, path=()):
        for key, value in data.items():
            yield path, key
            if isinstance(value, dict):
                yield from omissions(value, (*path, key))

    for root, item in enumerate((stage, seen)):
        for path, field in omissions(item):
            payloads = deepcopy([stage, seen])
            obj = payloads[root]
            for key in path:
                obj = obj[key]
            del obj[field]
            _assert_rejected(*payloads, package)


@pytest.mark.parametrize("key", SIDES)
def test_stage_no_untrusted_strings_or_mismatched_proofs(package, key, tmp_path, monkeypatch, capsys):
    for path, value in (
        (("health", "tutor_submission_keys"), "private-marker"),
        (("health", "learner"), "private-marker"),
        (("ready", "corpus_version"), "private-marker"),
        (("ready", "source_assets"), True),
        (("provenance", "builder"), "https://private-marker@invalid.example"),
        (("provenance", "source", "uri"), "git+https://private-marker@github.com/example/qcai-studio"),
        (("provenance", "source", "branch"), "private-marker"),
        (("provenance", "source", "commit"), "0" * 40),
        (("provenance", "binding"), "unbound_owner_exception"),
        (("provenance", "verification"), "refused"),
        (("provenance", "signature"), "verified"),
        (("provenance", "digest"), "sha256:" + "f" * 64),
        (("provenance", "commit"), "0" * 40),
        (("percent",), True),
    ):
        stage = _example(package)
        seen = _observation(stage)
        point = stage[key]
        for part in path[:-1]:
            point = point[part]
        point[path[-1]] = value
        _assert_rejected(stage, seen, package)
        code, out, error, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
        assert code == 2 and not calls and not out and "private-marker" not in error
        assert not (tmp_path / "records").exists()


def test_cannot_assign_a_missing_zero_route_or_conflicting_digest(package, tmp_path, monkeypatch, capsys):
    for name in ("shadow", "production"):
        for change in ("missing", "swapped", "unexpected", "credential", "digest"):
            stage = _example(package, name)
            seen = _observation(stage)
            if change == "missing":
                seen["traffic"] = [r for r in seen["traffic"] if r["percent"]]
            elif change == "swapped":
                new, old = stage["candidate"], stage["incumbent"]
                new["provenance"], old["provenance"] = old["provenance"], new["provenance"]
            elif change == "unexpected":
                stage["message"] = "private-marker"
            elif change == "credential":
                seen["run_url"] = "https://user:private-marker@example.invalid"
            else:
                del stage["candidate" if name == "shadow" else "incumbent"]["digest"]
            code, out, error, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
            assert code and not out and "private-marker" not in error and not (tmp_path / "records").exists()


def test_ambiguous_json_and_failed_reads_never_publish(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)

    def duplicate(export, descriptions, work):
        work.write_text('{"reason":"private-marker",' + work.read_text(encoding="utf-8")[1:], encoding="utf-8")

    def wrong_revision(export, descriptions, work):
        next(iter(descriptions.values()))["metadata"]["name"] = "private-marker"

    for change in (duplicate, wrong_revision):
        code, out, error, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage), change=change)
        assert code and not out and "private-marker" not in error and not (tmp_path / "records").exists()
        assert bool(calls) == (change is wrong_revision)


def test_each_writer_outcome_reaches_both_readers(package, tmp_path, monkeypatch, capsys):
    from app.services.rollout import records
    for number, (name, outcome, reason, share) in enumerate([
        ("opt-in-cohort", "held", "cohort_held", 0), ("canary", "held", "evidence_missing", 0),
        ("canary", "held", "evidence_missing", 10), ("production", "held", "operator_decision", 10),
        ("canary", "rolled_back", "smoke_failed", 0), ("production", "rolled_back", "stop_the_line", 0),
    ]):
        folder = tmp_path / str(number)
        folder.mkdir()
        history = []
        for i, step in enumerate(stage_order.STAGES):
            stage = _example(package, step)
            stage["environment"] = "production"
            if step == "opt-in-cohort":
                stage.update(outcome="held", reason="cohort_held")
                stage["cohort"] = cohort_observation("production", "off", None)
            if step == name:
                stage.update(outcome=outcome, reason=reason, stop_basis=_basis(reason))
                stage["candidate"]["percent"], stage["incumbent"]["percent"] = share, 100-share
                if reason == "evidence_missing":
                    stage.update(answer_requests=0, timely_answer_requests=0)
                if outcome == "rolled_back":
                    stage["candidate"].update(health={"not_measured": "unreachable"}, ready={"not_measured": "unreachable"})
            seen = _step_observation(stage, i)
            code, out, error, _ = _run_writer(folder, monkeypatch, capsys, stage, seen)
            assert code == 0, error
            saved = json.loads(out)
            records.check_stage_record(saved, package=package.raw, repository=REPO)
            history.append(saved)
            if step == name:
                break
        assert not _history(history)["problems"]
        assert rollback_freeze.assess_freeze(list(enumerate(history)), SERVICE)["consecutive_rollbacks"] == int(outcome == "rolled_back")


def _packet(rows):
    files = {}
    for row in rows:
        key = row["recorded_utc"].replace(":", "") + ".json"
        files[key] = json.dumps(row, sort_keys=True) + "\n"
    return files


def _cli_check(monkeypatch, capsys, files, tree=None, *, repository=REPO):
    from test_phase12_rollback_freeze import _pin

    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"record_files": files})))
    code = rollout_stage.main(["--check", "--service", SERVICE, "--repository", repository,
                               "--records-tree", tree or _pin(files)])
    output, error = capsys.readouterr()
    assert not error and "private-marker" not in output
    result = json.loads(output)
    assert result["promotion_authorized"] is False
    assert code == int(bool(result["problems"]))
    return result


def _step_observation(stage, index):
    # Each canary begins after its own cohort step. A second release follows the first.
    base = START + timedelta(days=3 * (index // len(stage_order.STAGES)))
    if "since" in stage["window"]:
        stage["window"] = {"since": _stamp(base + timedelta(hours=1)),
                           "until": _stamp(base + timedelta(hours=25))}
    return _observation(stage, base + timedelta(hours=26 if stage["name"] not in EARLY else 0, seconds=index))


def _ladder(package, service=SERVICE):
    rows = []
    for i, name in enumerate(stage_order.STAGES):
        stage = _example(package, name, service=service)
        rows.append(_build(package, stage, _step_observation(stage, i)))
    return rows


def test_replay_real_committed_directory_and_synthetic_promotions(monkeypatch, capsys, package):
    from test_phase12_rollback_freeze import committed_records
    from scripts.deploy_by_digest import source_repository

    tree, files = committed_records.__wrapped__()
    assert not _cli_check(monkeypatch, capsys, files, tree, repository=source_repository())["problems"]
    rows = _ladder(package)
    packet = _packet(rows)
    assert _cli_check(monkeypatch, capsys, packet)["checked_stages"] == len(rows)
    from test_phase12_rollback_freeze import _pin
    assert _cli_check(monkeypatch, capsys, _packet(rows[:-1]), _pin(packet))["problems"]
    assert _cli_check(monkeypatch, capsys, _packet(rows[1:]))["problems"]
    for change in ("backup_id", "commit", "sbom_ci_run"):
        edit = deepcopy(rows)
        edit[0][change] = "12345" if change != "backup_id" else "999"
        assert _cli_check(monkeypatch, capsys, _packet(edit), _pin(packet))["problems"]


def test_history_cross_checks_the_promoted_soak_and_preceding_stage(package, monkeypatch, capsys):
    for field, replacement in [
        ("answer_requests", 201), ("timely_answer_requests", 201),
        ("window", {"since": _stamp(START), "until": _stamp(START + timedelta(days=2))}),
        ("slis", None),
    ]:
        rows = _ladder(package)
        last = rows[-1]["services"][0]["stage"]
        if field == "slis":
            last[field]["api-availability"]["candidate"] = "1/1"
        else:
            last[field] = replacement
        assert _cli_check(monkeypatch, capsys, _packet(rows))["problems"]
    rows = _ladder(package)
    last = rows[-1]["services"][0]["stage"]
    last.update(answer_requests=201, timely_answer_requests=201)
    assert _cli_check(monkeypatch, capsys, _packet(rows))["problems"]


def test_replay_requires_exact_proofs_and_no_hidden_fields(package):
    from app.services.rollout import records
    for service in (SERVICE, WEB):
        for row in _ladder(package, service):
            entry = row["services"][0]
            for key in SIDES:
                for field in ("revision", "commit", "digest", "percent", "health", "ready", "provenance"):
                    edited = deepcopy(row)
                    edited["services"][0]["stage"][key][field] = None
                    with pytest.raises(records.StageRefused):
                        records.check_stage_record(edited, package=package.raw, repository=REPO)
            for field in ("image_digest", "latest_revision", "percent", "revision"):
                for number in range(2):
                    edited = deepcopy(row)
                    edited["services"][0]["traffic"][number][field] = None
                    with pytest.raises(records.StageRefused):
                        records.check_stage_record(edited, package=package.raw, repository=REPO)
            for field in entry:
                edited = deepcopy(row)
                del edited["services"][0][field]
                with pytest.raises(records.StageRefused):
                    records.check_stage_record(edited, package=package.raw, repository=REPO)
            for version in (1, 2, 3, 5, True, 4.0):
                edited = {**row, "record_version": version}
                with pytest.raises(records.StageRefused):
                    records.check_stage_record(edited, package=package.raw, repository=REPO)
                assert _history([edited], service)["problems"]
            for edit in ({"commit": "0"*40}, {"extra": "private-marker"}, {"kind": "refused_attempt"}, {"ok": 1}):
                with pytest.raises(records.StageRefused):
                    records.check_stage_record({**row, **edit}, package=package.raw, repository=REPO)


def test_a_shared_miss_never_masks_a_separate_rollback(package):
    stage = _example(package, outcome="rolled_back", reason="eg_sli_miss")
    stage["slis"]["api-availability"] = dict.fromkeys(SIDES, "0/1")
    stage["slis"]["verification-completion"]["candidate"] = "0/1"
    stage["slis"]["answer-rate"]["incumbent"] = {"not_measured": "not_established"}
    assert _build(package, stage)["ok"]
    stage["reason"] = "operator_decision"
    _assert_rejected(stage, _observation(stage), package)
    stage.update(reason="cusum_alarm", stop_basis=_basis("cusum_alarm"))
    assert _build(package, stage)["ok"]


def test_writer_outcome_priority_and_deadline_cross_products(package):
    from app.services.rollout import records
    tests = {"pass": ("checks_passed", "operator_decision", "operator_decision"),
             "hold": (None, "hold_sli_miss", "operator_decision"),
             "rollback": (None, None, "sample_deadline")}
    for result, preferred in tests.items():
        for outcome, primary in zip(("passed", "held", "rolled_back"), preferred, strict=True):
            for reason in ("checks_passed", "operator_decision", *records.ROLLBACK_ORDER, *records.HOLD_ORDER,
                           "smoke_failed", "cusum_alarm", "cohort_held", "unknown"):
                stage = _example(package, outcome=outcome, reason=reason)
                if result == "hold":
                    stage["slis"]["escalation-share"]["candidate"] = "11/100"
                elif result == "rollback":
                    stage["window"]["until"] = _stamp(START + timedelta(days=8))
                    stage["timely_answer_requests"] = 199
                seen = _observation(stage)
                if reason == primary or outcome == "rolled_back" and reason in records.EXTERNAL_STOPS:
                    written = writer.build_stage_record(stage, seen, package=package.raw, repository=REPO)
                    assert written == _build(package, stage, seen)
                    records.check_stage_record(written, package=package.raw, repository=REPO)
                else:
                    _assert_rejected(stage, seen, package)


def test_ordinary_record_shape_and_plan_match_version_three(package, monkeypatch, tmp_path, capsys):
    from test_rollback_by_digest import CORPUS, _manifest

    def capture(version, healthy):
        monkeypatch.setattr(writer, "RECORD_VERSION", version)
        history = []
        for index in (0, 1):
            side = _side(package, SERVICE, str(index + 1), 100)
            side["ready"]["corpus_version"] = CORPUS[index]
            export = {"status": {"url": "https://api.example.test",
                                 "traffic": [{"revisionName": side["revision"], "percent": 100}]}}
            details = {"status": {"imageDigest": f"{IMAGE_REGISTRY}/{SERVICE}@{side['digest']}"}}
            monkeypatch.setattr(writer, "describe_service", lambda *_: export)
            monkeypatch.setattr(writer, "describe_revision", lambda *_: details)
            monkeypatch.setattr(writer, "fetch_health", lambda _: side["health"] if healthy else {"error": "offline"})
            monkeypatch.setattr(writer, "fetch_ready", lambda _: side["ready"])
            proof = tmp_path / "proof.json"
            proof.write_text(json.dumps(side["provenance"]), encoding="utf-8")
            code = writer.main(["--commit", side["commit"], "--service", "qcai-api=https://api.example.test",
                                "--backup-id", "12345", "--provenance-result", str(proof),
                                "--sbom-digest", f"{SERVICE}={SBOM}", "--sbom-ci-run", "123"])
            record = json.loads(capsys.readouterr().out)
            assert record["record_version"] == version and record["ok"] is healthy and code == int(not healthy)
            assert set(record) == {"record_version", "kind", "attempts", "services", "commit", "recorded_utc",
                                   "project", "region", "backup_id", "sbom_ci_run", "ok", "problems"}
            assert "stage" not in record["services"][0]
            record["recorded_utc"] = _stamp(START + timedelta(seconds=index))
            history.append((f"{index}.json", record))
        return history

    for healthy in (True, False):
        four = capture(4, healthy)
        three = capture(3, healthy)
        assert four == [(name, {**item, "record_version": 4}) for name, item in three]
        if healthy:
            args = SERVICE, _manifest(CORPUS[0]), [], writer.DEFAULT_PROJECT, writer.DEFAULT_REGION
            assert planner.plan(four, *args) == planner.plan(three, *args)
            versions = [("first", {k: v for k, v in three[0][1].items() if k != "record_version"}),
                        ("second", {**three[1][1], "record_version": 2}), three[0], four[1]]
            assert planner.current_record(versions, SERVICE)[0] == 3
            assert planner.previous_record(versions, SERVICE) == three[0]
        monkeypatch.setattr(writer, "RECORD_VERSION", 4)


@pytest.mark.parametrize("service", (SERVICE, WEB))
def test_recorded_splits_preserve_the_planner_and_the_other_services_probe(package, service, tmp_path):
    shadow, _, _, split, promoted = _ladder(package, service)
    other = WEB if service == SERVICE else SERVICE
    earlier = _ladder(package, other)[0]
    old_stage = _example(package, "shadow", service=service)
    old_stage["incumbent"] = _side(package, service, "3", 100)
    old = _build(package, old_stage)
    scope = writer.DEFAULT_PROJECT, writer.DEFAULT_REGION
    records = [("00.json", old), ("01.json", shadow), ("02.json", split)]
    with pytest.raises(planner.RollbackRefused):
        planner.release_pair(records, service)
    directory = tmp_path / "mixed"
    directory.mkdir()
    for filename, row in [("00-other.json", earlier), *records]:
        (directory / filename).write_text(json.dumps(row), encoding="utf-8")
    commits = synthetic_probe.release_commits(directory)
    assert commits[other] == ("00-other.json", earlier["commit"])
    assert commits[service] == ("01.json", shadow["commit"])
    back = _example(package, outcome="rolled_back", reason="smoke_failed", service=service)
    for final, expected in ((promoted, "01.json"), (_build(package, back), "00.json")):
        releases = [*records, ("03.json", final)]
        assert planner.release_pair(releases, service)[1][0] == expected
        if service == SERVICE:
            with pytest.raises(planner.RollbackRefused, match="paid-request protection"):
                planner.plan(releases, service, None, [], *scope)
        else:
            assert f"target {expected}" in planner.plan(releases, service, None, [], *scope)[0]


def test_a_new_attempt_after_rollback_needs_no_old_soak(package):
    from app.services.rollout import records
    rows = _ladder(package)[:-1]
    rollback = _example(package, "canary", outcome="rolled_back", reason="operator_decision")
    rows.append(_build(package, rollback, _step_observation(rollback, 4)))
    assert _history(rows)["next_stage"] == "shadow"
    assert records.check_history(list(enumerate(rows)), package_for_major=lambda _: package.raw, repository=REPO) == 5


def test_writer_rejects_failure_before_emitting_a_record(package, monkeypatch, tmp_path, capsys):
    stage = _example(package)
    seen = _observation(stage)
    seen["health"] = {"error": "private-marker"}
    code, out, error, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
    assert code == 1 and not out and "private-marker" not in error
    assert not (tmp_path / "records").exists()


def test_two_recorders_race_for_one_second(package, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    stage = _example(package)
    record = _build(package, stage)
    stamp = record["recorded_utc"]

    def publish(number):
        text = json.dumps({**record, "backup_id": str(500 + number)})
        try:
            writer._publish_stage(tmp_path, text, stamp)
        except FileExistsError:
            return None
        return text

    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = [text for text in pool.map(publish, range(8)) if text is not None]
    assert len(winners) == 1
    path, = tmp_path.iterdir()
    assert path.read_text(encoding="utf-8") == winners[0] + "\n"


def test_replay_cli_rejects_a_rewritten_packet_even_with_a_valid_tree(package, monkeypatch, capsys):
    for key, value in (("commit", "2" * 40), ("record_version", True), ("region", ""), ("project", None)):
        rows = _ladder(package)
        rows[0][key] = value
        assert _cli_check(monkeypatch, capsys, _packet(rows))["problems"]
    files = _packet(_ladder(package))
    first = next(iter(files))
    files[first] = '{"commit":"private-marker",' + files[first][1:]
    assert _cli_check(monkeypatch, capsys, files)["problems"]


def test_stage_cohort_and_production_use_distinct_evidence(package):
    stage = _example(package, "opt-in-cohort")
    stage["environment"] = "production"
    _assert_rejected(stage, _observation(stage), package)
    stage["cohort"] = cohort_observation("production", "on", None)
    _assert_rejected(stage, _observation(stage), package)
    stage.update(outcome="held", reason="cohort_held")
    assert _build(package, stage)["ok"]
    stage = _example(package, "production")
    seen = _observation(stage)
    seen["commit"] = stage["incumbent"]["commit"]
    _assert_rejected(stage, seen, package)


def test_stage_integrity_with_public_and_private_metadata(package, tmp_path, monkeypatch, capsys):
    for field in ("run_url", "tag", "created_utc"):
        stage = _example(package)
        seen = _observation(stage)
        target = seen if field == "run_url" else seen["traffic"][0]
        target[field] = "private-marker"
        code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
        assert code == 1 and not out and "private-marker" not in err
        assert not (tmp_path / "records").exists()


def test_each_reported_sli_replays_like_the_guard(package):
    from test_phase12_canary_metrics import _assess, _complete_fixture, _row
    from app.services.rollout import records

    report = _complete_fixture(package)
    catalogue = {item["id"]: item for item in package.raw["operations"]["slo"]["entries"]}
    stage = _example(package)
    for name in catalogue:
        for key, label in zip(SIDES, ("canary", "incumbent"), strict=True):
            assert stage["slis"][name][key] == _row(report, label, name)["value"]
    assert _assess(package, report)["decision"] == "pass"
    assert records._replay(stage, catalogue, NOW) == "checks_passed"
    for name, value, expected in (
        ("escalation-share", "11/100", "hold_sli_miss"),
        ("privacy-incidents", "1/1", "stop_the_line"),
        ("api-availability", "0/1", "ot_sli_miss"),
        ("verification-completion", "0/1", "eg_sli_miss"),
    ):
        stage = _example(package)
        stage["slis"][name]["candidate"] = value
        assert records._replay(stage, catalogue, NOW) == expected
        stage.update(outcome="rolled_back", reason="smoke_failed", stop_basis=_basis("smoke_failed"))
        stage["candidate"]["percent"], stage["incumbent"]["percent"] = 0, 100
        assert _build(package, stage)["ok"]


def test_stage_file_is_bounded_regular_input(package, monkeypatch, tmp_path, capsys):
    stage = _example(package)
    seen = _observation(stage)

    def link(_export, _descriptions, work):
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda path: path == work or original(path))

    def directory(_export, _descriptions, work):
        work.unlink()
        work.mkdir()

    def huge(_export, _descriptions, work):
        with work.open("ab") as out:
            out.write(b" " * (1024 * 1024))

    def crlf(_export, _descriptions, work):
        work.write_bytes(json.dumps(stage, indent=2).replace("\n", "\r\n").encode())

    for change in (link, directory, huge, crlf):
        folder = tmp_path / change.__name__
        folder.mkdir()
        with monkeypatch.context() as patch:
            code, out, error, calls = _run_writer(folder, patch, capsys, stage, seen, change=change)
        if change is crlf:
            assert code == 0 and json.loads(out)["ok"] is True and not error
        else:
            assert code == 2 and not calls and not out and len(error.splitlines()) == 1
            assert not (folder / "records").exists()


def test_stage_error_boundary_reports_no_exception_text(package, monkeypatch, tmp_path, capsys):
    stage = _example(package)
    seen = _observation(stage)

    def fail(*args, **kwargs):
        raise RuntimeError("private-marker")

    for name in ("_stage_package", "build_record", "_publish_stage"):
        with monkeypatch.context() as patch:
            patch.setattr(writer, name, fail)
            code, out, error, _ = _run_writer(tmp_path, patch, capsys, stage, seen)
        assert code == (2 if name == "_stage_package" else 1)
        assert not out and len(error.splitlines()) == 1 and "private-marker" not in error
        assert not (tmp_path / "records").exists()


def test_closed_stage_field_sweep(package):
    stage = _example(package)
    seen = _observation(stage)

    def positions(obj, path=()):
        if isinstance(obj, dict):
            for key in obj:
                yield path, key
                yield from positions(obj[key], (*path, key))

    for path, key in positions(stage):
        for bad in ([], None, float("nan"), "", "x"*2048, True):
            copy = deepcopy(stage)
            target = copy
            for part in path:
                target = target[part]
            if bad is None and target[key] is None or bad is True and target[key] is True:
                continue
            # An empty list is the required value for a passed stage. Mutate its entry shape instead.
            target[key] = [{}] if key == "stop_basis" and bad == [] else bad
            _assert_rejected(copy, seen, package)


def test_operator_interfaces_document_the_exit_codes():
    rule = "Exit 0 for valid evidence, 1 for a failed check and 2 for invalid arguments."
    for path in ("scripts/deployment_record.py", "scripts/rollout_stage.py",
                 "docs/architecture/phase12-implementation-spec.md", "infra/cloudrun/deployment.md"):
        assert rule in (ROOT / path).read_text(encoding="utf-8")


def _package_file(folder, raw):
    from app.core.config_package import canonical_sha256

    path = folder / ("v" + raw["package_version"].split(".")[0] + ".json")
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    path.with_suffix(".json.sha256").write_text(canonical_sha256(raw) + "\n", encoding="utf-8")
    return load_config_package(path, governed=True)


def _two_packages(tmp_path, monkeypatch, *, add_sli):
    from app.core import config_package

    original = load_config_package(config_package.PACKAGE_DIRECTORY / "v11.json", governed=True)
    before = _package_file(tmp_path, original.raw)
    raw = deepcopy(before.raw)
    raw["package_version"] = "12.0.0"
    if add_sli:
        entries = raw["operations"]["slo"]["entries"]
        entries.append(dict(entries[0], id="another-indicator"))
    later = _package_file(tmp_path, raw)
    monkeypatch.setattr(config_package, "DEFAULT_PACKAGE_PATH", later.path)
    return before, later


def test_writer_pins_the_checkout_package(package):
    assert writer.STAGE_PACKAGE_PATH == DEFAULT_PACKAGE_PATH
    assert writer._stage_package() == package.raw


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_each_stage_and_outcome_binds_the_comparison_package(package, service, tmp_path, monkeypatch, capsys):
    from app.services.rollout import records

    for name in stage_order.STAGES:
        for outcome in ("passed", "rolled_back", "held"):
            stage = _example(package, name, service=service, outcome=outcome,
                             reason="checks_passed" if outcome == "passed" else "operator_decision")
            if outcome == "held" and name == "production":
                stage["candidate"]["percent"], stage["incumbent"]["percent"] = 10, 90
            if outcome != "passed":
                stage["candidate"]["health"] = stage["candidate"]["ready"] = {"not_measured": "unreachable"}
            seen = _observation(stage)
            good = _build(package, stage)
            assert good["services"][0]["stage"]["comparison_package"] == {
                "version": package.package_version, "sha256": package.sha256}
            records.check_stage_record(good, package=package.raw, repository=REPO)
            for key, bad in (("version", "99999.0.0"), ("version", "../private-marker"),
                             ("sha256", "0" * 64), ("extra", "private-marker"), (None, None)):
                changed = deepcopy(stage)
                if key:
                    changed["comparison_package"][key] = bad
                else:
                    del changed["comparison_package"]
                _assert_rejected(changed, seen, package)
                code, out, err, calls = _run_writer(tmp_path, monkeypatch, capsys, changed, seen)
                assert code == 2 and not calls and not out and "private-marker" not in err
                assert not (tmp_path / "records").exists()


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_history_uses_each_named_package_even_after_a_catalogue_change(service, tmp_path, monkeypatch, capsys):
    before, later = _two_packages(tmp_path, monkeypatch, add_sli=True)
    rows = _ladder(before, service)
    for i, name in enumerate(stage_order.STAGES, len(rows)):
        stage = _example(later, name, service=service)
        stage["incumbent"] = _side(before, service, "2", stage["incumbent"]["percent"])
        stage["candidate"] = _side(later, service, "3", stage["candidate"]["percent"])
        rows.append(_build(later, stage, _step_observation(stage, i)))
    files = _packet(rows)
    assert _cli_check(monkeypatch, capsys, files)["checked_stages"] == 10
    for field, value in (("version", "997.0.0"), ("version", "../private-marker"), ("sha256", "0" * 64)):
        changed = deepcopy(rows)
        changed[0]["services"][0]["stage"]["comparison_package"][field] = value
        assert _cli_check(monkeypatch, capsys, _packet(changed))["problems"]
    # A different file with its own valid sidecar still cannot stand in for the original.
    changed_package = deepcopy(before.raw)
    changed_package["operations"]["slo"]["report_first_days"] += 1
    _package_file(tmp_path, changed_package)
    assert _cli_check(monkeypatch, capsys, files)["problems"]
    before.path.unlink()
    assert _cli_check(monkeypatch, capsys, files)["problems"]


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_promotion_cannot_borrow_a_soak_from_another_package(service, tmp_path, monkeypatch, capsys):
    before, later = _two_packages(tmp_path, monkeypatch, add_sli=False)
    rows = _ladder(before, service)
    assert _cli_check(monkeypatch, capsys, _packet(rows))["checked_stages"] == 5
    promotion = _example(later, "production", service=service)
    promotion["incumbent"] = _side(before, service, "1", 0)
    # The same SLI set, measurements and identities would otherwise make this promotion look valid.
    assert promotion["slis"] == rows[-2]["services"][0]["stage"]["slis"]
    rows[-1] = _build(later, promotion, _step_observation(promotion, 4))
    assert _cli_check(monkeypatch, capsys, _packet(rows))["problems"]


def test_only_the_writer_default_can_judge_new_stages(tmp_path, monkeypatch, capsys):
    before, later = _two_packages(tmp_path, monkeypatch, add_sli=False)
    monkeypatch.setattr(writer, "STAGE_PACKAGE_PATH", later.path)
    # A frontend has no package of its own on /ready. The stage pin is still mandatory.
    stage = _example(before, service=WEB)
    code, out, err, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 2 and not out and err and not calls
    assert not (tmp_path / "records").exists()
    stage = _example(later, service=WEB)
    code, out, err, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 0 and calls and not err
    assert json.loads(out)["services"][0]["stage"]["comparison_package"] == {
        "version": later.package_version, "sha256": later.sha256}


def test_replay_requires_a_governed_file_and_sidecar_for_each_pin(tmp_path, monkeypatch, capsys):
    before, later = _two_packages(tmp_path, monkeypatch, add_sli=True)
    files = _packet(_ladder(before))
    sidecar = before.path.with_suffix(".json.sha256")
    sidecar.write_text(later.sha256, encoding="utf-8")
    refused = _cli_check(monkeypatch, capsys, files)
    assert refused["problems"] == ["refused: invalid or inconsistent committed stage history"]
    assert refused["checked_stages"] == 0
    sidecar.unlink()
    assert _cli_check(monkeypatch, capsys, files) == refused


def _after(package, name, hour, *, since=1, until=25, outcome="passed", reason="checks_passed",
           share=None, change=None, second=0):
    stage = _example(package, name, outcome=outcome, reason=reason, percent=share)
    stage["window"] = {"since": _stamp(START + timedelta(hours=since)),
                       "until": _stamp(START + timedelta(hours=until))}
    if reason == "hold_sli_miss":
        stage["slis"]["escalation-share"]["candidate"] = "11/100"
    elif reason == "shared_ot_miss":
        stage["slis"]["api-availability"] = dict.fromkeys(SIDES, "0/1")
    if change:
        change(stage)
    return _build(package, stage, _observation(stage, START + timedelta(hours=hour, seconds=second)))


def _recheck(package, rows):
    from app.services.rollout import records
    return records.check_history(list(enumerate(rows)), package_for_major=lambda _: package.raw, repository=REPO)


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_soak_cannot_predate_any_candidate_traffic_creation_row(package, service):
    stage = _example(package, service=service)
    seen = _observation(stage)
    row = seen["traffic"][0]
    assert row["revision"] == stage["candidate"]["revision"]
    extra = dict(row, percent=0, tag=None)
    seen["traffic"].append(extra)
    for obj in (row, extra):
        for stamp in ("2026-01-01T00:00:00.000000001Z", "2026-01-02T00:00:01Z"):
            obj["created_utc"] = stamp
            _assert_rejected(stage, seen, package)
        obj["created_utc"] = "2026-01-01T00:00:00.000Z"
    assert _build(package, stage, seen)["ok"]


def test_zero_share_and_interval_order_are_part_of_replay(package, monkeypatch, capsys):
    head = _ladder(package)[:3]
    def ok(*rows):
        return not _cli_check(monkeypatch, capsys, _packet([*head, *rows]))["problems"]

    assert not ok(_after(package, "canary", 26, since=0))
    assert ok(_after(package, "canary", 26))
    short = _after(package, "canary", 13, until=13, outcome="held", reason="evidence_missing", share=10)
    assert ok(short, _after(package, "canary", 26))
    assert ok(short, _after(package, "canary", 38, since=13, until=37))
    assert not ok(short, _after(package, "canary", 38, since=12, until=37))
    longer = _after(package, "canary", 30, until=30, outcome="held", reason="operator_decision", share=10)
    assert not ok(longer, _after(package, "canary", 31))
    dark = _after(package, "canary", 14, until=13, outcome="held", reason="evidence_missing", share=0)
    assert ok(dark)
    assert not ok(dark, _after(package, "canary", 40, since=13, until=37))
    assert ok(dark, _after(package, "canary", 40, since=14, until=38))


def test_replay_does_not_permit_rejudging_the_same_window(package):
    from app.services.rollout import records
    head = _ladder(package)[:3]
    final = _after(package, "canary", 27)
    control = _after(package, "canary", 26, outcome="held", reason="operator_decision", share=10)
    assert _recheck(package, [*head, control, final]) == 5
    missed = _after(package, "canary", 26, outcome="held", reason="hold_sli_miss", share=10)
    increased = _after(package, "canary", 27,
                       change=lambda s: s.update(answer_requests=201, timely_answer_requests=201))
    for previous, current in ((missed, final), (control, increased)):
        with pytest.raises(records.StageRefused):
            _recheck(package, [*head, previous, current])


@pytest.mark.parametrize("reason", ["shared_ot_miss", "hold_sli_miss"])
def test_measured_production_hold_requires_a_new_clean_window(package, monkeypatch, capsys, reason):
    rows = _ladder(package)[:3] + [_after(package, "canary", 26)]
    held = _after(package, "production", 52, since=26, until=52, outcome="held", reason=reason, share=10)
    stale = _after(package, "production", 53)
    assert _cli_check(monkeypatch, capsys, _packet([*rows, held, stale]))["problems"]
    for since, allowed in ((26, False), (51, False), (52, True), (53, True)):
        passed = _after(package, "production", 80, since=since, until=79)
        result = _cli_check(monkeypatch, capsys, _packet([*rows, held, passed]))
        assert (result["checked_stages"] == 6) is allowed
    # A discretionary pause does not by itself grant permission to use a different soak.
    pause = _after(package, "production", 53, outcome="held", reason="operator_decision", share=10)
    assert _recheck(package, [*rows, pause, _after(package, "production", 54)]) == 6
    assert _cli_check(monkeypatch, capsys, _packet([*rows, pause, passed]))["problems"]


@pytest.mark.parametrize("key,endpoint,field,value", [
    ("candidate", "health", "tutor_submission_keys", "replay-only"),
    ("incumbent", "health", "tutor_submission_keys", "replay-only"),
    ("candidate", "ready", "corpus_version", "corpus-" + "c" * 16),
    ("incumbent", "ready", "config_package_version", "7.0.0"),
    ("incumbent", "ready", "config_package_sha256", "f" * 64),
])
def test_observed_release_properties_cannot_change(package, key, endpoint, field, value):
    from app.services.rollout import records
    rows = _ladder(package)[:3]
    altered = _after(package, "canary", 26, change=lambda s: s[key][endpoint].update({field: value}))
    with pytest.raises(records.StageRefused):
        _recheck(package, [*rows, altered])


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("outcome", ["held", "rolled_back"])
def test_candidate_endpoints_can_fail_independently(package, service, outcome, tmp_path, monkeypatch, capsys):
    from app.services.rollout import records

    for field in ("health", "ready"):
        stage = _example(package, service=service, outcome=outcome, reason="operator_decision")
        stage["candidate"][field] = {"not_measured": "unreachable"}
        directory = tmp_path / field
        directory.mkdir()
        code, out, error, _ = _run_writer(directory, monkeypatch, capsys, stage, _observation(stage))
        assert code == 0 and not error
        saved = json.loads(out)
        assert saved["services"][0]["stage"]["candidate"] == stage["candidate"]
        records.check_stage_record(saved, package=package.raw, repository=REPO)
        for side in SIDES:
            good = _example(package, service=service)
            good[side][field] = {"not_measured": "unreachable"}
            _assert_rejected(good, _observation(good), package)


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_reported_candidate_failures_retain_their_measurements(package, service):
    absent = {"not_measured": "not_reported_by_service"}
    for outcome in ("held", "rolled_back"):
        stage = _example(package, outcome=outcome, reason="operator_decision", service=service)
        candidate = stage["candidate"]
        ready = candidate["ready"]
        ready.update(status="degraded")
        if service == SERVICE:
            ready.update(source_assets=13, governance_enforced=False)
        else:
            ready.update(api_status="unavailable")
        assert _build(package, stage)["services"][0]["stage"] == stage
        if service == SERVICE:
            ready.update(status="building", source_assets=absent, source_assets_approved=absent, corpus_version=absent)
            candidate["health"]["tutor_submission_keys"] = absent
        else:
            ready["api_status"] = absent
        assert _build(package, stage)["ok"]
        for endpoint, key, value in (("health", "status", "private-marker"), ("ready", "status", "private-marker"),
                                     ("health", "commit", "0" * 40), ("ready", "revision", "other"),
                                     ("ready", "commit", "f" * 40)):
            wrong = deepcopy(stage)
            wrong["candidate"][endpoint][key] = value
            _assert_rejected(wrong, _observation(wrong), package)
        bad = deepcopy(stage)
        bad["candidate"]["ready"]["source_assets" if service == SERVICE else "api_status"] = "private-marker"
        _assert_rejected(bad, _observation(bad), package)


def test_healthy_incumbent_can_report_asset_loss(package, tmp_path, monkeypatch, capsys):
    for outcome in ("passed", "held", "rolled_back"):
        stage = _example(package, outcome=outcome, reason="checks_passed" if outcome == "passed" else "operator_decision")
        stage["incumbent"]["ready"]["source_assets"] = 13
        target = tmp_path / outcome
        target.mkdir()
        code, out, err, _ = _run_writer(target, monkeypatch, capsys, stage, _observation(stage))
        assert code == 0 and not err and json.loads(out)["services"][0]["ready"]["source_assets"] == 13
        stage["incumbent"]["ready"]["status"] = "degraded"
        _assert_rejected(stage, _observation(stage), package)
    for key, value in (("source_assets", 13), ("governance_enforced", False), ("status", "building")):
        stage = _example(package)
        stage["candidate"]["ready"][key] = value
        _assert_rejected(stage, _observation(stage), package)


def test_missing_window_preserves_positive_rollback_evidence(package):
    unknown = {"not_measured": "not_established"}
    stage = _example(package, outcome="held", reason="evidence_missing")
    stage.update(window=unknown, answer_requests=unknown, timely_answer_requests=unknown)
    assert _build(package, stage)["ok"]
    for metric, reason in (("verification-completion", "eg_sli_miss"), ("privacy-incidents", "stop_the_line")):
        missed = deepcopy(stage)
        missed["slis"][metric]["candidate"] = "1/1" if metric == "privacy-incidents" else "0/1"
        _assert_rejected(missed, _observation(missed), package)
        missed.update(outcome="rolled_back", reason=reason, stop_basis=_basis(reason))
        assert _build(package, missed)["ok"]
        missed["timely_answer_requests"] = 0
        _assert_rejected(missed, _observation(missed), package)
    stage.update(outcome="passed", reason="checks_passed")
    stage["candidate"]["percent"], stage["incumbent"]["percent"] = 10, 90
    _assert_rejected(stage, _observation(stage), package)


@pytest.mark.parametrize("name", EARLY)
def test_early_hold_allows_only_the_decided_external_stops(package, name):
    for reason in ("smoke_failed", "stop_the_line", "cusum_alarm", "eg_sli_miss", "ot_sli_miss", "sample_deadline"):
        stage = _example(package, name, outcome="held", reason=reason)
        if reason in ("smoke_failed", "stop_the_line", "cusum_alarm"):
            assert _build(package, stage)["ok"]
        else:
            _assert_rejected(stage, _observation(stage), package)


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_observed_environment_must_agree_with_stage(package, service, tmp_path, monkeypatch, capsys):
    stage = _example(package, "opt-in-cohort", service=service)
    seen = _observation(stage)
    for value in ("production", "private-marker", None):
        seen["health"]["environment"] = value
        _assert_rejected(stage, seen, package)
        code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
        assert code == 1 and not out and "private-marker" not in err and not (tmp_path / "records").exists()
    seen["health"]["environment"] = "development"
    assert _build(package, stage, seen)["ok"]


def test_input_refusals_keep_the_fixed_reason_and_accept_a_bom(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    observed = _observation(stage)
    stage["reason"] = "private-marker"
    code, out, error, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, observed)
    assert code == 2 and not calls and not out
    assert error.splitlines() == ["deployment_record: decision differs from stage evidence"]

    def bom(_export, _descriptions, work):
        work.write_bytes(b"\xef\xbb\xbf" + work.read_bytes())

    stage["reason"] = "checks_passed"
    code, out, error, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, observed, change=bom)
    assert code == 0 and json.loads(out)["ok"] and not error


@pytest.mark.parametrize("missing", SIDES)
def test_missing_traffic_tells_the_operator_which_side(package, tmp_path, monkeypatch, capsys, missing):
    from app.services.rollout import records

    stage = _example(package)
    seen = _observation(stage)
    seen["traffic"] = [r for r in seen["traffic"] if r["revision"] != stage[missing]["revision"]]
    reason = f"{missing} {stage[missing]['revision']} missing from traffic"
    with pytest.raises(records.StageRefused, match=reason):
        _build(package, stage, seen)
    code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, seen)
    assert code == 1 and not out and err.splitlines() == ["record: " + reason]
    assert not (tmp_path / "records").exists()


def test_output_file_is_not_a_duplicate_second(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    file = tmp_path / "records"
    file.write_text("leave alone", encoding="utf-8")
    code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 1 and not out and "output directory" in err and "second" not in err
    assert file.read_text(encoding="utf-8") == "leave alone"


@pytest.mark.parametrize("kind", ["is_symlink", "is_junction"])
def test_link_in_place_of_the_output_directory_is_refused(package, tmp_path, monkeypatch, capsys, kind):
    stage = _example(package)
    directory = tmp_path / "records"
    check = getattr(Path, kind)
    monkeypatch.setattr(Path, kind, lambda path: path == directory or check(path))
    code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 1 and not out and "unsafe stage output directory" in err
    assert not directory.exists()


def test_a_clock_behind_any_written_stage_refuses_without_writing(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    directory = tmp_path / "records"
    directory.mkdir()
    future = NOW + timedelta(seconds=1)
    record = _build(package, stage, _observation(stage, future))
    file = directory / (_stamp(future).replace(":", "") + "_100_0000.json")
    file.write_text(json.dumps(record), encoding="utf-8")
    code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 1 and not out and "a later stage record exists: check the clock" in err
    assert list(directory.iterdir()) == [file]


@pytest.mark.parametrize("failure", ["cleanup", "pipe"])
def test_successful_publication_is_final(package, monkeypatch, tmp_path, capsys, failure):
    import builtins

    stage = _example(package)
    with monkeypatch.context() as patch:
        if failure == "cleanup":
            unlink = Path.unlink

            def held(path, *args, **kwargs):
                if path.suffix == ".tmp":
                    raise PermissionError("private-marker")
                return unlink(path, *args, **kwargs)

            patch.setattr(Path, "unlink", held)
        else:
            def broken(*args, **kwargs):
                raise BrokenPipeError("private-marker")

            patch.setattr(builtins, "print", broken)
        code, _, err, _ = _run_writer(tmp_path, patch, capsys, stage, _observation(stage))
    assert code == 0 and "private-marker" not in err
    file, = (tmp_path / "records").glob("*.json")
    assert json.loads(file.read_bytes())["ok"]


def test_only_one_exclusive_temp_creation_when_access_is_denied(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    attempts = []
    original = writer.os.open

    def deny(path, flags, *args, **kwargs):
        if Path(path).suffix == ".tmp":
            attempts.append(flags)
            if len(attempts) > 1:
                raise AssertionError("must not spin")
            raise PermissionError("private-marker")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(writer.os, "open", deny)
    monkeypatch.setattr(writer.tempfile, "NamedTemporaryFile", lambda *a, **kw: pytest.fail("unbounded creation"))
    code, out, err, _ = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 1 and not out and "private-marker" not in err
    assert len(attempts) == 1 and attempts[0] & writer.os.O_EXCL and attempts[0] & writer.os.O_CREAT
    assert not list((tmp_path / "records").iterdir())


@pytest.mark.parametrize("option", ["--st", "--stage-in", "--stage-input"])
def test_no_stage_abbreviation_or_repeated_option_can_reach_a_read(package, tmp_path, monkeypatch, capsys, option):
    stage = _example(package)
    real = writer.main

    def replaced(argv):
        argv = [option if item == "--stage-input" else item for item in argv]
        if option == "--stage-input":
            argv.extend(["--commit", stage["incumbent"]["commit"]])
        return real(argv)

    monkeypatch.setattr(writer, "main", replaced)
    code, out, err, calls = _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 2 and not out and not calls and len(err.splitlines()) == 1
    assert not (tmp_path / "records").exists()


def test_abbreviated_stage_input_never_echoes_untrusted_option_values(capsys):
    with pytest.raises(SystemExit) as refused:
        writer.main(["--stage-in", "missing", "--commit", "0" * 40, "--private-marker"])
    out, err = capsys.readouterr()
    assert refused.value.code == 2 and not out and len(err.splitlines()) == 1 and "private-marker" not in err


def test_timestamps_require_one_spelling_even_with_a_permissive_runtime(package, monkeypatch):
    from app.services.rollout import records

    class Lenient(datetime):
        @classmethod
        def fromisoformat(cls, raw):
            return datetime.fromisoformat(raw.replace("T24:", "T00:"))

    for impl in (writer, records):
        monkeypatch.setattr(impl, "datetime", Lenient)
        for stamp in ("2026-01-01T24:00:00Z", "2026-01-01T00:00:00+00:00"):
            with pytest.raises(impl.StageRefused):
                impl._stamp(stamp)
        assert impl._stamp("2026-01-01T00:00:00Z") == START


def _reader_packet(rows):
    files = {}
    for record in rows:
        stem = record["recorded_utc"].replace(":", "")
        if not any("stage" in entry for entry in record["services"]):
            stem += "_000000_0000"
        files[stem + ".json"] = json.dumps(record, sort_keys=True) + "\n"
    assert len(files) == len(rows)
    return files


@pytest.fixture
def capture_stage(package, tmp_path, monkeypatch, capsys):
    def write(service, name, hour, *, new="2", old="1", outcome="passed", ordinary=None, start=1, settings=False):
        reason = "checks_passed" if outcome == "passed" else "operator_decision"
        pc = 10 if outcome == "held" else None
        stage = _example(package, name, service=service, outcome=outcome, reason=reason, percent=pc)
        stage["candidate"] = _side(package, service, new, stage["candidate"]["percent"])
        stage["incumbent"] = _side(package, service, old, stage["incumbent"]["percent"])
        if settings:
            side = stage["incumbent"]
            side["revision"] = side["ready"]["revision"] = service + "-00345-set"
        if name not in EARLY:
            stage["window"] = {"since": _stamp(START + timedelta(hours=start)),
                               "until": _stamp(START + timedelta(hours=start + 24))}
        now = START + timedelta(hours=hour)
        seen = _observation(stage, now)
        with monkeypatch.context() as patch:
            if ordinary is None:
                code, out, error, _ = _run_writer(tmp_path, patch, capsys, stage, seen)
                assert code == 0, error
                return json.loads(out)
            # Generate the ordinary writer's real snapshot and provenance envelope. Never call a provider.
            routes = [{"revisionName": row["revision"], "percent": row["percent"], "tag": row["tag"]}
                      for row in seen["traffic"]]
            details = {row["revision"]: {"metadata": {"name": row["revision"], "creationTimestamp": row["created_utc"]},
                                        "status": {"imageDigest": row["image_digest"]}} for row in seen["traffic"]}
            def describe(*_):
                if ordinary == "unread":
                    raise OSError("synthetic read failure")
                return {"metadata": {"name": service}, "status": {"traffic": routes, "url": seen["run_url"]}}
            patch.setattr(writer, "describe_service", describe)
            patch.setattr(writer, "describe_revision", lambda rev, *_: details[rev])
            patch.setattr(writer, "fetch_health", lambda _: seen["health"])
            patch.setattr(writer, "fetch_ready", lambda _: seen["ready"])
            record = writer.build_record(seen["commit"], seen["project"], seen["region"],
                                         [(service, seen["public_url"])], now, "123")
            bad = dict(stage["candidate"]["provenance"], verification="refused",
                       refusal_reason=sorted(writer.REFUSAL_REASONS)[0], binding=None)
            proofs = [] if ordinary in ("unread", "attempt") else [stage["incumbent"]["provenance"]]
            if ordinary in ("attempt", "split"):
                proofs.append(bad)
            writer.add_supply_chain(record, proofs, {service: SBOM}, "123")
            assert record["kind"] == ("refused_attempt" if ordinary == "attempt" else "deployment")
            return record
    return write


def _order_for(rows, stage, request=None):
    candidate = stage["candidate"]
    return stage_order.assess_stage_order(rows, service=stage["service"], environment=stage["environment"],
                                          revision=candidate["revision"], commit=candidate["commit"],
                                          digest=candidate["digest"], requested=request)


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("split", [False, True])
def test_containment_ends_only_the_interrupted_attempt(service, split, capture_stage, monkeypatch, capsys):
    rows = [capture_stage(service, name, i / 4) for i, name in enumerate(EARLY)]
    if split:
        rows.append(capture_stage(service, "canary", 26))
    rows.append(capture_stage(service, "shadow", 27, settings=True, ordinary="full"))
    stage = rows[0]["services"][0]["stage"]
    status = _order_for(rows, stage)
    assert not status["problems"] and not status["recorded_passes"] and status["next_stage"] == "shadow"
    assert _order_for(rows, stage, "production")["problems"]
    for outcome in ("held", "passed"):
        invalid = capture_stage(service, "canary", 27.5 if outcome == "held" else 28, settings=True, outcome=outcome)
        assert _cli_check(monkeypatch, capsys, _reader_packet([*rows, invalid]))["problems"]
    back = capture_stage(service, "canary", 29, settings=True, outcome="rolled_back")
    history = [*rows, back]
    assert not _cli_check(monkeypatch, capsys, _reader_packet(history))["problems"]
    assert _order_for(history, stage)["rolled_back_attempts"] == 1
    assert rollback_freeze.assess_freeze(list(enumerate(history)), service)["consecutive_rollbacks"] == 1
    shadow = capture_stage(service, "shadow", 30, settings=True)
    assert not _cli_check(monkeypatch, capsys, _reader_packet([*rows, shadow]))["problems"]
    wrong = capture_stage(service, "internal", 31, outcome="rolled_back", settings=True)
    assert _cli_check(monkeypatch, capsys, _reader_packet([*rows, wrong]))["problems"]


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_split_refusal_and_unread_traffic_do_not_poison_history(service, capture_stage, monkeypatch, capsys):
    rows = [capture_stage(service, name, i / 4) for i, name in enumerate(EARLY)]
    stage = rows[0]["services"][0]["stage"]
    unread = capture_stage(service, "shadow", 1, ordinary="unread")
    assert _order_for([*rows[:2], unread], stage)["problems"]
    recovered = capture_stage(service, "opt-in-cohort", 2)
    assert not _cli_check(monkeypatch, capsys, _reader_packet([*rows[:2], unread, recovered]))["problems"]
    split = capture_stage(service, "canary", 26, ordinary="split")
    back = capture_stage(service, "canary", 27, outcome="rolled_back")
    assert not _cli_check(monkeypatch, capsys, _reader_packet([*rows, split, back]))["problems"]
    assert _order_for([*rows, split], stage)["next_stage"] == "canary"
    changed = deepcopy(split)
    changed["services"][0]["traffic"][0]["revision"] = service + "-00004-oth"
    assert _order_for([*rows, changed], stage)["next_stage"] == "shadow"


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_cross_candidate_rollback_and_restage(service, capture_stage, monkeypatch, capsys):
    def ladder(new, old, offset):
        return [capture_stage(service, name, offset + hour, new=new, old=old, start=offset + 1)
                for name, hour in zip(stage_order.STAGES, (0, 0.25, 0.5, 26, 27), strict=True)]
    a, b = ladder("2", "1", 0), ladder("3", "2", 48)
    rollback_b = capture_stage(service, "canary", 76, new="3", old="2", start=49, outcome="rolled_back")
    rollback_a = capture_stage(service, "production", 77, start=52, outcome="rolled_back")
    history = a + b[:-1] + [rollback_b, rollback_a]
    assert not _cli_check(monkeypatch, capsys, _reader_packet(history))["problems"]
    restarted = capture_stage(service, "shadow", 78, old="3")
    assert not _cli_check(monkeypatch, capsys, _reader_packet(a + b + [restarted]))["problems"]


def test_frontend_attempt_explained_by_both_sides_with_zero_traffic(capture_stage):
    older = capture_stage(WEB, "shadow", 0, old="3", ordinary="full")
    before = capture_stage(WEB, "shadow", 1)
    attempt = capture_stage(WEB, "canary", 26, ordinary="attempt")
    after = capture_stage(WEB, "canary", 27, outcome="rolled_back")
    rows = [(f"{i}.json", row) for i, row in enumerate((older, before, attempt, after))]
    assert planner.previous_record(rows, WEB)[0] == "0.json"
    for index in (1, 3):
        changed = deepcopy(rows)
        del changed[index][1]["services"][0]["stage"]
        # The other complete stage still explains the attempt.
        assert planner.previous_record(changed, WEB)[0] == "0.json"
    unrelated = deepcopy(rows)
    unrelated[2][1]["services"][0]["traffic"][0]["image_digest"] = f"{IMAGE_REGISTRY}/{WEB}@sha256:" + "b"*64
    with pytest.raises(planner.RollbackRefused, match="previous release is ambiguous"):
        planner.previous_record(unrelated, WEB)


def test_frontend_plan_prints_missing_measurement_codes(capture_stage):
    rows = [(f"{i}.json", capture_stage(WEB, "shadow", i, old=old)) for i, old in enumerate(("3", "1"))]
    lines = planner.plan(rows, WEB, None, [], writer.DEFAULT_PROJECT, writer.DEFAULT_REGION)
    for field in ("corpus_version", "config package sha256"):
        assert f"  {field}: not_reported_by_service" in lines


def test_version_four_names_distinguish_stages_from_ordinary_records(capture_stage, monkeypatch, capsys):
    from test_phase12_rollback_freeze import _cli
    a = capture_stage(SERVICE, "canary", 26, outcome="rolled_back")
    b = capture_stage(SERVICE, "canary", 27, new="3", outcome="rolled_back")
    files = _reader_packet([a, b])
    assert _cli(monkeypatch, capsys, files)["frozen"]
    name = sorted(files)[-1]
    for remove_stage in (True, False):
        changed = dict(files)
        if remove_stage:
            del b["services"][0]["stage"]
            changed[name] = json.dumps(b)
        else:
            changed[name.replace(".json", "_000001_0000.json")] = changed.pop(name)
        for result in (_cli(monkeypatch, capsys, changed), _cli_check(monkeypatch, capsys, changed)):
            assert result["problems"]


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("at_canary", [False, True])
@pytest.mark.parametrize("change", ["digest-unread", "floating-same", "floating-settings"])
def test_partial_ordinary_read_still_allows_a_true_rollback(service, at_canary, change, capture_stage, monkeypatch, capsys):
    rows = [capture_stage(service, name, h) for name, h in zip(EARLY, (0, 0.25, 0.5), strict=True)]
    if at_canary:
        rows.append(capture_stage(service, "canary", 26))
    replaced = change == "floating-settings"
    previous = capture_stage(service, "canary" if at_canary and not replaced else "shadow", 27,
                             settings=replaced, ordinary="full")
    previous["ok"] = False
    for route in previous["services"][0]["traffic"]:
        if route["percent"]:
            if change == "digest-unread":
                route["image_digest"] = None
            else:
                route["latest_revision"] = True
    rows.append(previous)
    scope = rows[0]["services"][0]["stage"]
    assert _order_for(rows, scope)["next_stage"] == ("shadow" if replaced else "production" if at_canary else "canary")
    rollback = capture_stage(service, "canary", 28, outcome="rolled_back", settings=replaced)
    assert not _cli_check(monkeypatch, capsys, _reader_packet([*rows, rollback]))["problems"]


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("change", ["unnamed", "incomplete", "other-image"])
def test_partial_read_distinguishes_unread_from_a_known_contradiction(service, change, capture_stage):
    rows = [capture_stage(service, name, h) for name, h in zip(EARLY, (0, 0.25, 0.5), strict=True)]
    latest = capture_stage(service, "shadow", 2, ordinary="full")
    routed = next(r for r in latest["services"][0]["traffic"] if r["percent"])
    if change == "unnamed":
        routed["revision"] = None
    elif change == "incomplete":
        routed["percent"] = 99
    else:
        routed["image_digest"] = f"{IMAGE_REGISTRY}/{service}@sha256:" + "e" * 64
    rows.append(latest)
    scope = rows[0]["services"][0]["stage"]
    assert _order_for(rows, scope)["problems"]
    rows.append(capture_stage(service, "canary", 26))
    assert bool(_order_for(rows, scope)["problems"]) is (change == "other-image")


@pytest.mark.parametrize("reader", ["prefix", "closed"])
def test_a_reader_that_leaves_early_changes_nothing(package, tmp_path, reader):
    """Run the actual writer with simulated observations and a real broken stdout pipe."""
    import os

    stage = _example(package)
    seen = _observation(stage)
    service = stage["service"]
    work, answers, driver = tmp_path / "stage.json", tmp_path / "observed.json", tmp_path / "driver.py"
    work.write_text(json.dumps(stage), encoding="utf-8")
    answers.write_text(json.dumps({**seen, "service": service}), encoding="utf-8")
    driver.write_text("""
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import urllib.request

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
seen = json.loads(Path(sys.argv[1]).read_bytes())
reader = sys.argv[2]
script, sys.argv = sys.argv[3], sys.argv[3:]
rows = {row["revision"]: row for row in seen["traffic"]}

def observed(command, **kwargs):
    row = next((rows[word] for word in command if word in rows), None)
    if row:
        value = {"metadata": {"name": row["revision"], "creationTimestamp": row["created_utc"]},
                 "status": {"imageDigest": row["image_digest"]}}
    else:
        traffic = [{"revisionName": item["revision"], "latestRevision": item["latest_revision"],
                    "percent": item["percent"], "tag": item["tag"]} for item in rows.values()]
        value = {"metadata": {"name": seen["service"]}, "status": {"url": seen["run_url"], "traffic": traffic}}
    return subprocess.CompletedProcess(command, 0, json.dumps(value), "")

class Clock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat(seen["recorded_utc"])

def answer(request, **kwargs):
    field = request.full_url.rsplit("/", 1)[-1]
    return io.BytesIO(json.dumps(seen[field]).encode())

subprocess.run = observed
urllib.request.urlopen = answer
datetime.datetime = Clock
if reader == "closed":
    # Keep the entire record buffered until the explicit flush, even on a system with a large pipe.
    original = sys.stdout
    sys.stdout = sys.__stdout__ = io.TextIOWrapper(io.BufferedWriter(original.buffer, 65536), encoding="utf-8")
runpy.run_path(script, run_name="__main__")
""", encoding="utf-8")
    folder = tmp_path / "records"
    args = [sys.executable, "-I", "-B", "-S", str(driver), str(answers), reader, str(Path(writer.__file__).resolve()),
            "--stage-input", str(work), "--repository", REPO, "--commit", seen["commit"], "--backup-id", seen["backup_id"],
            "--sbom-digest", f"{service}={SBOM}", "--sbom-ci-run", "123",
            "--service", f"{service}={seen['public_url']}", "--write", str(folder)]
    if reader == "prefix":
        with subprocess.Popen(args, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                prefix = child.stdout.read(100)
                child.stdout.close()
                assert (child.wait(timeout=60), child.stderr.read()) == (0, b"")
            finally:
                if child.poll() is None:
                    child.kill()
            assert len(prefix) == 100 and prefix.startswith(b"{")
    else:
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, "wb") as pipe:
            result = subprocess.run(args, cwd=tmp_path, stdout=pipe, stderr=subprocess.PIPE, timeout=60)
        assert (result.returncode, result.stderr) == (0, b"")
    published, = folder.iterdir()
    assert published.suffix == ".json" and json.loads(published.read_bytes())["ok"] is True
