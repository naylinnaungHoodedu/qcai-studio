"""PD-252 admission evidence. Only the tests can recognise a synthetic scanner."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from app.services.rollout import results


NOW = datetime(2027, 1, 13, 11, tzinfo=UTC)
SERVICE = "qcai-api"
NEW = ("qcai-api-00110-abc", "1"*40, "sha256:"+"2"*64)
OLD = ("qcai-api-00109-def", "3"*40, "sha256:"+"4"*64)
VERSION = "c1c55f55b10a6963464bd608ef14541f3e8a11e55ef37c00950f85023033252b"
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


def _read(data, **changes):
    arguments = {"now": NOW, "environment": "development", "service": SERVICE}
    if data["report"] == "qcai-image-scan":
        return results.read_image_scan(data, **(arguments | dict(digest=NEW[2], scanners=SCANNERS) | changes))
    if data["report"] == "qcai-recommission":
        return results.read_recommission(data, **(arguments | dict(candidate=NEW+BINDING, incumbent=OLD+BINDING,
                                                                  tutor_mode="off") | changes))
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
        assert _read(data, **{side: tuple(identity)}).state == "failed"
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
