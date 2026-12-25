"""PD-252 admission evidence. Only the tests can recognise a synthetic scanner."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from app.services.rollout import results


def _package():
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package

    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


NOW = datetime(2027, 1, 13, 11, tzinfo=UTC)
SERVICE = "qcai-api"
NEW = ("qcai-api-00110-abc", "1"*40, "sha256:"+"2"*64)
OLD = ("qcai-api-00109-def", "3"*40, "sha256:"+"4"*64)
SHIPPED = _package()
VERSION = SHIPPED.sha256
MAJOR = int(SHIPPED.package_version.split(".")[0])
BINDING = (VERSION, "corpus-0123456789abcdef", "bm25f-v1", "abstention-p2-v1")
SCANNERS = frozenset({("synthetic-test", "1")})
MISSING = {"not_measured": "not_supplied"}


def _ago(seconds):
    return (NOW - timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _scan():
    return {
        "report": "qcai-image-scan", "format_version": 1, "service": SERVICE, "digest": NEW[2],
        "vulnerabilities": {"scanner": "synthetic-test", "scanner_version": "1",
                            "database_utc": "2027-01-11T00:00:00Z", "scanned_utc": "2027-01-11T08:00:00Z",
                            "critical": 0, "high": 2, "medium": 11, "low": 30, "unrated": 0},
        "licensed_text": {"fingerprint_set_sha256": "7"*64, "scanned_utc": "2027-01-11T08:10:00Z",
                          "files_scanned": 412, "files_not_read": 0, "passage_hits": 0, "path_hits": 0},
    }


def _recommission():
    def side(identity):
        return dict(zip(("revision", "commit", "digest", "config_package_sha256", "corpus_version",
                         "retrieval_gate", "threshold_version"), identity + BINDING, strict=True))

    return {
        "report": "qcai-recommission", "format_version": 1, "service": SERVICE, "environment": "development",
        "checked_utc": "2027-01-13T09:40:00Z", "candidate": side(NEW), "incumbent": side(OLD),
        "golden_run": {"not_measured": "no_change"}, "models": [],
        "capped_models": {"not_measured": "ranking_off"}, "claude_tutor": "off",
        "steps": {name: {"not_measured": "no_change"} for name in (
            "pin_behind_flag", "panel_without_generator", "corpus_release", "F-1", "F-2", "V-1", "V-3")},
    }


def _mixed():
    return {
        "report": "qcai-mixed-ledger", "format_version": 1, "checked_utc": "2027-01-12T07:00:00Z",
        "candidate": {"commit": NEW[1], "config_package_sha256": VERSION, "written": 12, "problems": 0},
        "incumbent": {"commit": OLD[1], "config_package_sha256": VERSION, "written": 12, "problems": 0},
        "records": 24, "by_package": {VERSION: 24}, "incumbent_answered_last": True,
    }


def _files(candidate="corpus-"+"e"*16, incumbent="corpus-"+"e"*16):
    from app.services.rollout.recommission_gate import Files

    return Files((incumbent, "e"*64), (candidate, "e"*64), {}, "bm25f-v1")


def _read(data, **changes):
    arguments = {"now": NOW, "environment": "development", "service": SERVICE}
    if data["report"] == "qcai-image-scan":
        return results.read_image_scan(data, **(arguments | dict(digest=NEW[2], scanners=SCANNERS) | changes))
    if data["report"] == "qcai-recommission":
        from app.services.rollout import recommission_gate

        controls = arguments | dict(candidate=NEW+BINDING, incumbent=OLD+BINDING,
                                    tutor_mode="off", ranking_mode="off") | changes
        if "binding" not in controls:
            new, old = controls["candidate"], controls["incumbent"]
            package = _package()
            controls["binding"] = recommission_gate.bind(
                candidate=new, incumbent=old, package=package, previous=package, environment=controls["environment"],
                gateway="off", ci_passed=True, files=_files(new and new[4], old and old[4]))
        return results.read_recommission(data, **controls)
    return results.read_mixed_ledger(data, **(dict(now=NOW, candidate=(NEW[1], VERSION),
                                                   incumbent=(OLD[1], VERSION)) | changes))


@pytest.mark.parametrize("factory", [_scan, _recommission, _mixed])
def test_admission_readers_validate_the_entire_envelope(factory):
    data = factory()
    result = _read(data)
    assert result.state == "passed" and result.problem is None
    for invalid in ({"unexpected": "untrusted"}, {"format_version": True}):
        dirty = data | invalid
        result = _read(dirty)
        assert result.state == "malformed" and "untrusted" not in result.problem
    reordered = {"format_version": 1} | data
    assert _read(reordered).state == "malformed"


@pytest.mark.parametrize("path,value,state", [
    ("service", "qcai-frontend", "other_candidate"), ("digest", OLD[2], "other_candidate"),
    ("vulnerabilities", {"not_measured": "od_3_open"}, "no_verdict"),
    ("licensed_text", {"not_measured": "no_private_fingerprints"}, "no_verdict"),
    ("vulnerabilities.critical", 1, "failed"), ("vulnerabilities.unrated", 1, "no_verdict"),
    ("licensed_text.path_hits", 1, "failed"), ("licensed_text.passage_hits", 1, "failed"),
    ("licensed_text.files_scanned", 0, "no_verdict"), ("licensed_text.files_not_read", 1, "no_verdict"),
    ("vulnerabilities.scanner", "other", "no_verdict"), ("vulnerabilities.scanner_version", "2", "no_verdict"),
    ("vulnerabilities.critical", False, "malformed"), ("licensed_text.files_scanned", True, "malformed"),
    ("licensed_text.fingerprint_set_sha256", "untrusted", "malformed"),
])
def test_image_scan_explains_each_refusal(path, value, state):
    data = _scan()
    parent, _, name = path.rpartition(".")
    (data[parent] if parent else data)[name] = value
    got = _read(data)
    assert got.state == state and got.problem == f"refused: image_scan: {state}: {path}"


def test_od3_never_accepts_an_injected_scanner_outside_development():
    assert results.read_image_scan(_scan(), now=NOW, environment="development", service=SERVICE,
                                   digest=NEW[2]).state == "no_verdict"
    for environment in ("preview", "staging", "production"):
        assert _read(_scan(), environment=environment).state == "no_verdict"
    data = _scan()
    data["vulnerabilities"] = {"not_measured": "od_3_open"}
    data["licensed_text"]["passage_hits"] = 1
    assert _read(data).state == "failed"
    data["digest"] = OLD[2]
    assert _read(data).state == "other_candidate"
    data["licensed_text"]["path_hits"] = []
    assert _read(data).state == "malformed"


@pytest.mark.parametrize("half", ["vulnerabilities", "licensed_text"])
@pytest.mark.parametrize("age,state", [(-1, "malformed"), (0, "passed"), (604799, "passed"),
                                      (604800, "passed"), (604801, "stale")])
def test_each_scan_has_seven_days(half, age, state):
    data = _scan()
    data[half]["scanned_utc"] = _ago(age)
    if half == "vulnerabilities":
        data[half]["database_utc"] = _ago(age+1)
    assert _read(data).state == state


@pytest.mark.parametrize("age,state", [(-1, "stale"), (0, "passed"), (172799, "passed"),
                                      (172800, "passed"), (172801, "stale")])
def test_scan_database_age_is_relative_to_the_scan(age, state):
    data = _scan()
    data["vulnerabilities"].update(scanned_utc=_ago(100), database_utc=_ago(100+age))
    assert _read(data).state == state


@pytest.mark.parametrize("age,state", [(-1, "malformed"), (0, "passed"), (86399, "passed"),
                                      (86400, "passed"), (86401, "stale")])
def test_recommission_is_current_for_one_day(age, state):
    assert _read(_recommission() | {"checked_utc": _ago(age)}).state == state


@pytest.mark.parametrize("side", ["candidate", "incumbent"])
@pytest.mark.parametrize("name,value", [
    ("revision", "qcai-api-00011-aaa"), ("commit", "6"*40), ("digest", "sha256:"+"6"*64),
    ("config_package_sha256", "6"*64), ("corpus_version", "corpus-"+"6"*16),
    ("retrieval_gate", "p1-floor"), ("threshold_version", "v-other"),
])
def test_recommission_binds_both_observed_identities(side, name, value):
    data = _recommission()
    data[side][name] = value
    got = _read(data)
    assert got.problem == f"refused: recommission: other_candidate: {side}.{name}"
    if name in ("retrieval_gate", "threshold_version", "config_package_sha256", "corpus_version"):
        identity = list((NEW if side == "candidate" else OLD)+BINDING)
        identity[list(data[side]).index(name)] = value
        state = "missing" if name == "config_package_sha256" else "no_verdict"
        assert _read(data, **{side: tuple(identity)}).state == state
    assert _read(data, **{side: None}).state == "missing"


def test_recommission_never_infers_unchanged_from_missing_or_changed_steps():
    data = _recommission()
    for step in data["steps"]:
        changed = deepcopy(data)
        changed["steps"][step] = {"not_measured": "missing"}
        assert _read(changed).problem == f"refused: recommission: no_verdict: steps.{step}"
        changed["steps"][step] = "e"*64
        assert _read(changed).state == "failed"
        del changed["steps"][step]
        assert _read(changed).state == "malformed"
    assert _read(data | {"models": [{}]}).state == "malformed"
    assert _read(data | {"golden_run": {"not_measured": "missing"}}).state != "passed"
    assert _read(data | {"capped_models": 0}).state == "passed"
    assert _read(data | {"capped_models": 1}).state == "failed"
    assert _read(data | {"capped_models": True}).state == "malformed"
    assert _read(data, tutor_mode="grounded").state == "other_candidate"
    assert _read(data | {"claude_tutor": "not_covered"}, tutor_mode="grounded").state == "passed"


@pytest.mark.parametrize("side", ["candidate", "incumbent"])
@pytest.mark.parametrize("name,value,state", [
    ("commit", "6"*40, "other_candidate"), ("config_package_sha256", "5"*64, "other_candidate"),
    ("problems", 1, "failed"), ("written", 0, "no_verdict"),
    ("written", True, "malformed"), ("written", -1, "malformed"), ("problems", [], "malformed"),
])
def test_ledger_rehearsal_counts_both_releases(side, name, value, state):
    data = _mixed()
    data[side][name] = value
    if name == "config_package_sha256":
        data["by_package"] = {VERSION: 12, value: 12}
    result = _read(data)
    assert result.problem == f"refused: mixed_ledger: {state}: {side}.{name}"


def test_ledger_rehearsal_balances_even_when_commits_share_one_package():
    data = _mixed()
    assert _read(data | {"incumbent_answered_last": False}).state == "failed"
    assert _read(data | {"incumbent_answered_last": 1}).state == "malformed"
    assert _read(data | {"records": 25}).state == "malformed"
    assert _read(data | {"records": 23, "by_package": {VERSION: 23}}).state == "malformed"
    assert _read(data | {"checked_utc": _ago(-1)}).state == "malformed"
    assert _read(data | {"checked_utc": _ago(10000000)}).state == "passed"
    data["incumbent"]["config_package_sha256"] = "3"*64
    data["by_package"] = {VERSION: 12, "3"*64: 12, "e"*64: 8}
    data["records"] = 32
    assert _read(data, incumbent=(OLD[1], "3"*64)).state == "passed"
    data["by_package"]["3"*64] = 11
    data["by_package"][VERSION] += 1
    assert _read(data, incumbent=(OLD[1], "3"*64)).state == "malformed"


def _drill(report, now=NOW, head="20261128_phase11_operations", last_release=None):
    from app.core.config_package import get_config_package

    return results.read_restore_drill(report, now=now, incumbent_head=head, last_release=last_release,
                                      dr=get_config_package().operations.dr)


def test_restore_drill_reader_agrees_with_the_existing_validator_on_tier_c():
    from test_restore_drill import RD, _tier_c_report

    original = _tier_c_report()
    assert not RD.report_problems(original)
    assert _drill(original).state == "passed"
    assert _drill(MISSING).state == "missing"
    assert _drill(original, head="another_head").state == "other_candidate"
    assert _drill(original, head=None).state == "missing"
    for name in original:
        partial = deepcopy(original)
        del partial[name]
        assert RD.report_problems(partial), name
        assert _drill(partial).state == "malformed", name

    # A successful summary cannot hide a contradiction in any of the three counts or two verifier reports.
    for path, bad in [
        ("tier", "L"), ("steps", list(reversed(original["steps"]))), ("order", []), ("lifetime_s", 0),
        ("compare_backup_id", original["backup_id"]), ("backup_id", ""), ("started_utc", "bad"),
        ("verified_utc", "2026-12-01T16:00:00Z"), ("restore_to_verified_s", 0),
        ("rto_s", 1), ("rto_s", original["rto_s"] + 1), ("within_rto", False), ("repoint_s", True),
        ("source.tables", False), ("target.rows", 22), ("backup_target.counts.security_events", True),
        ("backup_target.alembic_revision", []), ("compare.ok", False), ("compare.problems", ["changed"]),
        ("verify.ok", False), ("backup_verify.ok", False), ("verify.ledger.records", 1),
        ("verify.ledger.last_seq", 0), ("verify.security_log.problem_count", 1),
        ("backup_verify.security_log.events", 2), ("backup_verify.security_log.head_hash", None),
        ("backup_verify.ranking.mismatch", "state"), ("verify.ranking.first_mismatch_seq", False),
        ("teardown.created", ["a", "b", "b"]), ("teardown.dropped", ["qcai-db"]),
        ("teardown.listing", ["drill-clone"]), ("teardown.ok", False), ("ok", True),
    ]:
        report = deepcopy(original)
        obj = report
        names = path.split(".")
        for name in names[:-1]:
            obj = obj[name]
        obj[names[-1]] = bad
        if path == "ok":
            report["teardown"]["dropped"].append("qcai-db")
        assert RD.report_problems(report), path
        assert _drill(report).state == "malformed", path

    for side in ("source", "target"):
        report = deepcopy(original)
        report[side]["counts"]["rate_limit_counters"] += 1
        report[side]["rows"] += 1
        assert RD.report_problems(report)
        assert _drill(report).state == "malformed"


def test_restore_drill_denies_a_consistent_failure_and_forbidden_detail():
    from test_restore_drill import RD, _tier_c_report

    report = _tier_c_report()
    report["teardown"]["listing"].append("drill-scratch")
    report["ok"] = report["teardown"]["ok"] = False
    assert not RD.report_problems(report)
    assert _drill(report).problem == "refused: restore_drill: failed: ok"
    for field, value in (("backup_id", "https://invalid.example"), ("repoint_s", "untrusted")):
        report = _tier_c_report() | {field: value}
        assert RD.report_problems(report)
        assert _drill(report).state == "malformed" and value not in _drill(report).problem
    assert _drill(_tier_c_report() | {"extra": "untrusted"}).state == "malformed"


@pytest.mark.parametrize("age,state", [(-1, "malformed"), (0, "passed"), (92*86400-1, "passed"),
                                      (92*86400, "passed"), (92*86400+1, "stale")])
def test_drill_age_is_inclusive_but_the_production_record_must_precede_it(age, state):
    from test_restore_drill import _tier_c_report

    report = _tier_c_report()
    end = datetime.fromisoformat(report["finished_utc"])
    assert _drill(report, now=end+timedelta(seconds=age)).state == state
    for offset in (-1, 0, 1):
        observed = _drill(report, last_release=end+timedelta(seconds=offset))
        assert observed.state == ("passed" if offset < 0 else "stale")


def test_admission_gaps_cannot_be_supplied_as_successes():
    for name, reader in (("image_scan", results.read_image_scan), ("recommission", results.read_recommission),
                         ("mixed_ledger", results.read_mixed_ledger)):
        assert reader(MISSING).problem == f"refused: {name}: missing: {name}"
        assert reader({"not_measured": "not_supplied", "ok": True}).state == "malformed"


@pytest.mark.parametrize("name", ["service", "environment", "models", "golden_run"])
def test_recommission_rejects_foreign_scope_and_even_a_successful_change(name):
    data = _recommission()
    data[name] = {
        "service": "qcai-frontend", "environment": "production",
        "models": [{"adapter_id": "test-adapter", "from_version": "v1", "to_version": "v2",
                    "generated": 50, "failed": 0, "skipped": 0, "run_sha256": "a"*64,
                    "recommission_pass_sha256": "b"*64}],
        "golden_run": {"commit": NEW[1], "record_sha256": "c"*64, "golden_set_sha256": "d"*64,
                       "retrieval_gate": BINDING[2], "items": 50, "unmet": 0, "citations": 100,
                       "citations_resolved": 100},
    }[name]
    state = "other_candidate" if name in ("service", "environment") else "failed"
    assert _read(data).problem == f"refused: recommission: {state}: {name}"
    if name == "golden_run":
        data[name]["citations"] = False
        assert _read(data).state == "malformed"
    if name == "models":
        data[name][0]["adapter_id"] = "private/example"
        assert _read(data).state == "malformed"


@pytest.mark.parametrize("side", ["candidate", "incumbent"])
def test_a_missing_observed_release_cannot_be_replaced_by_the_recommission_report(side):
    expected = list((NEW if side == "candidate" else OLD) + BINDING)
    for index, field in enumerate(_recommission()[side]):
        with_gap = expected.copy()
        with_gap[index] = None
        got = _read(_recommission(), **{side: tuple(with_gap)})
        assert got.problem == f"refused: recommission: missing: {side}.{field}"


def test_mixed_rehearsal_checks_each_package_and_the_whole_chain():
    data = _mixed()
    for counts in ([], {"opaque": 24}, {VERSION: True}, {VERSION: 25, "e"*64: -1}):
        assert _read(data | {"by_package": counts}).state == "malformed"
    data["candidate"]["written"] = 0
    assert _read(data | {"incumbent_answered_last": False}).state == "failed"
    assert _read(data, incumbent=None).state == "missing"


def test_each_counter_and_age_is_required_even_if_a_scan_is_incomplete():
    data = _scan()
    for section in ("vulnerabilities", "licensed_text"):
        for field in data[section]:
            bad = deepcopy(data)
            bad[section][field] = []
            assert _read(bad).state == "malformed", (section, field)
    data["licensed_text"] = {"not_measured": "no_private_fingerprints"}
    data["vulnerabilities"]["critical"] = 1
    assert _read(data).state == "failed"


def _pair(stage="canary", *, service=SERVICE, same=False):
    import json
    import test_phase12_rollback_decision as d
    from test_phase12_rollback_freeze import _pin
    from test_phase12_stage_records import _packet

    package = _package()
    previous = {"internal": "shadow", "opt-in-cohort": "internal", "canary": "opt-in-cohort", "production": "canary"}[stage]
    if stage == "production":
        data, scope = d.passed_case(package)
    else:
        data, scope = d.full_case(package, step=previous)
        base, _ = d.case(package, service, settings_only=same, split=False)
        data.update(base)
        history = d.release_rows(package, service, settings_only=same, split=False)
        data["record_files"] = _packet(history[:("shadow", "internal", "opt-in-cohort").index(previous)+1])
        scope.update(service=service, candidate=d.sides(service)[0], since=None, until=None)
        data["traffic_intervals"] = MISSING
        data["supplied_slis"].update(since=d.utc(d.END-timedelta(days=7)), until=d.utc(d.END))
    scope.update(stage=stage, cohort_setting="on", cohort_fixture="opted-in")
    current = json.loads(data["record_files"][max(data["record_files"])])["services"][0]["stage"]
    data.update(provenance=current["candidate"]["provenance"], record_kind="deployment", image_scan=_scan(),
                restore_drill=MISSING, mixed_ledger=_mixed(), tutor_policy={"not_measured": "mode_off"})
    if service == SERVICE:
        data["ready"]["body"].update(retrieval_gate=BINDING[2], threshold_version=BINDING[3])
        old = current["incumbent"]
        origin = data["live"]["service_export"]["status"]["traffic"][1]["url"]
        data["incumbent_ready"] = {"url": origin+"/ready", "http_status": 200, "body": dict(
            old["ready"], retrieval_gate=BINDING[2], threshold_version=BINDING[3])}
        data["recommission"] = _recommission()
        for name in ("candidate", "incumbent"):
            side = current[name]
            data["recommission"][name].update(commit=side["commit"], digest=side["digest"],
                                                corpus_version=side["ready"]["corpus_version"])
        if same:
            data["mixed_ledger"] = MISSING
            data["supplied_slis"]["incumbent"]["commit"] = NEW[1]
    else:
        data["record_files"]["2027-01-01T000000Z_000001_0000.json"] = json.dumps({
            "recorded_utc": "2027-01-01T00:00:00Z", "record_version": 3, "kind": "deployment",
            "services": [{"service": SERVICE, "traffic": [{"percent": 100, "revision": OLD[0]}],
                          "health": {"commit": "7"*40}}]})
        data.update(smoke=d.smoke(service, previous), recommission=MISSING, mixed_ledger=MISSING, supplied_slis=MISSING,
                    request_counts=MISSING)
        data["image_scan"]["service"] = service
        data["operator_statement"].update(service=service, candidate=d.identity(scope["candidate"]))
        data["export"]["lines"] = []
    scope["records_tree"] = _pin(data["record_files"])
    return data, scope


def _schema():
    from app.services.rollout.schema_window import history_fingerprint
    sources = {"one.py": 'revision = "one"\ndown_revision = None\n'}
    pin = history_fingerprint(sources)["sha256"]
    return sources, dict(candidate="one", candidate_fingerprint=pin, incumbent="one", incumbent_fingerprint=pin)


def _admit(data, scope, **changes):
    import test_phase12_rollback_decision as d
    from app.services.rollout import admission, decision
    from scripts import rollout_guard

    pkg = _package()
    arguments = dict(reports=rollout_guard, default_package=pkg, package_for_major=lambda n: pkg if n == MAJOR else None,
                     question_set=d.QUESTIONS, index=d.INDEX, manifest=("corpus-"+"e"*16, False),
                     schema=_schema(), scanners=SCANNERS, utc_day=scope["now"].date(), files=_files())
    return admission.admit(data, decision.Scope(**scope), **(arguments | changes))


def _repin(data, scope, change):
    import json
    from test_phase12_rollback_freeze import _pin

    for name, text in data["record_files"].items():
        row = json.loads(text)
        for service in row["services"]:
            if "stage" in service:
                change(service["stage"])
        data["record_files"][name] = json.dumps(row)
    scope["records_tree"] = _pin(data["record_files"])


@pytest.mark.parametrize("stage", ["internal", "opt-in-cohort", "canary", "production"])
def test_complete_evidence_can_admit_each_step_once(stage):
    data, scope = _pair(stage)
    original = deepcopy(data)
    answer = _admit(data, scope)
    assert answer.decision == "admitted", answer.problems
    assert not answer.problems and not answer.breached
    assert data == original and answer.incumbent == OLD[0]
    if stage in ("internal", "opt-in-cohort"):
        assert answer.record is None
    elif stage == "canary":
        assert answer.record["name"] == "canary" and answer.record["outcome"] == "held"
        assert answer.record["reason"] == "evidence_missing" and answer.record["share"] == 10
        for key in ("window", "slis", "answer_requests", "timely_answer_requests"):
            assert answer.record[key] == {"not_measured": "not_established"}
    else:
        assert answer.record["share"] == 100 and answer.record["outcome"] == "passed"
        assert answer.record["name"] == "production" and answer.record["answer_requests"] == 200


def test_admission_checks_exactly_the_numbered_conditions_of_pd_252():
    from app.services.rollout.admission import CONDITIONS

    assert CONDITIONS == (
        "main_ci", "tagged_health_ready", "build_provenance", "image_scan", "restore_drill", "recommission",
        "schema_window", "slo_catalogue", "escalation_share", "no_open_stop", "rollback_freeze")
    _, scope = _pair()
    denied = _admit({}, scope, schema=None, question_set=None, manifest=None)
    assert denied.decision == "refused" and denied.record is None
    assert denied.failed_conditions == list(CONDITIONS)
    for item in ("refused: OD-3", "refused: OD-3 / unbound provenance", "refused: SLO catalogue missing",
                 "refused: tagged endpoints not established",
                 "refused: escalation share not reported", "refused: mixed_ledger: missing: mixed_ledger",
                 "refused: smoke: missing: smoke", "refused: main_ci: missing: main_ci"):
        assert item in denied.problems, denied.problems


@pytest.mark.parametrize("stage", ["internal", "opt-in-cohort", "canary", "production"])
@pytest.mark.parametrize("fault,expected", [
    ("red", "refused: stop: red_main"),
    ("later", "refused: main_ci: failed: latest_run"),
    ("trigger", "refused: stop: privacy_incident"),
    ("smoke", "refused: smoke: failed: out_of_scope"),
    ("index", "refused: operator_statement: missing: index"),
])
def test_an_open_stop_or_red_main_refuses_every_step_up(stage, fault, expected):
    data, scope = _pair(stage)
    changes = {}
    if fault in ("red", "later"):
        data["main_ci"]["candidate_run" if fault == "red" else "latest_run"]["conclusion"] = "failure"
    elif fault == "trigger":
        data["operator_statement"]["triggers"] = [
            {"trigger": "privacy_incident", "attribution": "candidate", "incident": "INC-2027-01-12"}]
    elif fault == "smoke":
        data["smoke"]["out_of_scope"]["cited"] = 1
    else:
        changes["index"] = None
    result = _admit(data, scope, **changes)
    assert result.decision == "refused" and result.record is None
    assert expected in result.problems, result.problems
    assert "no_open_stop" in result.failed_conditions


@pytest.mark.parametrize("name", ["record_kind", "provenance", "builder", "source", "digest"])
def test_unbound_provenance_and_refused_attempts_never_admit(name):
    data, scope = _pair()
    if name == "record_kind":
        data[name] = "refused_attempt"
    elif name == "provenance":
        data[name].update(binding="unbound_owner_exception", owner_exception="D-32")
    elif name == "builder":
        data["provenance"][name] = "untrusted"
    elif name == "source":
        data["provenance"][name]["branch"] = "staging"
    else:
        data["provenance"]["digest"] = OLD[2]
    denied = _admit(data, scope)
    assert denied.decision == "refused" and "build_provenance" in denied.failed_conditions
    assert "refused: OD-3 / unbound provenance" in denied.problems


@pytest.mark.parametrize("side", ["ready", "incumbent_ready"])
@pytest.mark.parametrize("name", ["commit", "revision", "config_package_sha256", "corpus_version",
                                  "threshold_version", "retrieval_gate", "url", "http_status", "status"])
def test_recommission_cannot_supply_its_own_readiness_observation(side, name):
    data, scope = _pair()
    response = data[side]
    if name == "url":
        response["url"] = data["incumbent_ready" if side == "ready" else "ready"]["url"]
    elif name == "http_status":
        response[name] = 503
    else:
        response["body"][name] = {"commit": "8"*40, "revision": "qcai-api-22222-aaa", "config_package_sha256": "8"*64,
                                  "corpus_version": "corpus-"+"4"*16}.get(name, "wrong")
    result = _admit(data, scope)
    assert result.decision == "refused" and "recommission" in result.failed_conditions
    assert any("recommission:" in x and ("missing:" in x or "other_candidate:" in x) for x in result.problems)
    assert result.record is None


@pytest.mark.parametrize("side", ["ready", "incumbent_ready"])
def test_a_gap_is_not_a_measurement_and_a_matched_gate_change_still_needs_w12_10(side):
    data, scope = _pair()
    data[side]["body"]["threshold_version"] = "altered"
    data["recommission"]["candidate" if side == "ready" else "incumbent"]["threshold_version"] = "altered"
    denied = _admit(data, scope)
    assert "refused: recommission: no_verdict: golden_run" in denied.problems
    data[side] = {"not_measured": "unreachable"}
    assert any("recommission: missing:" in x for x in _admit(data, scope).problems)


@pytest.mark.parametrize("by", ["candidate", "incumbent"])
@pytest.mark.parametrize("value,expected", [("10/100", None), ("11/100", "refused: escalation share above 10%"),
                                            (None, "refused: escalation share not reported")])
def test_the_escalation_share_is_reported_and_at_most_ten_percent(by, value, expected):
    data, scope = _pair()
    data["supplied_slis"]["rows"]["escalation-share"][by] = (
        {"value": value, "observations": 100} if value else MISSING)
    result = _admit(data, scope)
    assert result.decision == ("refused" if expected else "admitted"), result.problems
    if expected:
        assert expected in result.problems and result.failed_conditions == ["escalation_share"]


@pytest.mark.parametrize("span,age,ok", [(604800, 86400, True), (604800, 86399, True), (604800, 86401, False),
                                         (604799, 86400, False), (604801, 86400, False), (604800, -1, False)])
def test_the_pre_split_escalation_period_is_exactly_seven_days(span, age, ok):
    data, scope = _pair()
    data["supplied_slis"].update(since=_ago(span+age), until=_ago(age))
    assert (_admit(data, scope).decision == "admitted") is ok


def test_od3_is_a_hold_even_with_a_report_and_all_other_conditions_green():
    data, scope = _pair()
    denied = _admit(data, scope, scanners=frozenset())
    assert denied.decision == "refused" and denied.failed_conditions == ["image_scan"]
    assert "refused: OD-3" in denied.problems
    for gap in (MISSING, {"not_measured": "od_3_open"}):
        data["image_scan"] = gap
        assert "refused: OD-3" in _admit(data, scope).problems


def test_repeated_commit_does_not_exempt_revisions_from_the_tag_checks():
    data, scope = _pair(same=True)
    assert _admit(data, scope).decision == "admitted"
    rows = data["live"]["service_export"]["status"]["traffic"]
    rows[1]["url"] = rows[0]["url"]
    assert _admit(data, scope).decision == "refused"


def test_roll_back_to_the_incumbent_must_be_possible_after_the_proposed_split():
    data, scope = _pair()
    assert _admit(data, scope, manifest=None).decision == "refused"
    assert _admit(data, scope, manifest=("corpus-"+"e"*16, True)).decision == "refused"
    data["incumbent_ready"] = {"not_measured": "unreachable"}
    assert _admit(data, scope).decision == "refused"
    del data["live"]["service_export"]["status"]["traffic"][1]["tag"]
    assert "refused: incumbent has no tag" in _admit(data, scope).problems


def test_shadow_only_admission_and_the_verified_exit_are_independent_of_process_flags(monkeypatch):
    from app.services.rollout import admission

    monkeypatch.setenv("ROLLOUT_CONTROLLER", "plan")
    assert admission.shadow("development", _package()).decision == "admitted"
    for environment in ("preview", "production", "staging"):
        result = admission.shadow(environment, _package())
        assert result.decision == "refused"
        assert "refused: ROLLOUT_CONTROLLER needs the verified Phase 12 exit (DI-400)" in result.problems


def test_changed_head_or_fingerprint_refuses_even_when_both_commits_share_the_schema():
    data, scope = _pair()
    for field in _schema()[1]:
        sources, pins = _schema()
        pins[field] = "c"*64 if field.endswith("fingerprint") else "unknown"
        result = _admit(data, scope, schema=(sources, pins))
        assert result.decision == "refused" and result.failed_conditions == ["schema_window"]
        assert not any("unknown" in x for x in result.problems)


@pytest.mark.parametrize("stage", ["internal", "opt-in-cohort", "canary", "production"])
def test_a_changed_live_split_never_uses_the_earlier_snapshot(stage):
    data, scope = _pair(stage)
    rows = data["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"] += 1
    rows[1]["percent"] -= 1
    answer = _admit(data, scope)
    assert "refused: live: failed: traffic" in answer.problems and not answer.record


@pytest.mark.parametrize("stage", ["internal", "opt-in-cohort", "canary"])
def test_no_web_admission_depends_on_api_only_files(stage):
    data, scope = _pair(stage, service="qcai-frontend")
    answer = _admit(data, scope, schema=None, manifest=None)
    assert "incumbent_ready" not in data and not answer.failed_conditions, answer.problems
    assert answer.decision == "admitted"
    if stage == "canary":
        assert answer.record["share"] == 10 and answer.record["reason"] == "evidence_missing"
    data["incumbent_ready"] = MISSING
    assert "refused: packet: unexpected field" in _admit(data, scope).problems


def test_an_owner_must_attest_to_the_current_day_for_recorded_or_live_grounding():
    data, scope = _pair()
    data["health"]["body"]["claude_tutor"] = "grounded"
    data["recommission"]["claude_tutor"] = "not_covered"
    original = deepcopy(data["smoke"])
    data["smoke"].update(tutor_mode="grounded", tutor_scope={
        "excluded_from": ["recommissioning", "CUSUM", "X6"], "no_claude_evidence_for": ["AC-12-4", "AC-12-5"],
        "claude_answer_verification": "unverified"})
    data["smoke"]["in_scope"].update(generated=1, abstained=4)
    missing = "refused: grounded tutor owner decision P2-12-D-29 missing"
    assert missing in _admit(data, scope).problems
    data["tutor_policy"] = {
        "owner_decision": "P2-12-D-29",
        "limits": {"revision": NEW[0], "daily_micro_usd": 7_000_000, "principal_daily_turns": 30},
        "budget_day": {"registry": "claude-tutor", "day": NOW.date().isoformat(), "spent": 7_000_000},
        "scope": {"models": "claude_tutor_and_fallbacks", "excluded_from": ["recommissioning", "CUSUM", "X6"],
                  "no_claude_evidence_for": ["AC-12-4", "AC-12-5"]},
    }
    result = _admit(data, scope)
    assert result.decision == "admitted", result.problems
    assert _admit(data, scope, utc_day=NOW.date()-timedelta(days=1)).decision == "refused"
    data["tutor_policy"]["budget_day"]["spent"] += 1
    assert _admit(data, scope).decision == "refused"
    data["smoke"] = original
    del data["health"]["body"]["claude_tutor"]
    data["recommission"]["claude_tutor"] = "off"
    data["tutor_policy"] = MISSING
    _repin(data, scope, lambda stage: stage["candidate"]["health"].update(claude_tutor="grounded"))
    assert missing in _admit(data, scope).problems


def test_the_service_freeze_never_suppresses_an_independent_stop():
    from app.services.rollout import admission

    data, scope = _pair()
    data["smoke"]["out_of_scope"]["cited"] = 1
    with pytest.MonkeyPatch.context() as monkey:
        def frozen(history, service):
            assert history and service == SERVICE
            return {"problems": ["service frozen after consecutive canary rollbacks"]}
        monkey.setattr(admission, "assess_freeze", frozen)
        denied = _admit(data, scope)
        assert "rollback_freeze" in denied.failed_conditions and "smoke_failed" in denied.causes
        for step in ("internal", "opt-in-cohort"):
            assert _admit(*_pair(step)).decision == "admitted"


def test_the_development_cohort_is_held_until_an_anonymous_opt_in():
    data, scope = _pair("opt-in-cohort")
    for setting, fixture, reason in (("off", None, "cohort disabled"), ("on", "declined", "no synthetic product opt-in")):
        scope.update(cohort_setting=setting, cohort_fixture=fixture)
        answer = _admit(data, scope)
        assert answer.decision == "refused" and "refused: cohort held: "+reason in answer.problems
        assert answer.record["name"] == "opt-in-cohort" and answer.record["outcome"] == "held"
        assert answer.record["reason"] == "cohort_held" and answer.record["share"] == 0


def test_production_requires_both_sample_and_window_even_beside_a_passing_record():
    import test_phase12_rollback_decision as d

    data, scope = _pair("production")
    data["export"]["lines"].remove(next(line for line in data["export"]["lines"]
                                         if line["event"] == "http.request" and line["method"] == "POST"))
    assert "refused: canary window: minimum candidate requests not reached" in _admit(data, scope).problems
    data, scope = _pair("production")
    data["traffic_intervals"][0]["since"] = d.utc(scope["since"] + timedelta(seconds=1))
    assert "refused: canary window: traffic_intervals leave a gap or do not match --since and --until" in _admit(data, scope).problems
    scope["since"] += timedelta(seconds=1)
    data["supplied_slis"]["since"] = d.utc(scope["since"])
    assert _admit(data, scope).decision == "refused"
    data, scope = _pair("production")
    data["supplied_slis"]["rows"]["correct-abstention"]["candidate"]["value"] = "1/1"
    answer = _admit(data, scope)
    assert answer.decision == "refused" and any("trial record" in p for p in answer.problems)


def _tail_case():
    import test_phase12_rollback_decision as d

    data, scope = _pair("production")
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = d.utc(NOW)
    return data, scope


@pytest.mark.parametrize("event,values,cause", [
    ("http.request", dict(method="GET", route="/search", status=200, latency_ms=1), None),
    ("http.request", dict(method="PROPFIND", route="/search", status=405, latency_ms=5), None),
    ("http.request", dict(method=None, route="/search", status=500, latency_ms=1), "ot_sli_miss"),
    ("http.request", dict(method="GET", route="/search", status=200, latency_ms=None), "evidence_missing"),
    ("tutor.v2.run", dict(passed_v1=True, completed=False), "eg_sli_miss"),
    ("citations.unresolved_on_read", {}, "stop_the_line"),
    ("tutor.ledger.attempted", dict(decision=None), "evidence_missing"),
    ("v3.status", dict(queue={"open": 0, "age_p90_s": None}), None),
])
@pytest.mark.parametrize("offset", [0, 1799])
def test_the_export_tail_is_not_an_extension_of_the_soak(event, values, cause, offset):
    import test_phase12_rollback_decision as d

    data, scope = _tail_case()
    data["export"]["lines"].append(d.log(_package(), NEW, d.END+timedelta(seconds=offset), event, **values))
    result = _admit(data, scope)
    assert result.decision == ("refused" if cause else "admitted"), result.problems
    if cause:
        assert cause in result.causes and not result.record
    else:
        assert result.record["window"]["until"] == d.utc(d.END) and result.record["answer_requests"] == 200
    assert any("outside" in w and "--until" in w for w in result.warnings)


def test_quiet_tail_is_allowed_but_an_open_chart_or_out_of_bounds_line_is_not():
    import test_phase12_rollback_decision as d

    data, scope = _tail_case()
    assert _admit(data, scope).decision == "admitted"
    data["export"]["lines"].append(d.log(_package(), NEW, NOW, "citations.unresolved_on_read"))
    assert _admit(data, scope).decision == "refused"
    data, scope = _tail_case()
    pkg = _package()
    data["ready"]["body"].update(ranking_mode="shadow", ranking_setting="shadow",
                                  ranking={"parameters_sha256": pkg.ranking.parameters_sha256, "available": True},
                                  gateway={"registry": "development"})
    for seq in range(10, 14):
        data["export"]["lines"].append(d.log(pkg, NEW, d.END + timedelta(seconds=seq),
            "tutor.ledger.appended", seq=seq, record_hash=f"{seq:064x}", duplicate=False, delivery="delivered"))
        data["ranking_rows"].append({"kind": "outcome", "ledger_seq": seq, "record_hash": f"{seq:064x}",
                                     "model": pkg.ranking.static_models[0], "y": 0})
    decision = _admit(data, scope)
    assert "cusum_alarm" in decision.causes and decision.decision == "refused"
    data["ranking_rows"].pop()
    assert "refused: chart: incomplete replay or open X5 window" in _admit(data, scope).problems


def test_a_failed_mixed_rehearsal_remains_visible_beside_a_missing_recommission_report():
    data, scope = _pair()
    data["mixed_ledger"]["incumbent_answered_last"] = False
    data["recommission"] = MISSING
    data["incumbent_ready"] = {"not_measured": "unreachable"}
    result = _admit(data, scope)
    assert "refused: mixed_ledger: failed: incumbent_answered_last" in result.problems
    assert "refused: recommission: missing: recommission" in result.problems


def test_data_cannot_supply_a_private_fixture_a_scanner_or_an_exit():
    data, scope = _pair()
    for key in ("scanners", "question_set", "cohort_fixture", "phase12_exit_passed", "recorded_tutor_modes"):
        denied = _admit(data | {key: "lqs/private-marker"}, scope)
        assert denied.decision == "refused" and "refused: packet: unexpected field" in denied.problems
        assert "private-marker" not in repr(denied)


def _frozen(service):
    import test_phase12_rollback_decision as d
    import test_phase12_stage_records as t

    pkg = _package()
    rows = []
    for _ in range(2):
        for name in (*t.EARLY, "canary"):
            stage = t._example(pkg, name, service=service)
            if name == "canary":
                stage.update(outcome="rolled_back", reason="smoke_failed", stop_basis=t._basis("smoke_failed"))
                stage["candidate"]["percent"], stage["incumbent"]["percent"] = 0, 100
                for field in ("window", "slis", "answer_requests", "timely_answer_requests"):
                    stage[field] = {"not_measured": "not_established"}
            when = d.START - timedelta(days=3) + timedelta(seconds=len(rows))
            rows.append(t._build(pkg, stage, t._observation(stage, when)))
    return t._packet(rows)


@pytest.mark.parametrize("requested", ["internal", "opt-in-cohort", "canary", "production"])
@pytest.mark.parametrize("service", [SERVICE, "qcai-frontend"])
def test_a_freeze_is_per_service_and_only_blocks_canary_or_production(service, requested):
    from test_phase12_rollback_freeze import _pin

    data, scope = _pair(requested)
    data["record_files"].update(_frozen(service))
    scope["records_tree"] = _pin(data["record_files"])
    got = _admit(data, scope)
    if service == SERVICE and requested in ("canary", "production"):
        assert got.failed_conditions == ["rollback_freeze"], got.problems
        assert got.problems == ["refused: service frozen after consecutive canary rollbacks"]
    else:
        assert got.decision == "admitted", got.problems


def test_a_production_verdict_is_never_reused_without_the_exact_history():
    from test_phase12_rollback_freeze import _pin

    data, scope = _pair("production")
    scope["records_tree"] = "a"*40
    assert _admit(data, scope).decision == "refused"
    files = data["record_files"]
    del files[max(files)]
    scope["records_tree"] = _pin(files)
    denied = _admit(data, scope)
    assert not denied.record and "refused: passed canary record missing" in denied.problems


def test_a_canary_opening_requires_measured_modes_and_a_way_back():
    import json
    from test_phase12_rollback_freeze import _pin

    data, scope = _pair()
    data["health"]["body"]["tutor_submission_keys"] = "replay-only"
    result = _admit(data, scope)
    assert result.decision == "refused" and not result.record
    assert any("incumbent mode" in message for message in result.problems)
    data, scope = _pair()
    files = data["record_files"]
    row = json.loads(files[max(files)])
    row["services"][0]["stage"]["candidate"]["commit"] = OLD[1]
    files[max(files)] = json.dumps(row)
    scope["records_tree"] = _pin(files)
    assert _admit(data, scope).decision == "refused"


@pytest.mark.parametrize("step", ["internal", "opt-in-cohort", "canary", "production"])
def test_fresh_snapshot_cannot_precede_the_newest_stage_record(step):
    import test_phase12_rollback_decision as d

    data, scope = _pair(step)
    # The canary pass is END+1s. An earlier capture held a different history.
    if step == "production":
        data["live"]["observed_utc"] = d.utc(d.END)
    else:
        from test_phase12_rollback_freeze import _pin
        import json
        files = data["record_files"]
        row = json.loads(files.pop(max(files)))
        row["recorded_utc"] = d.utc(d.END+timedelta(seconds=1))
        files["2027-01-13T103001Z.json"] = json.dumps(row)
        scope["records_tree"] = _pin(files)
    result = _admit(data, scope)
    assert result.decision == "refused" and not result.record and "refused: live: stale: observed_utc" in result.problems


@pytest.mark.parametrize("change", ["corpus", "package", "tag", "duplicate", "third"])
def test_a_ready_pair_cannot_rebind_both_sides_to_a_different_release(change):
    data, scope = _pair(same=True)
    rows = data["live"]["service_export"]["status"]["traffic"]
    if change in ("corpus", "package"):
        field = "corpus_version" if change == "corpus" else "config_package_sha256"
        for key, name in (("ready", "candidate"), ("incumbent_ready", "incumbent")):
            data[key]["body"][field] = data["recommission"][name][field] = (
                "corpus-"+"1"*16 if change == "corpus" else "9"*64)
    elif change == "tag":
        data["incumbent_ready"]["url"] = rows[0]["url"] + "/ready"
    elif change == "duplicate":
        rows.append(dict(rows[1], percent=0))
    else:
        rows.append(dict(rows[1], revisionName="qcai-api-00111-zzz", percent=0))
        rows[1].pop("tag")
        rows[1].pop("url")
    assert _admit(data, scope).decision == "refused"


def test_website_and_api_both_refuse_missing_catalogue_or_missing_stage_proof():
    for service in (SERVICE, "qcai-frontend"):
        data, scope = _pair("internal", service=service)
        result = _admit(data, scope, package_for_major=lambda _: None)
        assert "refused: SLO catalogue missing" in result.problems
        data["record_files"] = []
        assert _admit(data, scope).decision == "refused"


def test_no_scanner_or_observation_can_substitute_for_the_drill_outside_development():
    data, scope = _pair("internal")
    scope["environment"] = data["health"]["body"]["environment"] = "production"
    data["operator_statement"]["environment"] = data["smoke"]["environment"] = "production"
    data["recommission"]["environment"] = "production"
    _repin(data, scope, lambda stage: stage.update(environment="production"))
    result = _admit(data, scope)
    assert "refused: restore-drill record missing (DI-154)" in result.problems
    assert "refused: ROLLOUT_CONTROLLER needs the verified Phase 12 exit (DI-400)" in result.problems
    assert "refused: OD-3" in result.problems
    assert not result.record


@pytest.mark.parametrize("key", ["record_files", "live", "health", "ready", "incumbent_ready", "smoke", "export",
                                 "main_ci", "operator_statement", "supplied_slis", "image_scan", "recommission",
                                 "provenance", "record_kind", "mixed_ledger", "ranking_rows", "x5_closures"])
def test_damaged_parts_do_not_hide_an_unrelated_trigger_or_repeat_text(key):
    data, scope = _pair()
    if key == "main_ci":
        data["smoke"]["out_of_scope"]["cited"] = 1
    else:
        data["main_ci"]["candidate_run"]["conclusion"] = "failure"
    for value in (["private-marker"], {"opaque": "private-marker"}):
        data[key] = value
        answer = _admit(data, scope)
        assert answer.decision == "refused" and "private-marker" not in repr(answer)
        assert ("smoke_failed" if key == "main_ci" else "stop_the_line") in answer.causes


def test_an_operational_stop_cannot_consume_the_cohort_policy_hold():
    data, scope = _pair("opt-in-cohort")
    scope.update(cohort_setting="off", cohort_fixture=None)
    data["smoke"]["out_of_scope"]["cited"] = 1
    result = _admit(data, scope)
    assert "smoke_failed" in result.causes and result.record is None
    assert "refused: cohort held: cohort disabled" in result.problems


def test_private_provenance_and_invalid_packet_keys_are_never_in_a_diagnostic():
    data, scope = _pair()
    data["provenance"]["private-marker"] = "private-marker"
    refused = _admit(data, scope)
    assert "refused: OD-3 / unbound provenance" in refused.problems
    assert "private-marker" not in repr(refused)


def test_the_second_record_of_a_consumed_step_cannot_be_admitted_again():
    for requested, other in (("internal", "opt-in-cohort"), ("opt-in-cohort", "internal"),
                             ("opt-in-cohort", "canary"), ("canary", "internal")):
        data, scope = _pair(other)
        scope["stage"] = requested
        data["smoke"]["stage"] = {"internal": "shadow", "opt-in-cohort": "internal",
                                    "canary": "opt-in-cohort"}[requested]
        answer = _admit(data, scope)
        assert "refused: requested stage is not next for this service and candidate" in answer.problems
        assert answer.record is None


def test_canary_cannot_admit_a_revision_after_the_split_has_already_started():
    from test_phase12_rollback_freeze import _pin
    import test_phase12_rollback_decision as d
    import test_phase12_stage_records as t

    data, scope = _pair()
    data["record_files"] = t._packet(d.release_rows(_package()))
    scope["records_tree"] = _pin(data["record_files"])
    data["live"] = d.live()
    denied = _admit(data, scope)
    assert "refused: live share differs from stage" in denied.problems and denied.record is None


def test_no_part_of_the_observation_gap_can_authorize_a_rollback_target_after_a_split():
    data, scope = _pair()
    data["live"]["incumbent_export"] = {"not_measured": "absent"}
    answer = _admit(data, scope)
    assert answer.record is None and "refused: live: failed: incumbent_export" in answer.problems


def test_tier_c_takes_the_six_unmodified_cli_step_reports(tmp_path, monkeypatch):
    import json

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from test_restore_drill import RD, _tier_c_report

    url = "sqlite:///" + (tmp_path / "drill.db").as_posix()
    monkeypatch.setattr(RD, "_AMBIENT_URL", url)
    engine = create_engine(url)
    try:
        RD.build_source(engine)
        RD.seed_synthetic_rows(sessionmaker(bind=engine), now=NOW)
    finally:
        engine.dispose()

    report = _tier_c_report()
    for step, mode in (("source", "counts"), ("target", "counts"), ("backup_target", "counts"),
                       ("compare", "compare"), ("verify", "verify"), ("backup_verify", "verify")):
        path = tmp_path / (step + ".json")
        files = [str(tmp_path / name) for name in ("source.json", "target.json")] if mode == "compare" else []
        assert RD.main([mode, *files, "--report", str(path)]) == 0
        report[step] = json.loads(path.read_text(encoding="utf-8"))
        assert report[step]["report"] == "restore-drill-" + mode
    head, = report["target"]["alembic_revision"]
    assert RD.report_problems(report) == []
    assert _drill(report, head=head).state == "passed"
    for step in ("source", "target", "backup_target", "compare", "verify", "backup_verify"):
        other_steps = {"restore-drill-counts", "restore-drill-compare", "restore-drill-verify"} - {report[step]["report"]}
        for label in sorted(other_steps):
            bad = report | {step: report[step] | {"report": label}}
            assert _drill(bad, head=head).state == "malformed", (step, label)
        for extra in ({"report": None}, {"report": "wrong"}, {"unexpected": 1}):
            bad = report | {step: report[step] | extra}
            assert _drill(bad, head=head).state == "malformed", (step, extra)
    for name in ("source_tables", "target_tables"):
        expected = report["compare"][name]
        for wrong in (expected + 1, float(expected), True):
            assert _drill(report | {"compare": report["compare"] | {name: wrong}}, head=head).state == "malformed"


@pytest.mark.parametrize("key", ["started_utc", "restore_started_utc", "verified_utc", "finished_utc"])
def test_tier_c_accepts_either_utc_suffix_only_for_drill_times(key):
    from test_restore_drill import RD, _tier_c_report

    report = _tier_c_report()
    prefix = report[key].removesuffix("Z")
    report[key] = prefix + "+00:00"
    assert RD.report_problems(report) == []
    assert _drill(report).state == "passed"
    for suffix in ("+01:00", "-00:00", "", "Z+00:00"):
        assert _drill(report | {key: prefix + suffix}).state == "malformed"
    assert _read(_recommission() | {"checked_utc": _ago(5).replace("Z", "+00:00")}).state == "malformed"


@pytest.mark.parametrize("part", ["compare", "verify", "backup_verify"])
def test_a_consistently_failed_drill_step_cannot_be_summarised_as_passing(part):
    from test_restore_drill import RD, _counts, _failed_compare, _ranking, _tier_c_report

    report = _tier_c_report()
    if part == "compare":
        report.update(target=_counts(security_events=3, rate_limit_counters=4), compare=_failed_compare())
    else:
        report[part].update(ok=False, ranking=_ranking(False))
    assert RD.report_problems(report)
    assert _drill(report).state == "malformed"
    report["ok"] = False
    assert RD.report_problems(report) == []
    assert _drill(report).state == "failed"


@pytest.mark.parametrize("side", ["candidate", "incumbent", None])
@pytest.mark.parametrize("attempt", ["current", "previous", "unrelated"])
def test_grounding_is_scoped_to_the_candidate_across_all_attempts(attempt, side):
    import json

    import test_phase12_rollback_decision as d
    import test_phase12_stage_records as t
    from test_phase12_rollback_freeze import _pin

    data, scope = _pair()
    rows = [json.loads(data["record_files"][name]) for name in sorted(data["record_files"])]
    shadow = rows[0]["services"][0]["stage"]
    if attempt == "current":
        if side:
            shadow[side]["health"]["claude_tutor"] = "grounded"
            rows[0]["services"][0]["health"] = deepcopy(shadow["incumbent"]["health"])
    else:
        package = _package()
        earlier = []
        for i, name in enumerate(("shadow", "internal")):
            stage = t._example(package, name)
            for key in ("candidate", "incumbent"):
                stage[key] = deepcopy(shadow[key])
            if attempt == "unrelated":
                stage["candidate"]["revision"] = "qcai-api-00108-zzz"
                stage["candidate"]["ready"]["revision"] = stage["candidate"]["revision"]
            if side and name == "shadow":
                stage[side]["health"]["claude_tutor"] = "grounded"
            if name == "internal":
                stage.update(outcome="rolled_back", reason="smoke_failed", stop_basis=t._basis("smoke_failed"))
            earlier.append(t._build(package, stage, t._observation(stage, d.OPENED - timedelta(minutes=20-i))))
        rows = earlier + rows
    data["record_files"] = t._packet(rows)
    scope["records_tree"] = _pin(data["record_files"])
    result = _admit(data, scope)
    if side and attempt != "unrelated":
        assert "refused: grounded tutor owner decision P2-12-D-29 missing" in result.problems
        assert result.decision == "refused" and result.record is None
        assert all("grounded tutor" in p for p in result.problems), result.problems
    else:
        assert result.decision == "admitted", result.problems


@pytest.mark.parametrize("offset", [-5, 5])
@pytest.mark.parametrize("event", ["startup", "http.request"])
def test_a_dormant_third_revision_is_outside_the_measured_pair(offset, event):
    import test_phase12_rollback_decision as d

    data, scope = _tail_case()
    third = ("qcai-api-00108-zzz", "8"*40, "sha256:"+"8"*64)
    traffic = data["live"]["service_export"]["status"]["traffic"]
    traffic.append({"revisionName": third[0], "tag": "c-"+"8"*12,
                    "url": traffic[1]["url"].replace("3"*12, "8"*12)})
    fields = (dict(governance_enforced=True) if event == "startup" else
              dict(method="GET", route="/ready", status=200, latency_ms=3))
    data["export"]["lines"].append(d.log(_package(), third, d.END+timedelta(seconds=offset), event, **fields))
    answer = _admit(data, scope)
    assert answer.decision == "admitted" and answer.causes == ["checks_passed"], answer.problems


@pytest.mark.parametrize("revision", [NEW[0], OLD[0], None, "unknown"])
def test_tail_requires_the_expected_commit_and_a_known_revision(revision):
    import test_phase12_rollback_decision as d

    data, scope = _tail_case()
    line = d.log(_package(), (revision, "9"*40), d.END+timedelta(seconds=5), "startup", governance_enforced=True)
    data["export"]["lines"].append(line)
    answer = _admit(data, scope)
    assert "refused: revision after --until not established" in answer.problems
    assert answer.decision == "refused" and answer.record is None


def test_shared_and_held_misses_are_each_a_reason_to_refuse_production():
    import test_phase12_rollback_decision as d

    data, scope = _tail_case()
    for side in (NEW, OLD):
        data["export"]["lines"].append(d.log(_package(), side, d.END+timedelta(seconds=5),
            "http.request", method="GET", route="/search", status=500, latency_ms=2))
    shared = _admit(data, scope)
    assert "refused: shared_ot_miss" in shared.problems and "shared_ot_miss" in shared.causes
    assert shared.decision == "refused" and shared.record is None
    data, scope = _tail_case()
    data["supplied_slis"]["rows"]["escalation-share"]["candidate"] = {"value": "11/100", "observations": 100}
    held = _admit(data, scope)
    assert "refused: hold_sli_miss" in held.problems and "hold_sli_miss" in held.causes
    assert held.decision == "refused" and held.record is None


@pytest.mark.parametrize("mode", ["off", "shadow"])
@pytest.mark.parametrize("capped", [{"not_measured": "ranking_off"}, 0, 2])
def test_the_ranking_gap_requires_observed_ranking_off(mode, capped):
    data, scope = _pair()
    data["ready"]["body"].update(ranking_mode=mode, ranking_setting=mode)
    data["recommission"]["capped_models"] = capped
    answer = _admit(data, scope)
    if capped == 2:
        assert "refused: recommission: failed: capped_models" in answer.problems
    elif capped and mode != "off":
        assert "refused: recommission: no_verdict: capped_models" in answer.problems
    else:
        assert answer.decision == "admitted", answer.problems


@pytest.mark.parametrize("fault", ["stale", "foreign", "missing", "malformed"])
def test_no_share_is_reserved_for_an_absent_measurement(fault):
    data, scope = _pair()
    if fault == "stale":
        data["supplied_slis"].update(since=_ago(604800+90000), until=_ago(90000))
    elif fault == "foreign":
        data["supplied_slis"]["candidate"]["commit"] = "9"*40
    else:
        data["supplied_slis"] = MISSING if fault == "missing" else {}
    answer = _admit(data, scope)
    assert "escalation_share" in answer.failed_conditions
    assert ("refused: escalation share not reported" in answer.problems) is (fault == "missing")


@pytest.mark.parametrize("key", ["live", "record_files"])
def test_a_missing_input_cannot_establish_that_a_tag_is_absent(key):
    data, scope = _pair()
    data[key] = MISSING
    result = _admit(data, scope)
    assert result.decision == "refused" and "refused: incumbent has no tag" not in result.problems
    assert "recommission" in result.failed_conditions
    if key == "record_files":
        assert "refused: escalation share not reported" not in result.problems


@pytest.mark.parametrize("enabled,assets,approved,allowed", [
    (True, 14, 14, True), (True, 0, 0, True), (False, 14, 14, False), (1, 14, 14, False),
    (True, 14, 13, False), (True, 13, 14, False), (True, -1, -1, False), (True, None, None, False),
    (True, True, 1, False), (True, 1, True, False), (True, 1.0, 1, False), (True, 1, 1.0, False),
])
def test_canary_requires_governed_incumbent_assets(enabled, assets, approved, allowed):
    data, scope = _pair()
    data["incumbent_ready"]["body"].update(governance_enforced=enabled, source_assets=assets,
                                            source_assets_approved=approved)
    result = _admit(data, scope)
    if allowed:
        assert result.decision == "admitted", result.problems
    else:
        assert "refused: incumbent /ready service checks failed" in result.problems
        assert result.record is None and "tagged_health_ready" in result.failed_conditions


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("case", ["good", "wrong_head", "missing", "passed", "held", "unreadable", "inconsistent"])
def test_drill_requires_the_serving_schema_and_known_production_history(environment, case, monkeypatch):
    from app.services.rollout import decision
    from app.services.rollout.schema_window import history_fingerprint
    from test_restore_drill import _tier_c_report

    data, scope = _pair("internal")
    scope["environment"] = data["health"]["body"]["environment"] = environment
    for key in ("operator_statement", "smoke", "recommission"):
        data[key]["environment"] = environment
    _repin(data, scope, lambda row: row.update(environment=environment))
    report = _tier_c_report()
    serving, = report["target"]["alembic_revision"]
    files = {"old.py": f'revision = "{serving}"\ndown_revision = None\n'}
    old_pin = history_fingerprint(files)["sha256"]
    files["next.py"] = f'revision = "next"\ndown_revision = "{serving}"\ndef upgrade():\n    pass\n'
    schema = files, dict(incumbent=serving, incumbent_fingerprint=old_pin, candidate="next",
                         candidate_fingerprint=history_fingerprint(files)["sha256"])
    data["restore_drill"] = report
    expected = None
    if case == "wrong_head":
        for name in ("source", "target"):
            report[name]["alembic_revision"] = ["next"]
        expected = "refused: restore_drill: other_candidate: alembic_revision"
    if case == "missing":
        data["restore_drill"] = MISSING
        expected = "refused: restore-drill record missing (DI-154)"
    if case in ("passed", "held"):
        # No real opt-in outside development yet. Supply a prior production outcome at the
        # context boundary, after validating the actual packet, to exercise the age comparison.
        original = decision.context

        def prior_release(*args, **kwargs):
            ctx = original(*args, **kwargs)
            assert ctx.history_ok
            stage = {"name": "production", "environment": environment, "outcome": case}
            row = {"kind": "deployment", "recorded_utc": "2027-01-02T12:00:00Z",
                   "services": [{"service": SERVICE, "stage": stage}]}
            ctx.history.insert(0, ("2027-01-02T120000Z.json", row))
            if case == "passed":
                older = row | {"recorded_utc": "2026-11-29T12:00:00Z"}
                ctx.history.insert(0, ("2026-11-29T120000Z.json", older))
            return ctx

        monkeypatch.setattr(decision, "context", prior_release)
        if case == "passed":
            expected = "refused: restore_drill: stale: finished_utc"
    if case in ("unreadable", "inconsistent"):
        if case == "unreadable":
            scope["records_tree"] = "0"*40
        else:
            _repin(data, scope, lambda row: row.update(name="invalid"))
        expected = "refused: last production record not established"

    answer = _admit(data, scope, schema=schema)
    assert "refused: OD-3" in answer.problems
    assert ("restore_drill" in answer.failed_conditions) is bool(expected), answer.problems
    if expected:
        assert expected in answer.problems


def test_each_packet_key_has_its_own_refusal():
    data, scope = _pair()
    for key in data:
        partial = data.copy()
        del partial[key]
        answer = _admit(partial, scope)
        assert "refused: packet: missing " + key in answer.problems, key
        assert answer.decision == "refused" and answer.record is None


@pytest.mark.parametrize("suffix", ["", "-pa", "-t1", "-t123456", "-r012abc", None])
def test_matching_incumbent_urls_still_need_a_build_tag(suffix):
    data, scope = _pair()
    row = data["live"]["service_export"]["status"]["traffic"][1]
    new_tag = "previous" if suffix is None else "c-" + OLD[1][:12] + suffix
    row["url"] = row["url"].replace(row["tag"], new_tag)
    row["tag"] = new_tag
    data["incumbent_ready"]["url"] = row["url"] + "/ready"
    result = _admit(data, scope)
    if suffix is None:
        assert "refused: incumbent has no tag" in result.problems and result.record is None
    else:
        assert result.decision == "admitted", result.problems


@pytest.mark.parametrize("field", ["ranking_rows", "x5_closures"])
def test_filled_chart_evidence_conflicts_with_disabled_ranking(field):
    data, scope = _pair()
    assert data["ready"]["body"]["ranking_mode"] == "off"
    data[field] = [{"kind": "outcome"}]
    result = _admit(data, scope)
    assert f"refused: {field}: inconsistent chart evidence" in result.problems
    assert result.decision == "refused" and "no_open_stop" in result.failed_conditions


@pytest.mark.parametrize("flag", ["false", "true", 1, True])
def test_the_exit_requires_the_boolean_true(flag):
    from types import SimpleNamespace
    from app.services.rollout import admission

    package = SimpleNamespace(raw={"flag_policy": {"phase12_exit_passed": flag}})
    answer = admission.shadow("production", package)
    assert (answer.decision == "admitted") is (flag is True)


@pytest.mark.parametrize("stage", ["internal", "opt-in-cohort", "canary", "production"])
def test_a_website_observation_cannot_establish_a_missing_api_tag(stage):
    import test_phase12_rollback_decision as d

    data, scope = _pair(stage)
    website, _ = _pair("internal", service=d.WEB)
    data["live"] = website["live"]
    result = _admit(data, scope)
    assert result.decision == "refused" and "recommission" in result.failed_conditions
    assert "refused: live: other_candidate: service_export" in result.problems
    assert "refused: incumbent has no tag" not in result.problems


@pytest.mark.parametrize("stage", ["internal", "opt-in-cohort", "production"])
def test_incumbent_governance_is_an_entry_condition_for_canary_only(stage):
    data, scope = _pair(stage)
    data["incumbent_ready"]["body"]["governance_enforced"] = False
    result = _admit(data, scope)
    assert result.decision == "admitted" and result.causes == ["checks_passed"], result.problems


def test_ungoverned_and_unready_incumbent_reports_both_problems():
    data, scope = _pair()
    data["incumbent_ready"]["body"].update(status="not_ready", governance_enforced=False)
    result = _admit(data, scope)
    assert "refused: incumbent /ready service checks failed" in result.problems
    assert "refused: recommission: missing: incumbent" in result.problems


def test_only_observed_ranking_mode_explains_a_missing_count():
    data, scope = _pair()
    body = data["ready"]["body"]
    body.update(ranking_mode="off", ranking_setting="shadow")
    assert _admit(data, scope).decision == "admitted"
    del body["ranking_mode"]
    body["ranking_setting"] = "off"
    assert "refused: recommission: no_verdict: capped_models" in _admit(data, scope).problems


@pytest.mark.parametrize("side", [NEW, OLD])
def test_a_matching_commit_does_not_excuse_a_foreign_commit_in_the_tail(side):
    import test_phase12_rollback_decision as d

    data, scope = _tail_case()
    for i, commit in enumerate((side[1], "9"*40)):
        data["export"]["lines"].append(d.log(_package(), (side[0], commit),
            d.END+timedelta(seconds=5+i), "startup", governance_enforced=True))
    result = _admit(data, scope)
    assert "refused: revision after --until not established" in result.problems
    assert result.decision == "refused" and result.record is None


def test_a_drill_with_different_table_totals_is_failed_when_honestly_reported():
    from test_restore_drill import RD, _tier_c_report

    report = _tier_c_report()
    source, target = report["source"], report["target"]
    source["counts"]["extra_table"] = 0
    source["tables"] += 1
    assert (source["tables"], target["tables"]) == (4, 3)
    report["compare"] = dict(report="restore-drill-compare", ok=False, problems=RD.compare_counts(source, target),
                             source_tables=4, target_tables=3)
    report["ok"] = False
    assert RD.report_problems(report) == []
    assert _drill(report).problem == "refused: restore_drill: failed: ok"
