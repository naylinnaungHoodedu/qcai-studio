"""D-66: verify the environment observations and exercise both readers of the public example."""

from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sys

import pytest

from app.services.rollout import admission, decision, results
from scripts import rollout_plan as cli
import test_phase12_admission as gates
import test_phase12_ladder_plan as ladder
import test_phase12_rollback_decision as d
from test_phase12_rollback_freeze import _pin
from test_phase12_rollback_plan import _pipe, _plan_args


ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs/evaluation/phase12/canary_packet_v1.json"
QUEUE, AUDIT = "v3-queue-age", "audit-coverage"
GAP = {"not_measured": "not_established"}
EMPTY = {"queue": {"open": 0, "age_p90_s": None}}
AGE = {"queue": {"open": 2, "age_p90_s": 40}}
HIGH = {"queue": {"open": 1, "age_p90_s": 259201}}
BAD = {"queue": {"open": 1, "age_p90_s": None}}
SCAN = {"drawn_x6": 1, "deliveries": 20}


def _job(event, values, when=d.START):
    return {"event": event, "time": d.utc(when), **values}


def _observations(data, statuses, scans):
    lines = data["export"]["lines"]
    lines[:] = [line for line in lines if line["event"] not in ("v3.status", "v3.scan")]
    for event, readings in (("v3.status", statuses), ("v3.scan", scans)):
        for index, values in enumerate(readings):
            lines.append(_job(event, values, d.START + timedelta(seconds=index)))
    return lines


def _invoke(monkeypatch, capsys, args, data, *, now=d.NOW, index=d.INDEX, scanner=True):
    # Supply only observations outside the packet. Keep the real package, questions and CLI readers.
    with monkeypatch.context() as m:
        m.setattr(cli, "_now", lambda: now)
        m.setattr(cli, "_index", lambda: index)
        m.setattr(cli, "read_migrations", lambda directory: gates._schema()[0])
        m.setattr(cli, "recommission_files", lambda *args: (gates._files(), {}))
        m.setattr(cli, "_rollback_observation", lambda _: ("corpus-" + "e"*16, False))
        m.setattr(cli, "_manifest", lambda _: ("corpus-" + "e"*16, False))
        if scanner:
            m.setattr(cli, "ACCEPTED_SCANNERS", gates.SCANNERS)
        m.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
        code = cli.main(args)
        out, err = capsys.readouterr()
    assert not err and out.count("\n") == 1 and "private-marker" not in out
    result = json.loads(out)
    assert result["promotion_authorized"] is False
    return code, result


def _decide(monkeypatch, capsys, data, scope):
    data["smoke"]["question_set_sha256"] = cli.SMOKE_SHA256
    return _invoke(monkeypatch, capsys, _plan_args(scope, "public-manifest.json"), data, now=scope["now"])


@pytest.mark.parametrize("statuses,scans,age,coverage", [
    pytest.param([AGE, EMPTY, {"queue": {"age_p90_s": 259200}}], [SCAN], "259200/1", "1/20", id="maximum-inclusive"),
    pytest.param([EMPTY, EMPTY], [SCAN], "0/1", "1/20", id="all-empty"),
    pytest.param([HIGH], [SCAN], "259201/1", "1/20", id="shared-queue-miss"),
    pytest.param([HIGH, AGE], [SCAN], "259201/1", "1/20", id="maximum-not-last"),
    pytest.param([], [SCAN], GAP, "1/20", id="status-absent"),
    pytest.param([AGE, BAD], [SCAN], GAP, "1/20", id="status-unreadable"),
    pytest.param([HIGH, BAD], [SCAN], "259201/1", "1/20", id="status-confirmed"),
    pytest.param([dict(AGE, time=d.utc(d.OPENED))], [SCAN], GAP, "1/20", id="before-window"),
    pytest.param([dict(AGE, time=d.utc(d.END))], [SCAN], GAP, "1/20", id="end-exclusive"),
    pytest.param([AGE, dict(HIGH, time="invalid")], [SCAN], GAP, "1/20", id="undated-age"),
    pytest.param([HIGH, dict(AGE, time=None)], [SCAN], "259201/1", "1/20", id="undated-confirmed"),
    pytest.param([AGE], [SCAN, {"drawn_x6": 2, "deliveries": 10}], "40/1", "1/10", id="coverage-report-only"),
    pytest.param([AGE], [], "40/1", GAP, id="scan-absent"),
    pytest.param([AGE], [{"drawn_x6": 0, "deliveries": 0}], "40/1", GAP, id="scan-empty"),
    pytest.param([AGE], [SCAN, {"drawn_x6": 2, "deliveries": 1}], "40/1", GAP, id="scan-unreadable"),
    pytest.param([AGE], [dict(SCAN, drawn_x6=2), dict(SCAN, time=None)], "40/1", GAP, id="undated-scan"),
])
def test_environment_measurements_drive_both_record_sides(monkeypatch, capsys, statuses, scans, age, coverage):
    data, scope = d.full_case(gates.SHIPPED)
    _observations(data, statuses, scans)
    # Include --until in the export, but exclude that instant from the measured window.
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = d.utc(d.NOW)
    code, result = _decide(monkeypatch, capsys, data, scope)
    miss = age == "259201/1"
    gap = GAP in (age, coverage)
    cause = "shared_ot_miss" if miss else "evidence_missing" if gap else "checks_passed"
    assert (code, result["decision"]) == ((1, "hold") if miss or gap else (0, "promote"))
    assert result["causes"] == [cause]
    assert result["breached"] == ({"shared_ot_miss": [QUEUE]} if miss else {})
    assert result["record"]["outcome"] == ("held" if miss or gap else "passed")
    for metric, value in ((QUEUE, age), (AUDIT, coverage)):
        assert result["record"]["slis"][metric] == {"candidate": value, "incumbent": value}


@pytest.mark.parametrize("job", [False, True])
def test_serving_events_never_supply_environment_values(monkeypatch, capsys, job):
    data, scope = d.full_case(gates.SHIPPED)
    lines = _observations(data, [AGE] if job else [], [SCAN] if job else [])
    for side in d.sides():
        lines.extend([d.log(gates.SHIPPED, side, d.START, "v3.status", **HIGH),
                      d.log(gates.SHIPPED, side, d.START, "v3.scan", **dict(SCAN, drawn_x6=0))])
    undated = d.log(gates.SHIPPED, d.sides()[1], d.START, "v3.status", **HIGH)
    del undated["time"]
    lines.append(undated)
    code, answer = _decide(monkeypatch, capsys, data, scope)
    assert (code, answer["cause"]) == ((0, "checks_passed") if job else (1, "evidence_missing"))
    assert not answer["breached"]
    for key, value in ((QUEUE, "40/1"), (AUDIT, "1/20")):
        assert answer["record"]["slis"][key] == dict.fromkeys(("candidate", "incumbent"), value if job else GAP)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("fault", ["absent", "wrong-commit"])
def test_confirmed_queue_miss_remains_shared_without_a_bound_side(monkeypatch, capsys, side, fault):
    data, scope = d.full_case(gates.SHIPPED)
    lines = _observations(data, [HIGH], [SCAN])
    for line in list(lines):
        if line.get("versions", {}).get("cloud_run_revision") == d.sides()[side][0] and line["event"] != "startup":
            if fault == "absent":
                lines.remove(line)
            else:
                line["versions"]["commit"] = "9"*40
    code, answer = _decide(monkeypatch, capsys, data, scope)
    assert (code, answer["decision"]) == (1, "hold")
    assert answer["causes"] == ["shared_ot_miss", "evidence_missing"]
    assert answer["breached"] == {"shared_ot_miss": [QUEUE]}
    assert answer["record"]["slis"][QUEUE] == dict.fromkeys(("candidate", "incumbent"), "259201/1")


def test_unusable_export_identity_still_invalidates_the_export(monkeypatch, capsys):
    data, scope = d.full_case(gates.SHIPPED)
    lines = _observations(data, [AGE], [SCAN])
    lines.append({"insertId": "synthetic", "logName": "status", "event": "v3.status", **HIGH})
    code, answer = _decide(monkeypatch, capsys, data, scope)
    assert code == 1 and "refused: export: inconsistent observations" in answer["problems"]
    assert "shared_ot_miss" not in answer["causes"]


@pytest.mark.parametrize("event,values,problem", [
    ("v3.status", AGE, None), ("v3.status", EMPTY, None), ("v3.scan", SCAN, None),
    ("v3.scan", {"drawn_x6": 0, "deliveries": 0}, None),
    ("v3.status", HIGH, "refused: shared_ot_miss"),
    ("v3.status", BAD, "refused: unreadable native measurements after --until"),
    ("v3.scan", {}, "refused: unreadable native measurements after --until"),
    ("v3.scan_finished", {}, "refused: revision after --until not established"),
    (None, AGE, "refused: revision after --until not established"),
    (["v3.status"], AGE, "refused: revision after --until not established"),
    ("http.request", {"status": 200}, "refused: revision after --until not established"),
])
def test_only_readable_job_observations_are_allowed_in_the_tail(event, values, problem):
    data, scope = gates._tail_case()
    data["export"]["lines"].append(_job(event, values, d.END))
    result = gates._admit(data, scope)
    assert result.decision == ("refused" if problem else "admitted")
    if problem:
        assert problem in result.problems and result.record is None
    else:
        assert not result.problems and result.record["answer_requests"] == 200


def test_tail_does_not_use_a_serving_revision_as_a_queue_measurement():
    data, scope = gates._tail_case()
    data["export"]["lines"].extend([_job("v3.status", AGE, d.END),
                                    d.log(gates.SHIPPED, d.sides()[0], d.END, "v3.status", **HIGH)])
    assert gates._admit(data, scope).decision == "admitted"


@pytest.mark.parametrize("damage", ["absent", "duplicate", "too-large", "combined", "zero", "boolean"])
def test_untrustworthy_job_row_cannot_supply_a_miss_or_hide_a_rollback(damage):
    import test_phase12_canary_metrics as m

    report = m._complete_fixture(gates.SHIPPED)
    job = next(row for row in report["revisions"] if row["revision"] == "unknown")
    job["slis"][QUEUE].update(value="259201/1", meets=False, counts={"status_lines": 1})
    if damage == "absent":
        report["revisions"].remove(job)
    elif damage == "duplicate":
        report["revisions"].append(deepcopy(job))
    else:
        job["lines"] = {"too-large": report["window"]["lines"] + 1, "combined": report["window"]["lines"],
                        "zero": 0, "boolean": True}[damage]
    for miss in (False, True):
        if miss:
            m._row(report, "canary", "citation-resolution").update(meets=False, value="0/1", counts={"misses": 1})
        checked = m._assess(gates.SHIPPED, report)
        assert checked["decision"] == ("rollback" if miss else "hold")
        assert checked["rollback_slis"] == (["citation-resolution"] if miss else [])
        assert not checked["shared_ot_misses"]
        for side in ("canary", "incumbent"):
            assert set(checked["not_reported"][side]) == {QUEUE, AUDIT}


@pytest.mark.parametrize("undated", [False, True])
def test_metrics_and_window_read_the_job_but_only_the_export_can_detect_missing_time(monkeypatch, capsys, undated):
    import test_phase12_canary_cusum as c
    from test_slo_report import _line

    package = gates.SHIPPED
    chart, lines = c._evidence(package, [])
    for side in (c.CANDIDATE, c.INCUMBENT):
        lines.append(_line(*side[:2], 12, event="v3.status", **HIGH))
    lines += [_job("v3.status", AGE, c.START), _job("v3.scan", SCAN, c.START)]
    if undated:
        lines.append({"event": "v3.status", **HIGH})
    report = c.SR.report(lines, package, since=c.START, until=c.END,
                         canary=c.CANDIDATE[0], incumbent=c.INCUMBENT[0])
    packet = {"log_window": {"since": c.START.isoformat(), "until": c.END.isoformat()},
              "lines": lines, "canary_chart": chart}
    metrics = c._cli(report, monkeypatch, capsys, "--check-metrics")
    window = c._cli(packet, monkeypatch, capsys, "--check-canary-window")
    for result, value in ((metrics, "40/1"), (window["metrics"], None if undated else "40/1")):
        assert result["measurements"][QUEUE] == dict.fromkeys(("canary", "incumbent"), value)
        assert result["measurements"][AUDIT] == dict.fromkeys(("canary", "incumbent"), "1/20")
        assert QUEUE not in result["rollback_slis"] + result["shared_ot_misses"]


PROBLEMS = {
    "interval": "refused: canary window: traffic_intervals leave a gap or do not match --since and --until",
    "split": "refused: canary window: traffic_intervals do not show 10/90 on both releases",
    "count": "refused: canary window: candidate requests cannot be counted",
    "volume": "refused: canary window: minimum candidate requests not reached",
    "time": "refused: canary window: minimum time not reached",
}


@pytest.mark.parametrize("service", [d.API, d.WEB])
@pytest.mark.parametrize("fault,expected", [
    ("gap", ["interval"]), ("overlap", ["interval"]), ("short-end", ["interval"]),
    ("both-invalid", ["split"]),
    ("wrong-share", ["split"]), ("count", ["count"]), ("unknown-with-gap", ["interval"]),
    ("low", ["volume"]), ("short", ["time"]), ("low-short", ["volume", "time"]),
])
def test_refusal_names_the_failed_part_without_echoing_evidence(service, fault, expected):
    import test_phase12_website_canary as web

    package = gates.SHIPPED
    total = 199 if "low" in fault else 200
    end = d.END - timedelta(seconds=int(fault in ("short", "low-short")))
    if service == d.API:
        data, scope = d.full_case(package, total=total)
        d.age_window(data, scope, end)
        if fault in ("count", "unknown-with-gap"):
            data["export"]["lines"][1]["route"] = None
    else:
        data, scope = web.web_case(package, web.traffic(total, end=end), until=end)
        if fault in ("count", "unknown-with-gap"):
            data["request_counts"] = d.MISSING
    intervals = data["traffic_intervals"]
    if fault in ("gap", "both-invalid", "unknown-with-gap"):
        intervals[0]["since"] = "private-marker"
    if fault == "short-end":
        intervals[0]["until"] = d.utc(end - timedelta(hours=1))
    if fault == "overlap":
        intervals.append(deepcopy(intervals[0]))
    if fault in ("both-invalid", "wrong-share"):
        intervals[0]["traffic"][0]["percent"] = 11
    answer = d.assess(data, scope, package)
    assert answer.decision == "hold"
    assert [p for p in answer.problems if p.startswith("refused: canary window:")] == [PROBLEMS[k] for k in expected]
    assert all("private-marker" not in p for p in answer.problems)


def test_soak_failed_parts_distinguish_unknown_from_insufficient_and_keep_deadline():
    import test_phase12_canary_soak as s

    requests = [s._request(i) for i in range(200)]
    assert s._assess(requests)["failed"] == []
    assert s._assess(requests, now=s.START)["failed"] == []
    assert s._assess([s._request(0, side=s.PREVIOUS)])["failed"] == ["count"]
    assert s._assess(requests, intervals=[])["failed"] == ["interval"]
    assert s._assess(requests[:1], end=s.START + timedelta(hours=1))["failed"] == ["volume", "time"]
    deadline = s.START + timedelta(days=7)
    late = s._assess(requests[:199] + [s._request(199, at=deadline)], end=deadline + timedelta(days=1))
    assert (late["answer_requests"], late["timely_answer_requests"], late["failed"]) == (200, 199, ["volume"])
    expired = s._assess(requests[:1], end=deadline)
    assert expired["decision"] == "rollback" and expired["failed"] == ["volume"]
    data, scope = d.full_case(gates.SHIPPED, total=199)
    d.age_window(data, scope, d.START + timedelta(days=7))
    answer = d.assess(data, scope, gates.SHIPPED)
    assert "sample_deadline" in answer.causes and not set(answer.problems).intersection(PROBLEMS.values())


@pytest.mark.parametrize("tool,modes", [
    ("rollout_plan.py", ("--decide canary", "--admit canary")),
    ("recommission_check.py", ("--plan", "--report")),
])
def test_either_mode_explains_how_to_find_the_other_help(tmp_path, tool, modes):
    expected = f"This help lists the options of one mode. For the other run {modes[0]} --help or {modes[1]} --help."
    for mode in modes:
        result = _pipe(tmp_path, tool, [*mode.split(), "--help"], b"")
        assert result.returncode == 0 and expected in " ".join(result.stdout.decode().split())


REMOVED = ("provenance", "record_kind", "image_scan", "recommission", "restore_drill",
           "mixed_ledger", "tutor_policy", "incumbent_ready")
PASS_FILE = "2027-01-13T103001Z.json"


def _write(path):
    """Create one example. The checked-in version keeps its own package binding across upgrades."""
    data, scope = gates._pair("production")
    _observations(data, [EMPTY, AGE], [SCAN])
    data["smoke"]["question_set_sha256"] = cli.SMOKE_SHA256
    data["tutor_policy"] = d.MISSING
    prior = {k: v for k, v in data["record_files"].items() if k != PASS_FILE}
    args = _plan_args(scope | {"stage": "canary", "records_tree": _pin(prior)}, "public-manifest.json")
    example = {
        "report": "qcai-canary-packet-example", "format_version": 1, "synthetic": True,
        "about": ("Synthetic development example with a fixed clock. It is not evidence. "
                  "Never copy these values into a release. Green development CI permits the restore_drill gap. "
                  "The tutor is off, so tutor_policy is not supplied. Production admission does not check "
                  "mixed_ledger. Its independent reader is exercised separately. The scanner is a test fixture."),
        "clock": d.utc(d.NOW), "incident_index": d.INDEX,
        "admit": {"arguments": ladder._args(scope, "production")},
        "decide": {"arguments": args, "without": list(REMOVED), "without_records": [PASS_FILE]},
        "packet": data,
    }
    with path.open("xb") as handle:
        handle.write((json.dumps(example, indent=1, ensure_ascii=False, allow_nan=False) + "\n").encode())


def _read(path=EXAMPLE):
    return results.decode_packet(path.read_bytes())


def _play(example, monkeypatch, capsys, mode="admit", *, scanner=True):
    action = example[mode]
    data = deepcopy(example["packet"])
    if mode == "decide":
        assert action["without"] == list(REMOVED) and action["without_records"] == [PASS_FILE]
        for field in action["without"]:
            del data[field]
        for name in action["without_records"]:
            del data["record_files"][name]
    return _invoke(monkeypatch, capsys, action["arguments"], data, now=decision.instant(example["clock"]),
                   index=example["incident_index"], scanner=scanner)


def _check_packet(example, monkeypatch, capsys):
    assert example["report"] == "qcai-canary-packet-example" and example["format_version"] == 1
    assert example["synthetic"] is True and example["clock"] == "2027-01-13T11:00:00Z"
    assert all(word in example["about"] for word in ("not evidence", "restore_drill", "tutor_policy", "mixed_ledger"))
    data = example["packet"]
    assert set(data) == set(decision.packet_keys(d.API)) | set(admission.REPORTS) | {"incumbent_ready"}
    assert data["restore_drill"] == data["tutor_policy"] == d.MISSING
    assert data["smoke"]["question_set_sha256"] == cli.SMOKE_SHA256
    assert data["smoke"]["environment"] == "development"
    assert results.read_mixed_ledger(data["mixed_ledger"], now=decision.instant(example["clock"]), **{
        name: (data["recommission"][name]["commit"], data["recommission"][name]["config_package_sha256"])
        for name in ("candidate", "incumbent")
    }).state == "passed"
    for mode, expected in (("admit", "admitted"), ("decide", "promote")):
        code, answer = _play(example, monkeypatch, capsys, mode)
        assert (code, answer["decision"], answer["problems"]) == (0, expected, [])
        assert answer["record"]["answer_requests"] == 200
        assert answer["record"]["slis"][QUEUE] == {"candidate": "40/1", "incumbent": "40/1"}
        assert answer["record"]["slis"][AUDIT] == {"candidate": "1/20", "incumbent": "1/20"}
    code, answer = _play(example, monkeypatch, capsys, scanner=False)
    assert code == 1 and answer["decision"] == "refused"
    assert answer["problems"] == ["refused: OD-3", "refused: image_scan: no_verdict: vulnerabilities.scanner"]


def test_canary_packet_is_read_by_both_modes_and_cannot_supply_a_scanner(monkeypatch, capsys):
    example = _read()
    assert example["packet"]["ready"]["body"]["config_package_version"] == "12.0.0"
    _check_packet(example, monkeypatch, capsys)


def test_the_example_writer_is_exclusive_and_its_output_replays(tmp_path, monkeypatch, capsys):
    path = tmp_path / "example.json"
    _write(path)
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        _write(path)
    assert path.read_bytes() == original and b"\r" not in original
    _check_packet(_read(path), monkeypatch, capsys)


@pytest.mark.parametrize("part", (*decision.packet_keys(d.API), *REMOVED))
def test_every_packet_part_is_required_even_if_it_can_contain_a_gap(monkeypatch, capsys, part):
    example = _read()
    del example["packet"][part]
    code, answer = _play(example, monkeypatch, capsys)
    assert code == 1 and f"refused: packet: missing {part}" in answer["problems"]


@pytest.mark.parametrize("minutes,problem", [
    (30, "refused: main_ci: stale: observed_utc"), (30, "refused: export: stale"),
    (60, "refused: live: stale: observed_utc"), (60, "refused: operator_statement: stale: stated_utc"),
])
def test_freshness_expires_by_part_at_the_example_clock(monkeypatch, capsys, minutes, problem):
    for extra in (0, 1):
        example = _read()
        example["clock"] = d.utc(d.NOW + timedelta(minutes=minutes + extra))
        code, answer = _play(example, monkeypatch, capsys)
        assert (problem in answer["problems"]) is bool(extra)
        if extra:
            assert code == 1


@pytest.mark.parametrize("part,half,days", [
    ("recommission", None, 1), ("image_scan", "vulnerabilities", 7), ("image_scan", "licensed_text", 7),
])
def test_example_report_age_boundary_to_the_second(monkeypatch, capsys, part, half, days):
    key = "scanned_utc" if half else "checked_utc"
    field = half + "." + key if half else key
    for extra in (0, 1):
        example = _read()
        report = example["packet"][part]
        obj = report[half] if half else report
        obj[key] = d.utc(d.NOW - timedelta(days=days, seconds=extra))
        if half == "vulnerabilities":
            obj["database_utc"] = obj[key]
        code, answer = _play(example, monkeypatch, capsys)
        assert code == extra and (f"refused: {part}: stale: {field}" in answer["problems"]) is bool(extra)


def test_example_smoke_requires_a_full_minute_before_the_window(monkeypatch, capsys):
    example = _read()
    example["packet"]["smoke"]["finished_utc"] = d.utc(d.START - timedelta(seconds=59))
    code, answer = _play(example, monkeypatch, capsys)
    assert code == 1 and "refused: smoke: stale: finished_utc" in answer["problems"]


def test_example_has_only_public_bindings_and_synthetic_identifiers():
    from scripts.scan_boundary import content_findings
    from app.services.rollout.stages import IMAGE_REGISTRY
    from scripts.deployment_record import STAGE_HOSTS

    raw = EXAMPLE.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    assert not content_findings(EXAMPLE.relative_to(ROOT).as_posix(), raw)
    example = _read()
    text = raw.decode().replace('\\"', '"')
    allowed = {d.REPO, d.REPO + ".git", "https://cloudbuild.googleapis.com/GoogleHostedWorker", STAGE_HOSTS[d.API]}
    assert d.REPO == "https://github.com/example/qcai-studio"
    for url in re.findall(r'https?://[^\s"\\]+', text):
        assert url in allowed or re.fullmatch(r"https://(?:c-(?:1{12}|3{12})---)?qcai-api-(?:abc|abcdef)-uc\.a\.run\.app(?:/health|/ready)?", url)
    assert all(path.startswith(IMAGE_REGISTRY + "/qcai-api@") for path in re.findall(r'[^"\s]+@sha256:', text))
    assert not re.search(r"[\w.+-]+@(?!sha256:)[\w.-]+\.\w+", text)
    expected = {cli._package(12).sha256, cli.SMOKE_SHA256, sha256(example["incident_index"].encode()).hexdigest()}
    for mode in ("admit", "decide"):
        args = example[mode]["arguments"]
        records = dict(example["packet"]["record_files"])
        if mode == "decide":
            del records[PASS_FILE]
        pin = _pin(records)
        assert args[args.index("--records-tree") + 1] == pin
        expected.add(pin)
    expected.add(gates._schema()[1]["candidate_fingerprint"])
    for digest in re.findall(r"(?<![a-f0-9])(?:[a-f0-9]{64}|[a-f0-9]{40})(?![a-f0-9])", text):
        assert digest in expected or len(set(digest)) == 1


def test_runbook_inventory_matches_the_real_readers_and_both_example_links():
    text = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    for heading in ("Collect the packet", "Prepare the additional reports"):
        block = text.split("#### " + heading + "\n", 1)[1].split("\n#### ", 1)[0]
        assert "../../docs/evaluation/phase12/canary_packet_v1.json" in block
    table = text.split("| Part | Report and format_version | Fields | Source | Maximum age | Permitted gap |\n", 1)[1]
    rows = [line[1:-1].strip().split(" | ") for line in table.split("\n\n", 1)[0].splitlines()[1:]]
    packet = _read()["packet"]
    assert len(rows) == len(packet) == 20
    assert {row[0].strip(chr(96)) for row in rows} == set(packet)
    for part, envelope, fields, source, age, gap in rows:
        name = part.strip(chr(96))
        value = packet[name]
        assert source and age and gap
        if name == "record_kind":
            assert fields == "text"
        elif name == "record_files":
            assert fields == "file name to text"
        elif name == "restore_drill":
            assert set(fields.split(", ")) == set(results._DRILL_FIELDS.split())
        elif name == "tutor_policy":
            assert set(fields.split(", ")) == {"owner_decision", "limits", "budget_day", "scope"}
        elif isinstance(value, list):
            assert fields.startswith("list")
            if value:
                assert set(fields.removeprefix("list: ").split(", ")) == set(value[0])
        else:
            assert set(fields.split(", ")) == set(value)
            expected = f"{value['report']} / {value['format_version']}" if "report" in value else "none"
            assert envelope == expected


def test_unnamed_soak_failure_still_holds_with_count_problem(monkeypatch):
    data, scope = d.full_case(gates.SHIPPED)
    assess = decision.assess_soak

    def unnamed_failure(*args, **kwargs):
        return assess(*args, **kwargs) | {"decision": "hold", "failed": []}

    monkeypatch.setattr(decision, "assess_soak", unnamed_failure)
    answer = d.assess(data, scope, gates.SHIPPED)
    assert answer.decision == "hold" and answer.problems == [PROBLEMS["count"]]


def _short_sample_at_split_deadline(service):
    import test_phase12_website_canary as web

    end = d.OPENED + timedelta(days=7)
    if service == d.WEB:
        data, scope = web.web_case(gates.SHIPPED, web.traffic(199, end=end), until=end)
    else:
        data, scope = d.full_case(gates.SHIPPED, total=199)
        d.age_window(data, scope, end)
    return data, scope


@pytest.mark.parametrize("service", [d.API, d.WEB])
def test_split_deadline_precedes_window_deadline_without_a_wait_instruction(service):
    data, scope = _short_sample_at_split_deadline(service)
    answer = d.assess(data, scope, gates.SHIPPED)
    assert answer.decision == "rollback" and answer.causes == ["sample_deadline"]
    assert not set(answer.problems).intersection(PROBLEMS.values())
    assert answer.record["answer_requests"] == 199


@pytest.mark.parametrize("service", [d.API, d.WEB])
@pytest.mark.parametrize("fault", ["interval", "split"])
def test_split_deadline_retains_the_traffic_fault(service, fault):
    data, scope = _short_sample_at_split_deadline(service)
    interval = data["traffic_intervals"][0]
    if fault == "interval":
        interval["until"] = d.utc(d.OPENED + timedelta(days=7) - timedelta(hours=1))
    else:
        interval["traffic"][0]["percent"] = 11
    answer = d.assess(data, scope, gates.SHIPPED)
    assert answer.decision == "rollback"
    assert answer.causes == ["sample_deadline", "evidence_missing"]
    assert [p for p in answer.problems if p.startswith("refused: canary window:")] == [PROBLEMS[fault]]
