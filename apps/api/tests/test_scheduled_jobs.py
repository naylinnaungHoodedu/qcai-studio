"""Synthetic Cloud Run job evidence. No CLI is executed against the cloud."""

from copy import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
import json
import logging
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.structured_logging import FIELDS, JsonLineFormatter
from app.db_models import V3Scan
from app.services import v3
from app.services.v3 import metrics, package_check, scan
from app.workers import v3_queue as worker
from scripts import slo_report
import test_phase12_evidence_packet as window
from test_response_ledger_provenance import isolated  # noqa: F401
from v3_fakes import append_all, dev_settings, seed_items, synthetic_deliveries


ROOT = Path(__file__).resolve().parents[3]
PACKAGE = window.gates.SHIPPED
WHEN = window.d.START + timedelta(minutes=1)
MARKER = "synthetic-private-detail"
QUEUE, AUDIT = window.QUEUE, window.AUDIT


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return WHEN


@pytest.fixture
def job(isolated, monkeypatch):
    _, factory = isolated
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(worker, "get_settings", lambda: dev_settings(v3_queue="shadow"))
    monkeypatch.setattr(worker, "get_config_package", lambda settings: PACKAGE)
    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(v3, "V3_UNAVAILABLE_REASON", None)
    return factory


def _run(caplog, *args):
    caplog.clear()
    with caplog.at_level(logging.INFO):
        code = worker.main(list(args or ("cycle",)))
    lines = []
    for record in caplog.records:
        fields = getattr(record, FIELDS, {}) or {}
        if fields.get("event") not in {"v3.scan", "v3.status", "v3.scan_refused", "v3.scan_finished"}:
            continue
        # Bind real formatted lines to a fixed test window. Jobs have no serving revision.
        row = copy(record)
        row.created = WHEN.timestamp()
        text = JsonLineFormatter().format(row)
        assert MARKER not in text and not row.exc_info
        line = json.loads(text)
        assert slo_report.normalise(line)["revision"] == "unknown"
        lines.append(line)
    assert MARKER not in caplog.text
    return code, lines


def _read(lines, monkeypatch, capsys, *, age, coverage, decision):
    """Send the worker events through both real consumers, with other release inputs held constant."""
    d = window.d
    result = slo_report.report(lines, PACKAGE, since=d.START, until=d.END)
    job_row, = result["revisions"]
    assert job_row["revision"] == "unknown"
    data, scope = d.full_case(PACKAGE)
    window._observations(data, [], []).extend(lines)
    code, answer = window._decide(monkeypatch, capsys, data, scope)
    assert (code, answer["decision"]) == (int(decision != "promote"), decision)
    assert answer["promotion_authorized"] is False
    for name, expected in ((QUEUE, age), (AUDIT, coverage)):
        assert job_row["slis"][name]["value"] == expected
        recorded = expected if expected is not None else window.GAP
        assert answer["record"]["slis"][name] == {"candidate": recorded, "incumbent": recorded}
    return answer


def _rows(factory):
    with factory() as db:
        return db.execute(select(V3Scan.records, V3Scan.deliveries, V3Scan.drawn_x6, V3Scan.drawn_x5,
                                 V3Scan.to_seq).order_by(V3Scan.seq)).all()


def _fail(*args, **kwargs):
    raise RuntimeError(MARKER)


@pytest.mark.parametrize("n", [0, 1, 499, 500, 501, 1000])
def test_complete_cycle_counts_each_page_once_in_both_readers(job, n, caplog, monkeypatch, capsys):
    append_all(job, synthetic_deliveries(n), now=WHEN)
    code, lines = _run(caplog)
    assert code == 0 and [line["event"] for line in lines] == ["v3.scan", "v3.status"]
    observation, status = lines
    rows = _rows(job)
    assert [row.records for row in rows] == [500] * (n // 500) + [n % 500]
    assert observation["done"] is True and observation["from_seq"] == 0 and observation["to_seq"] == n
    assert observation["records"] == observation["deliveries"] == sum(r.deliveries for r in rows) == n
    assert observation["drawn_x6"] == sum(r.drawn_x6 for r in rows)
    assert observation["drawn_x5"] == sum(r.drawn_x5 for r in rows)
    assert status["mode"] == "shadow" and status["queue"]["age_p90_s"] in (None, 0)
    if n <= 1:
        assert status["queue"]["open"] == 0 and status["queue"]["age_p90_s"] is None
    share = Fraction(observation["drawn_x6"], n) if n else None
    value = None if share is None else f"{share.numerator}/{share.denominator}"
    _read(lines, monkeypatch, capsys, age="0/1", coverage=value, decision="promote" if n else "hold")


def test_the_scheduled_command_has_fixed_limits_and_no_switch_to_enable_the_queue(caplog):
    assert (worker.CYCLE_PAGE_SIZE, worker.CYCLE_MAX_PAGES) == (500, 20)
    assert (worker.CYCLE_TIMEOUT_SECONDS, worker.STATUS_RESERVE_SECONDS) == (600, 60)
    for bad in ("--until-done", "--shadow", "--clear-stop", "--limit=100000"):
        assert _run(caplog, "cycle", bad) == (2, [])


def test_existing_status_and_scan_are_still_separate(job, caplog, monkeypatch, capsys):
    append_all(job, synthetic_deliveries(1), now=WHEN)
    code, status = _run(caplog, "status")
    assert code == 0 and [line["event"] for line in status] == ["v3.status"]
    assert _rows(job) == []
    _read(status, monkeypatch, capsys, age="0/1", coverage=None, decision="hold")
    original = scan.run_scan
    monkeypatch.setattr(scan, "run_scan", lambda **kwargs: original(session_factory=job, **kwargs))
    code, batch = _run(caplog, "scan", "--limit", "1")
    assert code == 0 and [line["event"] for line in batch] == ["v3.scan", "v3.scan_finished"]
    assert batch[0]["done"] is False and batch[0]["deliveries"] == 1
    _read(batch[:1], monkeypatch, capsys, age=None, coverage="0/1", decision="hold")


def test_over_age_is_a_shared_miss_and_the_worker_cannot_clear_the_stop(job, caplog, monkeypatch, capsys):
    age = PACKAGE.v3.queue_age_slo_s + PACKAGE.v3.stop_window_s + 1
    seed_items(job, synthetic_deliveries(1), package=PACKAGE, now=WHEN - timedelta(seconds=age))
    code, lines = _run(caplog)
    assert code == 0 and lines[-1]["stop"]["active"] is True
    outcome = _read(lines, monkeypatch, capsys, age=f"{age}/1", coverage="0/1", decision="hold")
    assert outcome["breached"] == {"shared_ot_miss": [QUEUE]}
    monkeypatch.setattr(worker, "get_settings", lambda: dev_settings(v3_queue="off"))
    code, again = _run(caplog)
    assert code == 2 and again[-1]["stop"]["active"] is True


def test_off_refuses_but_still_reads_current_status_and_never_calls_scan(job, monkeypatch, caplog, capsys):
    monkeypatch.setattr(worker, "get_settings", lambda: dev_settings(v3_queue="off"))
    monkeypatch.setattr(scan, "run_scan", lambda **kw: pytest.fail("scan attempted while off"))
    code, lines = _run(caplog)
    assert code == 2 and [row["event"] for row in lines] == ["v3.scan_refused", "v3.status"]
    assert lines[0]["reason"] == "v3_off" and lines[-1]["mode"] == "off"
    assert _rows(job) == []
    _read(lines, monkeypatch, capsys, age="0/1", coverage=None, decision="hold")


@pytest.mark.parametrize("fault", ["mismatch", "missing", "check_error", "load_error"])
def test_no_scan_or_invented_status_without_the_startup_check(job, monkeypatch, caplog, capsys, fault):
    checked = []

    def check(package, *, structural):
        checked.append((package is PACKAGE, structural))
        return _fail() if fault == "check_error" else [MARKER]

    monkeypatch.setattr(package_check, "check_v3_package", check)
    if fault == "missing":
        monkeypatch.setattr(worker, "get_config_package", lambda _: replace(PACKAGE, v3=None))
    if fault == "load_error":
        monkeypatch.setattr(worker, "get_config_package", _fail)
    monkeypatch.setattr(scan, "run_scan", lambda **kw: pytest.fail("unchecked scan"))
    monkeypatch.setattr(metrics, "slis", lambda *a, **kw: pytest.fail("unchecked status"))
    code, lines = _run(caplog)
    assert code == 2 and len(lines) == 1 and lines[0]["event"] == "v3.status"
    assert lines[0]["queue"] is None and lines[0]["message"] == "v3_cycle_package_unavailable"
    if fault in ("check_error", "mismatch"):
        assert checked == [(True, False)]
    assert not _rows(job)
    _read(lines, monkeypatch, capsys, age=None, coverage=None, decision="hold")


@pytest.mark.parametrize("fault", ["scan", "status", "both"])
def test_job_failures_are_bounded_and_a_later_status_is_always_attempted(job, monkeypatch, caplog, capsys, fault):
    append_all(job, synthetic_deliveries(1), now=WHEN)
    calls = []
    original_scan, original_status = scan.run_scan, metrics.slis

    def scan_step(**kwargs):
        calls.append("scan")
        return _fail() if fault in ("scan", "both") else original_scan(**kwargs)

    def read_status(*args, **kwargs):
        calls.append("status")
        return _fail() if fault in ("status", "both") else original_status(*args, **kwargs)

    monkeypatch.setattr(scan, "run_scan", scan_step)
    monkeypatch.setattr(metrics, "slis", read_status)
    code, lines = _run(caplog)
    assert code == 1 and calls == ["scan", "status"]
    assert [line["event"] for line in lines] == ["v3.scan", "v3.status"]
    if fault != "status":
        assert lines[0]["message"] == "v3_cycle_scan_failed"
        assert lines[0]["done"] is False and "deliveries" not in lines[0] and "drawn_x6" not in lines[0]
    if fault != "scan":
        assert lines[1]["message"] == "v3_cycle_status_unavailable" and lines[1]["queue"] is None
    _read(lines, monkeypatch, capsys, age="0/1" if fault == "scan" else None,
          coverage="0/1" if fault == "status" else None, decision="hold")


@pytest.mark.parametrize("bound", ["page_limit", "time_limit"])
def test_partial_cycle_is_a_gap_even_beside_a_good_scan_and_continues_from_the_cursor(
    job, monkeypatch, caplog, capsys, bound,
):
    append_all(job, synthetic_deliveries(3), now=WHEN)
    monkeypatch.setattr(worker, "CYCLE_PAGE_SIZE", 2)
    clock = [0.0]
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    original = scan.run_scan

    def step(**kwargs):
        page = original(**kwargs)
        clock[0] = 600.0 - 60.0
        return page

    with monkeypatch.context() as patch:
        if bound == "page_limit":
            patch.setattr(worker, "CYCLE_MAX_PAGES", 1)
        else:
            patch.setattr(scan, "run_scan", step)
        code, partial = _run(caplog)
    assert code == 1 and [x["event"] for x in partial] == ["v3.scan", "v3.status"]
    assert partial[0]["done"] is False and partial[0]["message"] == "v3_cycle_" + bound
    assert not ({"drawn_x6", "drawn_x5", "deliveries"} & partial[0].keys())
    assert partial[-1]["queue"]["open"] == 0
    assert [row.to_seq for row in _rows(job)] == [2]
    code, good = _run(caplog)
    assert code == 0 and (good[0]["from_seq"], good[0]["to_seq"], good[0]["deliveries"]) == (2, 3, 1)
    assert [row.to_seq for row in _rows(job)] == [2, 3]
    for lines in (partial, partial + good):
        _read(lines, monkeypatch, capsys, age="0/1", coverage=None, decision="hold")


def _parse_worker(monkeypatch, argv):
    """Use the live parser but stop before any settings, database or queue work."""
    import argparse

    from app.workers import response_ledger

    parser = argparse.ArgumentParser.parse_args
    parsed = []

    class Parsed(BaseException):
        pass

    def observe(self, *args, **kwargs):
        result = parser(self, *args, **kwargs)
        parsed.append(vars(result))
        raise Parsed

    assert argv[:2] == ["python", "-m"]
    module = {"app.workers.response_ledger": response_ledger, "app.workers.v3_queue": worker}[argv[2]]
    with monkeypatch.context() as patch:
        patch.setattr(argparse.ArgumentParser, "parse_args", observe)
        with pytest.raises(Parsed):
            module.main(argv[3:])
    result, = parsed
    return result


def test_runbook_pins_both_worker_parsers_and_the_job_and_trigger_lifecycle(monkeypatch):
    import shlex

    from app.core.config import Settings

    book = (ROOT / "infra/cloudrun/scheduled-jobs.md").read_text(encoding="utf-8")
    commands = [shlex.split(line) for line in book.splitlines() if line.startswith(("python ", "gcloud "))]
    ledger = ["python", "-m", "app.workers.response_ledger", "--check-provenance"]
    status = ["python", "-m", "app.workers.v3_queue", "status"]
    cycle = ["python", "-m", "app.workers.v3_queue", "cycle"]
    assert [row for row in commands if row[0] == "python"] == [ledger, status, cycle]
    assert "D-05" in book.split("```bash")[0] and "reviewer pool" in book.split("```bash")[0]
    invocations = []
    for row in commands:
        if row[0] == "python":
            invocations.append(row)
        elif row[:4] == ["gcloud", "run", "jobs", "create"]:
            jobs_arg, = [value for value in row if value.startswith("--args=")]
            assert row[row.index("--command") + 1] == "python"
            invocations.append(["python", *jobs_arg.removeprefix("--args=").split(",")])
    assert len(invocations) == 5
    for args in invocations:
        options = _parse_worker(monkeypatch, args)
        if args == ledger:
            assert options["check_provenance"] and not options["restore"] and not options["export"]
        else:
            assert args in (cycle, status) and options == {"command": args[-1]}

    def flags(args):
        result = {}
        tokens = iter(args)
        for arg in tokens:
            key, separator, value = arg.partition("=")
            assert key.startswith("--") and key not in result
            if key == "--wait":
                assert not separator
                result[key] = None
            else:
                if not separator:
                    value = next(tokens, None)
                assert value and not value.startswith("--"), key
                result[key] = value
        return result

    cloud = [row for row in commands if row[0] == "gcloud"]
    actions = []
    for name, suffix, schedule, timeout, expected, prefix in (
        ("qcai-ledger-digest", "daily", "5 2 * * *", "900s", ledger, "LEDGER"),
        ("qcai-v3-cycle", "hourly", "42 0-22 * * *", "720s", cycle, "V3"),
    ):
        trigger = f"{name}-{suffix}"
        run = {"--project": "$PROJECT", "--region": "us-central1"}
        location = {"--project": "$PROJECT", "--location": "us-central1"}
        settings = "ENVIRONMENT=production,CLOUD_SQL_CONNECTION_NAME=$SQL_INSTANCE"
        if expected == cycle:
            settings += ",V3_QUEUE=$APPROVED_V3_QUEUE"
        for setting in settings.split(",") + ["DATABASE_URL"]:
            assert setting.split("=")[0].lower() in Settings.model_fields
        for group, verb, target, extra in (
            ("run", "create", name, {"--command": "python", "--args": ",".join(expected[1:]),
                                     "--image": f"${prefix}_IMAGE", "--tasks": "1", "--parallelism": "1",
                                     "--set-env-vars": settings, "--set-secrets": f"DATABASE_URL=${prefix}_DB_REF",
                                     "--service-account": f"${prefix}_RUNTIME", "--max-retries": "0",
                                     "--task-timeout": timeout}),
            ("run", "execute", name, {"--wait": None}),
            ("scheduler", "create", trigger, {"--schedule": schedule, "--time-zone": "Etc/UTC",
                                              "--http-method": "POST", "--oauth-service-account-email": f"${prefix}_INVOKER",
                                              "--uri": f"https://run.googleapis.com/v2/projects/$PROJECT/locations/us-central1/jobs/{name}:run"}),
            ("scheduler", "pause", trigger, {}),
            ("run", "update", name, {"--image": f"$PREVIOUS_{prefix}_IMAGE"}),
            ("run", "execute", name, {"--wait": None}),
            ("scheduler", "resume", trigger, {}),
            ("scheduler", "delete", trigger, {}),
            ("run", "delete", name, {}),
        ):
            command = ["gcloud", group, "jobs", verb]
            if group == "scheduler" and verb == "create":
                command.append("http")
            command.append(target)
            row = cloud[len(actions)]
            assert row[:len(command)] == command
            assert flags(row[len(command):]) == (location if group == "scheduler" else run) | extra
            actions.append(row)
        # A single paste must never run the resume before someone inspects the verification.
        line = f"gcloud run jobs update {name} "
        block = book.split(line, 1)[1].split("\n```", 1)
        assert f"gcloud run jobs execute {name} " in block[0]
        assert "scheduler jobs resume" not in block[0]
        before_resume = block[1].split(f"gcloud scheduler jobs resume {trigger}", 1)[0]
        assert "Resume only after" in before_resume
        assert ("status=ok" if expected == ledger else "v3.status") in before_resume
    assert actions == cloud


def test_absence_is_a_manual_check_and_the_deferred_items_remain_open():
    from scripts import monitoring_config

    assert not any("absen" in kind for kind in monitoring_config.CONDITION_KINDS)
    book = (ROOT / "infra/cloudrun/scheduled-jobs.md").read_text(encoding="utf-8")
    for phrase in ("one planned interval", "last successful", "Do not create the V3 schedule while the queue is off",
                   "72-hour", "one-way stop", "Zero deliveries", "03:15", "23:30", "00:30", "D-06"):
        assert phrase in book
    for phase, item in ((3, 33), (6, 95), (7, 110), (12, 431)):
        text = (ROOT / f"docs/architecture/phase{phase}-implementation-spec.md").read_text(encoding="utf-8")
        row, = [s for s in text.splitlines() if s.startswith(f"| DI-{item} |")]
        assert "D-05" in row and "scheduled-jobs.md" in row
    assert "72-hour" in row and "one-way" in row
    ops = ROOT / "infra/cloudrun"
    assert "scheduled-jobs.md" in (ops / "observability.md").read_text(encoding="utf-8")
    assert (ops / "deployment.md").read_text(encoding="utf-8").split("\n## ")[-1].startswith("Phase 12")


def test_deadline_before_commit_rolls_back_the_page_and_allows_fresh_status(job, monkeypatch, caplog):
    from sqlalchemy import event

    clock = [0.0]
    sessions = []
    append_all(job, synthetic_deliveries(1), now=WHEN)
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])

    def create():
        db = job()
        sessions.append(db)
        if len(sessions) == 1:
            event.listen(db, "before_commit", lambda session: clock.__setitem__(0, 540.0))
        return db

    monkeypatch.setattr(worker, "SessionLocal", create)
    code, lines = _run(caplog)
    assert code == 1 and lines[0]["message"] == "v3_cycle_time_limit" and "deliveries" not in lines[0]
    assert len(sessions) == 2 and sessions[0] is not sessions[1]
    assert lines[1]["event"] == "v3.status" and lines[1]["draws"]["considered"] == 0
    assert not _rows(job)


def test_a_late_status_cannot_supply_an_age(job, monkeypatch, caplog, capsys):
    clock = [0.0]
    original = metrics.slis
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    append_all(job, synthetic_deliveries(1), now=WHEN)

    def late(*args, **kwargs):
        read = original(*args, **kwargs)
        clock[0] = 600.0
        return read

    monkeypatch.setattr(metrics, "slis", late)
    code, lines = _run(caplog)
    assert code == 1 and lines[-1]["message"] == "v3_cycle_status_unavailable"
    assert lines[-1]["queue"] is None
    _read(lines, monkeypatch, capsys, age=None, coverage="0/1", decision="hold")


@pytest.mark.parametrize("after", [1, 2])
def test_an_intervening_scan_cannot_be_counted_as_one_continuous_cycle(job, monkeypatch, caplog, capsys, after):
    append_all(job, synthetic_deliveries(4), now=WHEN)
    monkeypatch.setattr(worker, "CYCLE_PAGE_SIZE", 1)
    original = scan.run_scan
    calls = []

    def split(**kwargs):
        page = original(**kwargs)
        if len(calls) + 1 == after:
            # A second scanner has its own execution and logging stream.
            original(**kwargs)
        calls.append(page)
        return page

    monkeypatch.setattr(scan, "run_scan", split)
    code, lines = _run(caplog)
    assert code == 1 and lines[0]["message"] == "v3_cycle_cursor_gap"
    assert lines[0]["done"] is False and "drawn_x6" not in lines[0]
    assert [r.to_seq for r in _rows(job)] == [1, 2, 3, 4, 4]
    _read(lines, monkeypatch, capsys, age="0/1", coverage=None, decision="hold")


def test_each_counter_is_summed_once_and_a_full_page_needs_a_short_successor(job, caplog, monkeypatch, capsys):
    from dataclasses import asdict

    pages = [
        scan.ScanResult(100, 600, 500, 350, 25, 11, 25, 3, 1, 0, False),
        scan.ScanResult(600, 1100, 500, 450, 15, 5, 11, 4, 0, 0, False),
        scan.ScanResult(1100, 1100, 0, 0, 0, 0, 0, 0, 0, 0, True),
    ]
    order = []

    def batch(**kwargs):
        assert kwargs["publish"] is False and kwargs["limit"] == 500
        order.append(len(order))
        return pages[order[-1]]

    monkeypatch.setattr(scan, "run_scan", batch)
    code, lines = _run(caplog)
    assert code == 0 and order == [0, 1, 2]
    assert [line["event"] for line in lines] == ["v3.scan", "v3.status"]
    expected = asdict(scan.ScanResult(100, 1100, 1000, 800, 40, 16, 36, 7, 1, 0, True))
    assert {key: lines[0][key] for key in expected} == expected
    _read(lines, monkeypatch, capsys, age="0/1", coverage="1/20", decision="promote")


def test_failure_after_a_committed_batch_hides_counts_and_does_not_replay_the_page(job, caplog, monkeypatch, capsys):
    append_all(job, synthetic_deliveries(3), now=WHEN)
    monkeypatch.setattr(worker, "CYCLE_PAGE_SIZE", 2)
    original, calls = scan.run_scan, []

    def first_page_only(**kwargs):
        calls.append(1)
        if len(calls) == 2:
            _fail()
        return original(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(scan, "run_scan", first_page_only)
        code, failed = _run(caplog)
    assert code == 1 and [line["event"] for line in failed] == ["v3.scan", "v3.status"]
    assert failed[0]["done"] is False and "deliveries" not in failed[0]
    assert failed[-1]["draws"]["considered"] == 2 and [r.to_seq for r in _rows(job)] == [2]
    code, good = _run(caplog)
    assert code == 0 and good[0]["from_seq"] == 2 and good[0]["deliveries"] == 1
    _read(failed + good, monkeypatch, capsys, age="0/1", coverage=None, decision="hold")


def test_the_database_work_observes_one_deadline_with_transaction_local_limits(job, monkeypatch):
    from sqlalchemy import text

    clock = [0.0]
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    with worker._session_before(20) as db:
        if db.get_bind().dialect.name == "postgresql":
            assert db.scalar(text("SHOW statement_timeout")) == "20s"
            clock[0] = 17.0
            assert db.scalar(text("SHOW statement_timeout")) == "3s"
        assert db.scalar(text("SELECT 1")) == 1
        clock[0] = 20.0
        with pytest.raises(worker._TimeLimit):
            db.scalar(text("SELECT 1"))


def test_status_keeps_the_savepoint_recovery(job, monkeypatch, caplog):
    from sqlalchemy import text

    from app.services import ehmf

    monkeypatch.setattr(ehmf, "mode", lambda *args, **kwargs: "shadow")
    with job() as db:
        # The fixture owns a disposable database. Make the optional relation unavailable.
        db.execute(text("ALTER TABLE ehmf_stops RENAME TO fixture_unavailable_stops"))
        db.commit()
    code, lines = _run(caplog)
    assert code == 0 and lines[-1]["ehmf"]["stop"]["reason"] == "unreadable"
    assert lines[-1]["queue"]["open"] == 0


@pytest.mark.parametrize("signal", [KeyboardInterrupt, SystemExit])
def test_an_interrupted_cycle_records_a_gap_and_keeps_the_exception(job, monkeypatch, caplog, capsys, signal):
    append_all(job, synthetic_deliveries(3), now=WHEN)
    monkeypatch.setattr(worker, "CYCLE_PAGE_SIZE", 2)
    original, lines = scan.run_scan, []
    error = signal(MARKER)
    calls = 0

    def interrupt(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise error
        return original(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(scan, "run_scan", interrupt)
        with caplog.at_level(logging.INFO), pytest.raises(signal) as caught:
            worker.main(["cycle"])
    assert caught.value is error
    for record in caplog.records:
        if getattr(record, FIELDS, {}).get("event") == "v3.scan":
            row = copy(record)
            row.created = WHEN.timestamp()
            lines.append(json.loads(JsonLineFormatter().format(row)))
    assert len(lines) == 1 and lines[0]["message"] == "v3_cycle_interrupted"
    assert lines[0]["done"] is False
    assert not ({"records", "deliveries", "drawn_x6", "drawn_x5", "items_updated", "items_created",
                 "from_seq", "to_seq", "unparsed", "model_changes"} & lines[0].keys())
    assert MARKER not in caplog.text and [row.to_seq for row in _rows(job)] == [2]
    code, good = _run(caplog)
    assert code == 0 and good[0]["from_seq"] == 2
    _read(lines + good, monkeypatch, capsys, age="0/1", coverage=None, decision="hold")


def test_the_statement_limit_does_not_outlive_its_transaction(job, monkeypatch):
    from sqlalchemy import text

    probe = text("SELECT pg_backend_pid(), current_setting('statement_timeout')")
    with job() as db:
        if db.get_bind().dialect.name != "postgresql":
            pytest.skip("PostgreSQL only")
        pid, before = db.execute(probe).one()
    monkeypatch.setattr(worker, "monotonic", lambda: 0.0)
    seconds = 21 if before == "20s" else 20
    with worker._session_before(seconds) as db:
        assert db.execute(probe).one() == (pid, f"{seconds}s")
        db.commit()
    with job() as db:
        assert db.execute(probe).one() == (pid, before)


def test_the_old_scan_line_keeps_its_exact_fields(job, monkeypatch, caplog):
    append_all(job, synthetic_deliveries(1), now=WHEN)
    original = scan.run_scan
    monkeypatch.setattr(scan, "run_scan", lambda **kwargs: original(session_factory=job, **kwargs))
    code, _ = _run(caplog, "scan")
    assert code == 0
    record, = [r for r in caplog.records if getattr(r, FIELDS, {}).get("event") == "v3.scan"]
    assert (record.name, record.levelname, record.getMessage()) == ("qcai.v3", "INFO", "V3 scan")
    assert list(getattr(record, FIELDS)) == [
        "event", "from_seq", "to_seq", "records", "deliveries", "drawn_x6", "drawn_x5", "items_created",
        "items_updated", "model_changes", "unparsed", "done",
    ]


def test_job_guidance_distinguishes_incidents_from_startup_and_recovery():
    ops = ROOT / "infra/cloudrun"
    book = (ops / "scheduled-jobs.md").read_text(encoding="utf-8")
    pre, jobs = book.split("## Daily ledger digest", 1)
    ledger, cycle = jobs.split("## V3 scan and status cycle", 1)
    for term in ("one command at a time", "run.jobs.setIamPolicy", "before creating the schedule",
                 "drain active executions", "erasure gate", "repoint each existing job"):
        assert term in pre
    for term in ("provenance_incomplete", "image and package inventory first", "provenance_mismatch",
                 "broken", "no result line", "Invalid arguments"):
        assert term in ledger
    for term in ("MODEL_GATEWAY", "TWO_PASS_TUTOR", "V1_PIPELINE", "EHMF", "shadow", "reports `ehmf` null",
                 "start-up", "Do not retry", "v3_cycle_interrupted", "Hold the canary for that window"):
        assert term in cycle
    recovery = (ops / "disaster-recovery.md").read_text(encoding="utf-8")
    first = recovery.split("1. **Pause the retention job first.**", 1)[1].split("\n2. ", 1)[0]
    assert "scheduled-jobs.md" in first and "step 7" in first
