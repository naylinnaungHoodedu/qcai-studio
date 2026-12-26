"""scripts/x6_quarterly_audit.py (W12-12, AC-12-5, PD-261): the judgement of the quarterly X6 audit. The snapshots of the
first tests come from a real V3 scan, real reviews and the real exporter over a new synthetic database; the others change
the committed sample. Expected values are written out."""

from __future__ import annotations

import ast
from copy import deepcopy
import dataclasses
from datetime import UTC, datetime
from fractions import Fraction
from functools import cache
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from textwrap import dedent
import types

import pytest
from sqlalchemy import insert, text

from app.core import config_package
from app.core.config import Settings
from app.db_models import V3Event
from app.services.v3 import queue
from app.services.v3.draw import draw_trigger, u64
from app.services.v3.rules import MAX_ROUNDS
from app.services.v3.scan import scan_until_done
from scripts import export_x6_audit_snapshot as exporter, phase12_packet as packet, read_only_export, rollback_by_digest, x6_quarterly_audit as command
from test_cloud_write_gate import imported_process_uses
from tutor_fakes import make_entry
import v3_fakes

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "x6_quarterly_audit.py"
SAMPLE = json.loads((ROOT / "docs/evaluation/phase12/x6_quarterly_audit_v1.json").read_bytes())
SETTINGS = Settings(_env_file=None, environment="development", v3_queue="shadow", config_package_path=None)
PACKAGE = config_package.get_config_package(SETTINGS)
SHA = "c1c55f55b10a6963464bd608ef14541f3e8a11e55ef37c00950f85023033252b"
A, B, OWNER = "p-a5e28f468eee9448864f9ceabb1bf5c2", "p-aebb15cbefc378426ab6093626347a67", "p-dc0aca5e81cccf3f43411c454bfb644c"
ACCOUNTS = {"synthetic-marker-a": A, "synthetic-marker-b": B}
RELEASE = "2027-01-12T080000Z_000001_0000.json"
OLD, REFUSED, CLEARANCE = "2026-12-30T090000Z_000001_0000.json", "2027-02-03T101500Z_000001_0000.json", "2027-02-04T120000Z.freeze-clearance"
NOW = datetime(2027, 4, 2, 10, 0, 0, tzinfo=UTC)
ERASED = {"not_measured": "erased"}


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def inputs() -> types.SimpleNamespace:
    given = deepcopy(SAMPLE["inputs"])
    return types.SimpleNamespace(snapshot=given["snapshot"], statement=given["statement"], records=given["records"], tree=given["records_tree"],
                                 environment="development", quarter="2027-Q1", now=NOW, shipped={})


def judge(x) -> tuple[int, dict]:
    return command.audit(x.snapshot, x.statement, {name: value.encode() for name, value in x.records.items()}, x.tree,
                         environment=x.environment, quarter=x.quarter, now=x.now)


def run(monkeypatch, capsys, x, folder: Path, *, clock: datetime | None = None) -> tuple[int, dict]:
    """The command as an operator starts it, with files, standard input and one line of output."""
    (folder / "records").mkdir(exist_ok=True)
    for name, value in x.records.items():
        (folder / "records" / name).write_bytes(value.encode())
    (folder / "statement.json").write_text(json.dumps(x.statement), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(json.dumps(x.snapshot).encode())))
    monkeypatch.setattr(packet, "now", lambda: clock or x.now)
    code = command.main(["--environment", x.environment, "--quarter", x.quarter, "--statement", str(folder / "statement.json"),
                         "--records", str(folder / "records"), "--records-tree", x.tree])
    said = capsys.readouterr()
    assert said.err == "" and said.out.count("\n") == 1
    return code, json.loads(said.out)


# ------------------------------------------------------------------------------------- a real scan and a real export


def response_ids(wanted: str | None, count: int) -> list[str]:
    found = (name for name in map(v3_fakes.synthetic_id, range(1, 5000))
             if draw_trigger(PACKAGE.v3.draw_seed, name, base=PACKAGE.v3.draw_rate, elevated=PACKAGE.v3.x5_rate, x5_active=True) == wanted)
    return [next(found) for _ in range(count)]


X6, X5, NONE = response_ids("X6", 5), response_ids("X5", 2), response_ids(None, 6)


def entry(name: str, decision: str = "answer"):
    claim, span_id = v3_fakes.quotable_claim()
    return make_entry(name, decision=decision, text=claim, span_id=span_id)


def claude(name: str):
    plain = entry(name)
    return plain.model_copy(update={"versions": plain.versions.model_copy(update={"generator_id": "claude-grounded-v1"})})


def deliveries() -> list[tuple[str, object]]:
    """Ledger numbers 1 to 12. Number 2 is delivered after number 3, on the other side of the border."""
    return [("2026-12-31T23:59:58", entry(NONE[0])), ("2027-01-01T00:00:00.200000", entry(X6[0])), ("2026-12-31T23:59:59.900000", entry(X6[1])),
            ("2027-01-04T10:15:07", make_entry(delivery="shadow", shadowed_response_id=X6[0])), ("2027-02-01T09:00:00", claude(NONE[1])),
            ("2027-02-10T18:00:31", entry(X5[0], "abstain")), ("2027-02-10T18:02:12", entry(X5[1])), ("2027-02-11T00:00:00", entry(X6[2], "abstain")),
            ("2027-03-20T07:41:55", entry(NONE[2])), ("2027-03-20T07:41:56", entry(NONE[3], "abstain")),
            ("2027-03-31T23:59:59.999999", entry(X6[3])), ("2027-04-01T00:00:00", entry(X6[4]))]


@pytest.fixture
def database(monkeypatch):
    monkeypatch.setattr(read_only_export, "clock", lambda: utc("2027-04-02T08:00:00.700000"))
    with v3_fakes.fresh_v3_sessions() as (factory, engine):
        for when, value in deliveries():
            v3_fakes.append_all(factory, [value], now=utc(when))
        yield factory, engine


def scan(factory) -> None:
    """The X5 window opens after number 5 and holds the next five considered deliveries."""
    with factory() as db:
        db.execute(insert(V3Event).values(kind="model_change", payload="{}", from_ledger_seq=5, window_deliveries=5, created_at=NOW))
        db.commit()
    with v3_fakes.double_review_selection(False):
        scan_until_done(settings=SETTINGS, package=PACKAGE, session_factory=factory, now=utc("2027-04-01T01:00:00"))


def close_reviews(factory, seqs) -> None:
    for number, seq in enumerate(seqs):
        user, now = sorted(ACCOUNTS)[number % 2], utc(f"2027-04-01T09:00:{number:02d}")
        with factory() as db:
            item = db.scalar(text("SELECT item_id FROM v3_queue_items WHERE ledger_seq = :seq AND claim_key = ''"), {"seq": seq})
            queue.claim_item(db, item, user_id=user, now=now, package=PACKAGE)
            queue.adjudicate(db, item, v3_fakes.supported_labels(deliveries()[seq - 1][1])(f"key-0000{number}"), user_id=user, now=now, package=PACKAGE)


def exported(engine, folder: Path, quarter: str = "2027-Q1") -> dict:
    keys = folder / "keys.json"
    keys.write_text(json.dumps({"report": "qcai-x6-reviewer-keys", "format_version": 1,
                                "reviewers": [{"account": name, "person": key} for name, key in ACCOUNTS.items()]}), encoding="utf-8")
    out = io.BytesIO()
    assert exporter.main(["--environment", "development", "--quarter", quarter, "--reviewers", str(keys)], engine=engine, stdout=out) == 0
    return json.loads(out.getvalue())


def test_ac_12_5_the_quarterly_report_covers_every_x6_drawn_delivery_in_the_quarter(database, tmp_path, monkeypatch, capsys):
    factory, engine = database
    scan(factory)
    close_reviews(factory, (2, 3, 8, 11))
    x = inputs()
    x.snapshot = exported(engine, tmp_path)
    code, report = run(monkeypatch, capsys, x, tmp_path)
    assert (code, report["state"], report["problems"]) == (0, "covered", [])
    assert report["x6"] == {"rate": "1/20", "drawn": 3, "share": "3/7", "decisions": {"answer": 2, "abstain": 1}, "closed": 3, "open": 0,
                            "not_reviewable": 0, "seqs": [2, 8, 11]}
    assert report["x5"] == {"drawn": 2, "seqs": [6, 7], "text": "listed apart, not counted as X6; plan L2708 is open"}
    assert report["considered"] == 7 and report["not_drawn"] == {"count": 1, "text": "delivered, not drawn (DI-190)"}
    assert report["not_deliveries"] == {"shadow": 1, "other_quarter": 1}

    # The delivery of 23:59:59.9 stands in the quarter before, and only there.
    q4 = inputs()
    q4.snapshot, q4.quarter = exported(engine, tmp_path, "2026-Q4"), "2026-Q4"
    q4.statement["quarter"], q4.statement["releases"][0]["record"] = "2026-Q4", OLD
    code, before = run(monkeypatch, capsys, q4, tmp_path)
    assert (code, before["state"], before["x6"]["seqs"], before["considered"]) == (0, "covered", [3], 2)

    # Whatever way one X6 draw is left out of the export, the quarter is not covered.
    row = x.snapshot["deliveries"][0]
    assert (row["seq"], row["drawn"]) == (2, "X6")

    def left_out(moved_to):
        y = deepcopy(x)
        y.snapshot["deliveries"].pop(0)
        y.snapshot["reviews"].pop(0)
        if moved_to:
            y.snapshot["classes"]["considered"] -= 1
            y.snapshot["classes"][moved_to] += 1
        return judge(y)[1]["problems"]

    assert left_out(None) == ["considered_count_differs", "draw_counts_differ"]
    assert left_out("not_drawn_di190") == left_out("other_quarter") == left_out("shadow") == ["draw_counts_differ"]
    y = deepcopy(x)
    y.snapshot["deliveries"][0]["drawn"] = None
    assert judge(y)[1]["problems"] == ["draw_differs_from_the_rule"]

    # A quarter cut by number: from the first number of the quarter on, or from the last number of the quarter before.
    y = deepcopy(x)
    y.snapshot["deliveries"].insert(1, exported(engine, tmp_path, "2026-Q4")["deliveries"][1])
    y.snapshot["classes"].update(considered=8, other_quarter=0)
    assert judge(y)[1]["problems"] == ["delivery_outside_the_quarter", "draw_counts_differ", "reviews_do_not_match_the_draw"]
    y = deepcopy(x)
    y.snapshot["deliveries"].pop(0)
    y.snapshot["reviews"].pop(0)
    y.snapshot["ledger"].update(first_seq=4, before_utc="2026-12-31T23:59:59Z")
    y.snapshot["classes"].update(considered=6, other_quarter=0)
    assert judge(y)[1]["problems"] == ["draw_counts_differ"]


def test_a_quarter_that_was_never_scanned_or_has_an_open_review_is_not_covered(database, tmp_path, monkeypatch, capsys):
    factory, engine = database
    x = inputs()
    x.snapshot = exported(engine, tmp_path)
    assert x.snapshot["draw"] == {"not_measured": "never_scanned"} and x.snapshot["classes"]["not_scanned"] == 7
    code, report = run(monkeypatch, capsys, x, tmp_path)
    assert (code, report["state"], report["problems"], report["packages"]) == (1, "no_draw", [], [])
    assert report["x6"] == report["x5"] == {"not_measured": "never_scanned"}
    assert report["auditor_role"] is None and report["reviewer_check"] == {"kind": "synthetic", "passed": False}
    scan(factory)
    close_reviews(factory, (2, 3, 8))
    x.snapshot = exported(engine, tmp_path)
    code, report = run(monkeypatch, capsys, x, tmp_path)
    assert (code, report["state"], report["problems"]) == (1, "open", [])
    assert [report["x6"][name] for name in ("drawn", "closed", "open", "not_reviewable")] == [3, 2, 1, 0]
    x.snapshot, x.quarter, x.statement["quarter"], x.statement["releases"] = exported(engine, tmp_path, "2026-Q3"), "2026-Q3", "2026-Q3", []
    assert x.snapshot["ledger"] == {"not_measured": "no_records"}
    code, report = run(monkeypatch, capsys, x, tmp_path)
    assert (code, report["state"], report["problems"], report["considered"]) == (1, "nothing_drawn", [], 0)


# ----------------------------------------------------------------------------------------------- codes and neighbours


_read = command.package_facts
_facts = cache(_read)


@pytest.fixture(autouse=True)
def _packages(monkeypatch):
    """The shipped packages are read once for all tests of this module that do not test that reading."""
    monkeypatch.setattr(command, "package_facts", _facts)


@pytest.fixture
def real_packages(_packages, monkeypatch):
    monkeypatch.setattr(command, "package_facts", _read)


def put(part: str, path: tuple, value):
    def change(x):
        target = getattr(x, part)
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value
    return change


def snap(*path_and_value):
    return put("snapshot", path_and_value[:-1], path_and_value[-1])


def stated(*path_and_value):
    return put("statement", path_and_value[:-1], path_and_value[-1])


def option(name: str, value):
    return lambda x: setattr(x, name, value)


def both(*changes):
    def change(x):
        for one in changes:
            one(x)
    return change


def nothing(x) -> None:
    pass


def empty(x) -> None:
    zero = dict.fromkeys(x.snapshot["classes"], 0)
    x.snapshot.update(ledger={"not_measured": "no_records"}, classes=zero, deliveries=[], reviews=[])
    x.snapshot["draw"].update(packages=[], counts={"considered": 0, "x6": 0, "x5": 0})


def from_one(x) -> None:
    x.snapshot["ledger"]["first_seq"] = 1
    x.snapshot["classes"]["other_quarter"] += 200


def check_ends_at(number: int):
    return lambda x: x.snapshot["ledger_check"].update(records=number, last_seq=number)


def without_a_row(x) -> None:
    del x.snapshot["deliveries"][1]
    x.snapshot["classes"].update(considered=5, shadow=2)
    x.snapshot["draw"]["counts"]["considered"] = 5


def packages(*rates):
    """The snapshot's package, and one made-up package for each pair of rates."""
    def change(x):
        x.shipped = {str(number) * 64: dataclasses.replace(PACKAGE.v3, draw_rate=PACKAGE.v3.draw_rate * times, x5_rate=PACKAGE.v3.x5_rate * more)
                     for number, (times, more) in enumerate(rates)}
        x.snapshot["draw"]["packages"] = [*x.shipped, SHA]
    return change


def another_person(**values):
    return lambda x: x.statement["people"].append({"person": OWNER, "role": "reviewer", "kind": "synthetic", **values})


def rounds(count: int):
    """The first review with so many rounds, each by another reviewer, all in the same second."""
    def change(x):
        first = x.snapshot["reviews"][0]["rounds"][0]
        x.snapshot["reviews"][0]["rounds"] = [{**first, "round": number, "reviewer": f"p-{number:032x}"} for number in range(1, count + 1)]
        x.statement["people"] += [{**x.statement["people"][0], "person": f"p-{number:032x}"} for number in range(1, count + 1)]
    return change


def test_a_review_has_at_most_the_three_rounds_of_the_queue(monkeypatch):
    assert command.MAX_ROUNDS == MAX_ROUNDS == 3
    assert judged(monkeypatch, rounds(3))[0] == 0
    # An erased first reviewer leaves the round in place; the audit is then not covered, whoever did the second round.
    code, report = judged(monkeypatch, snap("reviews", 1, "rounds", 0, "reviewer", ERASED))
    assert code == 1 and report["problems"] == ["reviewer_not_shown"]


def crlf(x) -> None:
    x.records = {name: value.replace("\n", "\r\n") for name, value in x.records.items()}


def recorded(when: str):
    """One more deployment record, in the folder and in its tree."""
    def change(x):
        x.records["later.json"] = json.dumps({"recorded_utc": when})
        x.tree = command.records_tree({name: value.encode() for name, value in x.records.items()})
    return change


def release(**values):
    return lambda x: x.statement["releases"].append({"record": RELEASE, "authors": ["agent"], "approvers": [OWNER], **values})


ROUND = ("reviews", 0, "rounds", 0)
LONE, X6_LAST, X6_PAST, X5_LAST, X5_PAST = (("deliveries", 1), "0ccccccccccccccc", "0ccccccccccccccd", "3333333333333333", "3333333333333334")

# code -> (faults, accepted neighbours). A fault gives exactly this code, or this code and the ones named beside it.
ROUND_1 = SAMPLE["inputs"]["snapshot"]["reviews"][1]["rounds"][0]["adjudicated_utc"]
BEFORE_ROUND_1 = "2027-03-24T00:00:00Z"
CASES = {
    "other_environment_or_quarter": ([snap("quarter", "2026-Q4"), stated("quarter", "2027-Q2")], [nothing]),
    "reviewer_pool_unstaffed": ([both(option("environment", "production"), snap("environment", "production"), stated("environment", "production"))], [nothing]),
    "time_in_the_future": ([option("now", utc("2027-04-02T08:59:59")), (snap("ledger", "after_utc", "2027-04-02T10:00:01Z"), ["quarter_cut_at_the_end"]),
                            recorded("2027-04-02T10:00:01Z")],
                           [option("now", utc("2027-04-02T09:00:00")), both(snap("ledger", "after_utc", "2027-04-02T10:00:00Z"), snap("exported_utc", "2027-04-02T10:00:00Z")),
                            recorded("2027-04-02T10:00:00Z")]),
    "quarter_not_over": ([(snap("exported_utc", "2027-03-31T23:59:59Z"), ["quarter_cut_at_the_end"])], [snap("exported_utc", "2027-04-01T00:00:00Z")]),
    "ledger_check_failed": ([snap("ledger_check", "status", "broken"), snap("ledger_check", "first_seq", 2), snap("ledger_check", "records", 209),
                             snap("ledger_check", "records", 211)],
                            [check_ends_at(211)]),
    "ledger_check_too_short": ([check_ends_at(208), snap("draw", "scanned_to_seq", 211), both(empty, snap("draw", "scanned_to_seq", 211))],
                               [both(check_ends_at(209), snap("ledger", "after_utc", None), snap("draw", "scanned_to_seq", 209)), snap("draw", "scanned_to_seq", 210)]),
    "empty_quarter_with_records": ([both(empty, snap("classes", "shadow", 1)), (snap("ledger", {"not_measured": "no_records"}), []),
                                    (both(snap("ledger", {"not_measured": "no_records"}), snap("classes", dict.fromkeys(command.CLASSES, 0))),
                                     ["considered_count_differs"])], [empty]),
    "quarter_cut_at_the_start": ([snap("ledger", "before_utc", "2027-01-01T00:00:00Z"), snap("ledger", "before_utc", "2027-04-02T08:00:01Z"), snap("ledger", "before_utc", None), from_one],
                                 [snap("ledger", "before_utc", "2026-12-31T23:59:59Z"), snap("ledger", "before_utc", "2027-04-02T08:00:00Z"), both(from_one, snap("ledger", "before_utc", None))]),
    "quarter_cut_at_the_end": ([snap("ledger", "after_utc", "2027-03-31T23:59:59Z"), snap("ledger", "after_utc", "2027-04-02T08:00:01Z"), snap("ledger", "after_utc", None),
                                both(check_ends_at(209), snap("draw", "scanned_to_seq", 209))],
                               [snap("ledger", "after_utc", "2027-04-01T00:00:01Z"), snap("ledger", "after_utc", "2027-04-02T08:00:00Z"),
                                both(check_ends_at(209), snap("ledger", "after_utc", None), snap("draw", "scanned_to_seq", 209))]),
    "class_counts_do_not_sum": ([snap("classes", "shadow", 2), snap("classes", "shadow", 0)], [both(snap("classes", "shadow", 2), snap("classes", "other_quarter", 0))]),
    "considered_count_differs": ([both(snap("classes", "considered", 5), snap("classes", "shadow", 2))], [without_a_row]),
    "delivery_listed_twice": ([snap(*LONE, "seq", 205)], [snap(*LONE, "seq", 206)]),
    "delivery_outside_the_range": ([snap(*LONE, "seq", 200), snap(*LONE, "seq", 210)], [snap(*LONE, "seq", 202)]),
    "delivery_outside_the_quarter": ([snap(*LONE, "delivered_utc", "2026-12-31T23:59:59Z"), snap(*LONE, "delivered_utc", "2027-04-01T00:00:00Z")],
                                     [snap(*LONE, "delivered_utc", "2027-01-01T00:00:00Z"), snap(*LONE, "delivered_utc", "2027-03-31T23:59:59Z")]),
    "unknown_draw_package": ([snap("draw", "packages", ["0" * 64]), snap("draw", "packages", [SHA, "0" * 64]), snap("draw", "rule", "another-rule-v1"),
                              snap("draw", "packages", [])], [packages((1, 1)), empty]),
    "draw_rates_changed": ([packages((2, 1)), packages((1, 2))], [packages((1, 1))]),
    "deliveries_not_scanned": ([snap("draw", "scanned_to_seq", 208), both(snap("classes", "not_scanned", 1), snap("classes", "shadow", 0))],
                               [snap("draw", "scanned_to_seq", 209)]),
    "draw_differs_from_the_rule": ([snap(*LONE, "drawn", "X6"), snap("deliveries", 0, "drawn", None), snap("deliveries", 2, "drawn", "X6"),
                                    (snap("deliveries", 0, "draw_value", X6_PAST), ["draw_counts_differ", "reviews_do_not_match_the_draw"]),
                                    (snap("deliveries", 2, "draw_value", X5_PAST), ["draw_counts_differ"])],
                                   [snap("deliveries", 0, "draw_value", X6_LAST), snap("deliveries", 2, "draw_value", X5_LAST)]),
    "draw_counts_differ": ([snap("draw", "counts", name, 9) for name in ("considered", "x6", "x5")] + [snap("draw", {"not_measured": "never_scanned"})],
                           [nothing]),
    "reviews_do_not_match_the_draw": ([lambda x: x.snapshot["reviews"].pop(), lambda x: x.snapshot["reviews"].append(deepcopy(x.snapshot["reviews"][0])),
                                       lambda x: x.snapshot["reviews"].append({"seq": 204, "state": "open", "rounds": []})],
                                      [lambda x: x.snapshot["reviews"].reverse()]),
    "deliveries_without_a_record": ([snap("non_auditable", "lost_records", 1)], [snap("non_auditable", "ledger_disabled", 1)]),
    "exported_too_early": ([snap("non_auditable", "pending", 1)], [snap("non_auditable", "tutor_turns", 1)]),
    "records_differ_from_their_tree": ([lambda x: x.records.pop(OLD), lambda x: x.records.pop(CLEARANCE), option("tree", "0" * 40),
                                        lambda x: x.records.update({"notes.txt": "synthetic"})], [crlf]),
    "releases_do_not_match_the_records": ([stated("releases", []), release(), release(record=REFUSED), release(record=OLD), release(record=CLEARANCE),
                                           stated("releases", 0, "authors", []), stated("releases", 0, "approvers", []), stated("stated_utc", "2027-01-12T07:59:59Z")],
                                          [stated("releases", 0, "authors", ["agent", OWNER]), stated("stated_utc", "2027-01-12T08:00:00Z")]),
    "person_listed_twice": ([lambda x: x.statement["people"].append(dict(x.statement["people"][0])),
                             (lambda x: x.statement["people"].insert(0, {**x.statement["people"][0], "kind": "model"}), ["reviewer_not_independent"])],
                            [another_person()]),
    "reviewer_not_shown": ([snap(*ROUND, "reviewer", ERASED), snap(*ROUND, "reviewer", "p-" + "0" * 32), lambda x: x.statement["people"].pop()],
                           [snap(*ROUND, "reviewer", B)]),
    "reviewer_not_independent": ([stated("people", 0, "kind", "model"), stated("releases", 0, "authors", ["agent", A]),
                                  stated("releases", 0, "approvers", [OWNER, B])], [another_person(), another_person(kind="model")]),
    "reviewer_kind_not_admitted": ([stated("people", 0, "kind", "person")], [another_person(kind="person")]),
    "reviewer_role_missing": ([stated("people", 1, "role", "learner"), stated("people", 0, "role", "Reviewer")], [another_person(role="learner")]),
    "one_reviewer_in_two_rounds": ([snap("reviews", 1, "rounds", 1, "reviewer", B)], [snap(*ROUND, "reviewer", B)]),
    "review_time_impossible": ([snap(*ROUND, "adjudicated_utc", "2026-12-31T23:59:59Z"), snap(*ROUND, "adjudicated_utc", "2027-04-02T08:00:01Z"),
                                snap("reviews", 1, "rounds", 1, "adjudicated_utc", BEFORE_ROUND_1)],
                               [snap(*ROUND, "adjudicated_utc", "2027-01-01T00:00:00Z"), snap(*ROUND, "adjudicated_utc", "2027-04-02T08:00:00Z"),
                                snap("reviews", 1, "rounds", 1, "adjudicated_utc", ROUND_1)]),
}


def judged(monkeypatch, change) -> tuple[int, dict]:
    x = inputs()
    change(x)
    own, admitted, shipped = _facts(x.environment)
    monkeypatch.setattr(command, "package_facts", lambda environment: (own, admitted, {**shipped, **x.shipped}))
    return judge(x)


@pytest.mark.parametrize("code,number", [(code, number) for code, (faults, _) in CASES.items() for number in range(len(faults))])
def test_each_problem_code_has_its_condition(monkeypatch, code, number):
    fault = CASES[code][0][number]
    change, beside = fault if isinstance(fault, tuple) else (fault, [])
    exit_code, report = judged(monkeypatch, change)
    assert exit_code == 1 and sorted(report["problems"]) == sorted([code, *beside])
    assert report["state"] == ("refused" if code == "reviewer_pool_unstaffed" else "failed")


@pytest.mark.parametrize("code,number", [(code, number) for code, (_, neighbours) in CASES.items() for number in range(len(neighbours))])
def test_each_problem_code_has_an_accepted_neighbour(monkeypatch, code, number):
    change = CASES[code][1][number]
    exit_code, report = judged(monkeypatch, change)
    assert (exit_code, report["state"], report["problems"]) == ((1, "nothing_drawn", []) if change is empty else (0, "covered", []))


def test_the_codes_stand_once_in_the_code_and_in_order_in_the_docstring():
    body = ast.parse(SCRIPT.read_text(encoding="utf-8")).body
    words = [node.value for part in body[1:] for node in ast.walk(part) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    listed = re.findall(r"^  ([a-z][a-z0-9_]+) {3,}\S", command.__doc__.split("Problem codes:\n")[1], re.MULTILINE)
    assert listed == list(CASES) and len(listed) == 31
    assert {code: words.count(code) for code in listed} == dict.fromkeys(listed, 1)
    states = re.findall(r"^  (\w+) {2,}\S", command.__doc__.split("States, the first that fits:\n")[1].split("Problem codes:")[0], re.MULTILINE)
    assert states == ["refused", "failed", "no_draw", "nothing_drawn", "open", "covered"]


def test_the_codes_and_fixed_texts_stand_in_the_specification_and_the_runbook():
    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    part = spec.split("\n#### W12-12 quarterly X6 audit\n", 1)[1].split("\n#### ", 1)[0]
    assert re.findall(r"^\| `([a-z0-9_]+)` \| ", part, re.MULTILINE) == list(CASES)
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    steps = runbook.split("\n### Quarterly X6 audit (W12-12, AC-12-5)\n", 1)[1].split("\n### ", 1)[0]
    assert all(f"`{code}`" in steps for code in CASES)
    for text in ("refused: x6_quarterly_audit_v1.json differs from its sources", "refused: x6_quarterly_audit_v1.json exists"):
        assert text in part and text in steps


def test_several_problems_stand_in_the_order_of_the_list(monkeypatch):
    _, report = judged(monkeypatch, both(stated("releases", []), snap("ledger_check", "status", "broken"), snap("quarter", "2027-Q2"), snap(*ROUND, "reviewer", ERASED)))
    assert report["problems"] == ["other_environment_or_quarter", "ledger_check_failed", "releases_do_not_match_the_records", "reviewer_not_shown"]


def test_a_failed_report_shows_the_numbers_as_exported_and_the_lowest_known_rate(monkeypatch):
    _, report = judged(monkeypatch, both(snap("classes", "considered", 5), snap("classes", "shadow", 2)))
    assert (report["considered"], report["x6"]["share"]) == (5, "2/6")
    _, report = judged(monkeypatch, packages((2, 1)))
    assert (report["problems"], report["x6"]["rate"]) == (["draw_rates_changed"], "1/20")


def test_the_report_tells_shadow_records_and_records_of_another_quarter_apart(monkeypatch):
    code, report = judged(monkeypatch, both(snap("classes", "shadow", 2), snap("classes", "other_quarter", 0)))
    assert (code, report["not_deliveries"]) == (0, {"shadow": 2, "other_quarter": 0})


@pytest.mark.parametrize("quarter,start,end", [
    ("2027-Q1", "2027-01-01", "2027-04-01"), ("2027-Q2", "2027-04-01", "2027-07-01"), ("2027-Q3", "2027-07-01", "2027-10-01"),
    ("2027-Q4", "2027-10-01", "2028-01-01"), ("2028-Q1", "2028-01-01", "2028-04-01")])
def test_a_quarter_is_three_utc_calendar_months(quarter, start, end):
    assert command.borders(quarter) == (utc(start), utc(end))


# ------------------------------------------------------------------------------------------------------- the reviewer


def reviewer_words(report: dict) -> tuple:
    return report["auditor_role"], report["independence"], report["reviewer_check"]["passed"]


@pytest.fixture
def staffed(monkeypatch):
    """A checkout whose package says that the reviewer pool is staffed."""
    own, _, shipped = _facts("development")
    monkeypatch.setattr(command, "package_facts", lambda environment: (dataclasses.replace(own, reviewer_pool="staffed"), True, shipped))


def test_ac_12_5_a_reviewer_who_is_not_independent_is_refused(tmp_path, monkeypatch, capsys):
    changes = {"author": stated("releases", 0, "authors", ["agent", A]), "approver": stated("releases", 0, "approvers", [A]),
               "model": stated("people", 0, "kind", "model")}
    for name, change in changes.items():
        x = inputs()
        change(x)
        (tmp_path / name).mkdir()
        code, report = run(monkeypatch, capsys, x, tmp_path / name)
        assert (code, report["state"], report["problems"]) == (1, "failed", ["reviewer_not_independent"]), name
        assert reviewer_words(report) == ("reviewer", "UNSTAFFED (D-18)", False)
    # The release that the reviewer wrote is left out of the statement, and its record out of the folder.
    x = inputs()
    x.statement["releases"] = []
    del x.records[RELEASE]
    (tmp_path / "removed").mkdir()
    code, report = run(monkeypatch, capsys, x, tmp_path / "removed")
    assert (code, report["problems"], report["reviewer_check"]["passed"]) == (1, ["records_differ_from_their_tree"], False)


def test_the_report_says_what_is_shown_about_a_staffed_pool(staffed):
    def words(change):
        x = inputs()
        change(x)
        return reviewer_words(judge(x)[1])

    assert words(nothing) == ("reviewer", "INDEPENDENT", True)
    assert words(stated("releases", 0, "authors", [A])) == ("reviewer", "NOT INDEPENDENT", False)
    assert words(snap(*ROUND, "reviewer", ERASED)) == (None, "NOT SHOWN", False)
    assert words(both(snap(*ROUND, "reviewer", ERASED), stated("releases", 0, "authors", [A]))) == (None, "NOT INDEPENDENT", False)
    assert words(stated("releases", [])) == words(option("tree", "0" * 40)) == ("reviewer", "NOT SHOWN", False)
    assert words(stated("people", 0, "role", "learner")) == (None, "INDEPENDENT", False)
    assert words(empty) == (None, "NOT SHOWN", False)


@pytest.mark.usefixtures("real_packages")
@pytest.mark.parametrize("environment", ["staging", "preview", "production"])
def test_ac_12_5_outside_development_the_audit_refuses_while_d_18_is_open(environment, tmp_path, monkeypatch, capsys):
    x = inputs()
    x.environment = x.snapshot["environment"] = x.statement["environment"] = environment
    for row in x.statement["people"]:
        row["kind"] = "person"
    head = {"report": "qcai-x6-quarterly-audit", "format_version": 1, "environment": environment, "quarter": "2027-Q1", "state": "refused"}
    assert run(monkeypatch, capsys, x, tmp_path) == (1, {**head, "problems": ["reviewer_pool_unstaffed"]})
    # The option does not open a snapshot of another environment.
    x.environment = "development"
    refused = (1, {**head, "environment": "development", "problems": ["other_environment_or_quarter"]})
    assert run(monkeypatch, capsys, x, tmp_path) == refused
    for part in ("snapshot", "statement"):
        one = inputs()
        getattr(one, part)["environment"] = environment
        assert run(monkeypatch, capsys, one, tmp_path) == refused, part


def test_outside_development_a_staffed_pool_needs_persons(staffed):
    x = inputs()
    x.environment = x.snapshot["environment"] = x.statement["environment"] = "production"
    code, report = judge(x)
    assert (code, report["problems"], report["reviewer_check"]) == (1, ["reviewer_kind_not_admitted"], {"kind": "person", "passed": False})
    for row in x.statement["people"]:
        row["kind"] = "person"
    code, report = judge(x)
    assert (code, report["state"], report["evidence"], report["independence"]) == (0, "covered", "production", "INDEPENDENT")


# ------------------------------------------------------------------------------------------------------ draw and states


@pytest.mark.parametrize("change,state,numbers", [
    (nothing, "covered", (2, 2, 0, 0)), (snap("reviews", 1, "state", "open"), "open", (2, 1, 1, 0)),
    (snap("reviews", 1, "state", "not_reviewable"), "open", (2, 1, 0, 1)), (snap("reviews", 1, "rounds", []), "open", (2, 1, 1, 0)),
    (empty, "nothing_drawn", (0, 0, 0, 0))])
def test_only_a_closed_review_with_a_round_for_each_draw_covers_the_quarter(change, state, numbers):
    x = inputs()
    change(x)
    code, report = judge(x)
    assert (code, report["state"], report["problems"]) == (0 if state == "covered" else 1, state, [])
    assert tuple(report["x6"][name] for name in ("drawn", "closed", "open", "not_reviewable")) == numbers


def test_a_draw_that_never_ran_comes_before_a_quarter_without_a_draw():
    x = inputs()
    empty(x)
    x.snapshot["draw"] = {"not_measured": "never_scanned"}
    code, report = judge(x)
    assert (code, report["state"], report["problems"], report["x6"]) == (1, "no_draw", [], {"not_measured": "never_scanned"})


def test_drawing_again_equals_the_draw_of_the_scan():
    seed, base, elevated = PACKAGE.v3.draw_seed, PACKAGE.v3.draw_rate, PACKAGE.v3.x5_rate
    seen = []
    for name in map(v3_fakes.synthetic_id, range(1, 1001)):
        for active in (False, True):
            row = {"draw_value": f"{u64('x6-draw-v1', seed, name):016x}", "x5_active": active}
            seen.append(command.draw_again(row, base, elevated))
            assert seen[-1] == draw_trigger(seed, name, base=base, elevated=elevated, x5_active=active)
    assert set(seen) == {None, "X5", "X6"}


# ---------------------------------------------------------------------------------------------------- the sample file


@pytest.mark.usefixtures("real_packages")
def test_the_committed_sample_is_what_its_inputs_give(capsys):
    assert command.main(["--check"]) == 0
    assert json.loads(capsys.readouterr().out) == {"report": "qcai-x6-audit-sample", "format_version": 1, "problems": []}
    assert list(SAMPLE) == ["report", "format_version", "now_utc", "inputs", "expected"]
    assert SAMPLE["expected"] == {
        "report": "qcai-x6-quarterly-audit", "format_version": 1, "environment": "development", "quarter": "2027-Q1",
        "from_utc": "2027-01-01T00:00:00Z", "until_utc": "2027-04-01T00:00:00Z",
        "snapshot_sha256": "7788b97a500b125caf4e7a525d3d2ee632cec9d96258d1d972cfe26005332755",
        "statement_sha256": "2a10254c2f684a6e73847ee70a8011c7110a3a01f8604eeddfdfd3f60a804735",
        "packages": [SHA], "evidence": "synthetic", "state": "covered", "problems": [], "auditor_role": "reviewer",
        "independence": "UNSTAFFED (D-18)", "reviewer_check": {"kind": "synthetic", "passed": True}, "considered": 6,
        "not_drawn": {"count": 1, "text": "delivered, not drawn (DI-190)"}, "not_deliveries": {"shadow": 1, "other_quarter": 1},
        "non_auditable": {"tutor_turns": 0, "qa_before_ledger": 0, "ledger_disabled": 0, "lost_records": 0, "pending": 0},
        "x6": {"rate": "1/20", "drawn": 2, "share": "2/6", "decisions": {"answer": 1, "abstain": 1}, "closed": 2, "open": 0, "not_reviewable": 0,
               "seqs": [201, 208]},
        "x5": {"drawn": 1, "seqs": [204], "text": "listed apart, not counted as X6; plan L2708 is open"},
        "text": "The draw covers the considered deliveries only.", "promotion_authorized": False}


@pytest.mark.usefixtures("real_packages")
@pytest.mark.parametrize("name,times", [("draw_rate", 2), ("draw_rate", Fraction(1, 20)), ("x5_rate", 4), ("x5_rate", Fraction(1, 20))])
def test_a_new_package_with_other_rates_leaves_the_sample_valid(name, times, monkeypatch, capsys):
    rate = getattr(PACKAGE.v3, name) * times
    newer = dataclasses.replace(PACKAGE, sha256="0" * 64, v3=dataclasses.replace(PACKAGE.v3, draw_seed="another", **{name: rate}))
    monkeypatch.setattr(config_package, "get_config_package", lambda settings=None: newer)
    assert getattr(command.package_facts("development")[0], name) == rate
    assert command.main(["--check"]) == 0


def test_check_and_write_refuse_with_the_fixed_texts(tmp_path, monkeypatch, capsys):
    head = {"report": "qcai-x6-audit-sample", "format_version": 1}
    path = tmp_path / "x6_quarterly_audit_v1.json"
    monkeypatch.setattr(command, "SAMPLE", path)
    source = json.dumps({name: value for name, value in SAMPLE.items() if name != "expected"}).encode()

    def said(mode, data=b""):
        monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(data)))
        return command.main([mode]), json.loads(capsys.readouterr().out)

    assert said("--check") == (2, {**head, "state": "refused", "problems": ["input: sample"]})
    assert said("--write", source) == (0, {**head, "problems": []})
    committed = path.read_bytes()
    assert committed == (ROOT / "docs/evaluation/phase12/x6_quarterly_audit_v1.json").read_bytes() and b"\r" not in committed
    assert said("--check") == (0, {**head, "problems": []})
    assert said("--write", source) == (1, {**head, "state": "refused", "problems": ["refused: x6_quarterly_audit_v1.json exists"]})
    for changed in (committed.replace(b'"drawn": 2', b'"drawn": 3'), committed.replace(b"\n", b"\r\n"), committed.replace(b'"approvers"', b'"approvers" ')):
        path.write_bytes(changed)
        assert said("--check") == (1, {**head, "state": "refused", "problems": ["refused: x6_quarterly_audit_v1.json differs from its sources"]})
        assert path.read_bytes() == changed
    path.unlink()
    assert said("--write", committed) == (2, {**head, "state": "refused", "problems": ["input: sample"]}) and not path.exists()


# -------------------------------------------------------------------------------------------------------- the records


def test_the_tree_of_the_committed_records_is_the_tree_of_git():
    """The working copy can have other line ends; Git's own id does not change with them."""
    listed = subprocess.check_output(["git", "ls-tree", "--name-only", "HEAD:deploy/records"], cwd=ROOT, text=True).split()
    tree = subprocess.check_output(["git", "rev-parse", "HEAD:deploy/records"], cwd=ROOT, text=True).strip()
    folder = command.record_folder(ROOT / "deploy" / "records")
    files = {name: folder[name] for name in listed}
    assert command.records_tree(files) == tree != command.records_tree(dict(list(files.items())[1:]))
    assert command.records_tree(dict(sorted(files.items()))) == command.records_tree(dict(sorted(files.items(), reverse=True))) == tree
    times = command.Times()
    expected = {name: record["recorded_utc"] for name, record in rollback_by_digest.load_records(ROOT / "deploy" / "records")
                if name in files and record.get("kind") != "refused_attempt"}
    assert expected and {name: packet.stamp(when) for name, when in command.releases_of(files, times).items()} == expected


def test_a_records_folder_is_flat_and_readable(tmp_path, monkeypatch):
    (tmp_path / "a.json").write_bytes(b"{}")
    assert command.record_folder(tmp_path) == {"a.json": b"{}"}
    with monkeypatch.context() as linked:        # not every Windows account may make a real link
        linked.setattr(Path, "is_symlink", lambda path: path.name == "a.json")
        with pytest.raises(packet.Unreadable) as refused:
            command.record_folder(tmp_path)
        assert refused.value.place == "records"
    (tmp_path / "folder").mkdir()
    for place in (tmp_path, tmp_path / "absent", tmp_path / "a.json"):
        with pytest.raises(packet.Unreadable) as refused:
            command.record_folder(place)
        assert refused.value.place == "records"


@pytest.mark.parametrize("source,place", [
    ("[]", "records"), ("{", "records"), ('{"kind":"marker","recorded_utc":"2027-01-12T08:00:00Z"}', "records.kind"),
    ('{"recorded_utc":"marker"}', "records.recorded_utc"), ("{}", "records.recorded_utc")])
def test_an_unreadable_record_is_named_without_its_value(source, place):
    with pytest.raises(packet.Unreadable) as refused:
        command.releases_of({RELEASE: source.encode()}, command.Times())
    assert refused.value.place == place
    good = {RELEASE: b'{"recorded_utc":"2027-01-12T08:00:00Z"}', "marker.txt": b"{"}
    assert command.releases_of(good, command.Times()) == {RELEASE: utc("2027-01-12T08:00:00")}


# ---------------------------------------------------------------------------------------------------- hostile input


BAD = [
    (snap("marker", 1), "snapshot"), (lambda x: x.snapshot.pop("draw"), "snapshot.draw"), (snap("report", "marker"), "snapshot.report"),
    (snap("format_version", True), "snapshot.format_version"), (snap("environment", "marker"), "snapshot.environment"),
    (snap("quarter", "2027-Q5"), "snapshot.quarter"), (snap("exported_utc", "2027-04-02T08:00:00+00:00"), "snapshot.exported_utc"),
    (snap("ledger", {"not_measured": "marker"}), "snapshot.ledger.not_measured"), (snap("ledger", "first_seq", 0), "snapshot.ledger.first_seq"),
    (snap("ledger", "last_seq", 200), "snapshot.ledger.last_seq"), (snap("ledger", "before_utc", "2027-02-30T00:00:00Z"), "snapshot.ledger.before_utc"),
    (snap("ledger", "after_utc", 1), "snapshot.ledger.after_utc"), (snap("ledger_check", "status", "marker"), "snapshot.ledger_check.status"),
    (snap("ledger_check", "records", 210.0), "snapshot.ledger_check.records"), (snap("ledger_check", "head_hash", "5" * 63), "snapshot.ledger_check.head_hash"),
    (snap("draw", {"not_measured": "no_records"}), "snapshot.draw.not_measured"), (snap("draw", "rule", "\ud800"), "snapshot.draw.rule"),
    (snap("draw", "packages", [SHA, SHA]), "snapshot.draw.packages"), (snap("draw", "scanned_to_seq", None), "snapshot.draw.scanned_to_seq"),
    (snap("draw", "counts", "x6", -1), "snapshot.draw.counts.x6"), (snap("classes", "shadow", True), "snapshot.classes.shadow"),
    (snap("non_auditable", "pending", "0"), "snapshot.non_auditable.pending"), (snap("non_auditable", []), "snapshot.non_auditable"),
    (snap("deliveries", {}), "snapshot.deliveries"), (snap(*LONE, "response_id", "marker"), "snapshot.deliveries"),
    (snap(*LONE, "seq", 0), "snapshot.deliveries.seq"), (snap(*LONE, "delivered_utc", None), "snapshot.deliveries.delivered_utc"),
    (snap(*LONE, "draw_value", "9C41D2E8F0736A5B"), "snapshot.deliveries.draw_value"), (snap(*LONE, "x5_active", 0), "snapshot.deliveries.x5_active"),
    (snap(*LONE, "drawn", "X1"), "snapshot.deliveries.drawn"), (snap(*LONE, "decision", None), "snapshot.deliveries.decision"),
    (snap("reviews", 0, "seq", "201"), "snapshot.reviews.seq"), (snap("reviews", 0, "state", ["closed"]), "snapshot.reviews.state"),
    (snap("reviews", 0, "rounds", None), "snapshot.reviews.rounds"), (snap("reviews", 1, "rounds", 1, "round", 1), "snapshot.reviews.rounds.round"),
    *((snap(*ROUND, "round", number), "snapshot.reviews.rounds.round") for number in (0, 2, 4, 999)),
    (lambda x: x.snapshot["reviews"][1]["rounds"].pop(0), "snapshot.reviews.rounds.round"), (rounds(4), "snapshot.reviews.rounds.round"),
    (snap(*ROUND, "reviewer", "marker@example.test"), "snapshot.reviews.rounds.reviewer"), (snap(*ROUND, "verdict", "marker"), "snapshot.reviews.rounds"),
    (snap(*ROUND, "adjudicated_utc", ""), "snapshot.reviews.rounds.adjudicated_utc"),
    (stated("report", "qcai-x6-audit-snapshot"), "statement.report"), (stated("environment", None), "statement.environment"),
    (stated("quarter", 1), "statement.quarter"), (stated("stated_utc", "marker"), "statement.stated_utc"),
    (stated("people", 0, "person", "Marker Name"), "statement.people.person"), (stated("people", 0, "role", ""), "statement.people.role"),
    (stated("people", 0, "kind", "marker"), "statement.people.kind"), (stated("people", 0, "name", "marker"), "statement.people"),
    (stated("releases", 0, "record", None), "statement.releases.record"), (stated("releases", 0, "authors", "agent"), "statement.releases.authors"),
    (stated("releases", 0, "approvers", ["agent"]), "statement.releases.approvers"),
]


@pytest.mark.parametrize("number", range(len(BAD)))
def test_a_malformed_field_is_named_and_its_value_is_not(number, tmp_path, monkeypatch, capsys):
    change, place = BAD[number]
    x = inputs()
    change(x)
    code, report = run(monkeypatch, capsys, x, tmp_path)
    assert code == 2 and report == {"report": "qcai-x6-quarterly-audit", "format_version": 1, "environment": "development", "quarter": "2027-Q1",
                                    "state": "refused", "problems": [f"input: {place}"]}


@pytest.mark.usefixtures("real_packages")
@pytest.mark.parametrize("name", ["v11.json", f"v{config_package.FIRST_RETAINED_SCHEMA}.json"])
def test_a_changed_package_is_an_unreadable_input_and_no_variable_chooses_the_package(name, tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_PACKAGE_PATH", "marker.json")
    assert command.package_facts("development")[0] == PACKAGE.v3
    folder = tmp_path / "config_package"
    shutil.copytree(config_package.DEFAULT_PACKAGE_PATH.parent, folder)
    monkeypatch.setattr(config_package, "DEFAULT_PACKAGE_PATH", folder / config_package.DEFAULT_PACKAGE_PATH.name)
    assert command.package_facts("development")[2] == _facts("development")[2]
    changed = json.loads((folder / name).read_bytes())
    changed["v3"]["draw_seed"] = "marker"
    (folder / name).write_text(json.dumps(changed), encoding="utf-8")
    config_package.clear_config_package_cache()
    with pytest.raises(packet.Unreadable) as refused:
        command.package_facts("development")
    assert refused.value.place == "settings"


ARGUMENTS = ["--environment", "development", "--quarter", "2027-Q1", "--statement", "s.json", "--records", "r", "--records-tree", "0" * 40]


@pytest.mark.parametrize("argv", [
    [], ARGUMENTS[2:], ARGUMENTS[:-2], [*ARGUMENTS, "--check"], ["--check", "--write"], ["--check", "--quarter", "2027-Q1"], [*ARGUMENTS, "--quarter", "2027-Q2"],
    [*ARGUMENTS[:2], "--quart", *ARGUMENTS[3:]], ["--environment", "marker", *ARGUMENTS[2:]], [*ARGUMENTS[:3], "2027-Q5", *ARGUMENTS[4:]],
    [*ARGUMENTS[:-1], "marker"], [*ARGUMENTS, "marker"], [*ARGUMENTS, "--marker"], [*ARGUMENTS, "--marker=marker"], ["--check", "marker"], ["--check=marker"],
    ["--write=marker"], ["--help=marker"], ["--check", "--", "marker"]])
def test_wrong_arguments_end_with_code_2_before_any_input(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        command.main(argv)
    said = capsys.readouterr()
    assert stop.value.code == 2 and said.out == "" and "marker" not in said.err
    assert command.arguments(ARGUMENTS).quarter == "2027-Q1"


# ------------------------------------------------------------------------------------------------- a fresh process


def process(argv, folder: Path, *, stdin: bytes = b"", stdout=subprocess.PIPE, program=None, variables=None) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "DATABASE_URL": "sqlite:///:memory:", "TEST_DATABASE_URL": "sqlite:///:memory:", **(variables or {})}
    return subprocess.run([sys.executable, "-B", *(program or [str(SCRIPT)]), *argv], input=stdin, stdout=stdout, stderr=subprocess.PIPE, cwd=folder, env=env, timeout=90)


def on_disk(folder: Path, x) -> list[str]:
    (folder / "records").mkdir()
    for name, value in x.records.items():
        (folder / "records" / name).write_bytes(value.encode())
    (folder / "statement.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(x.statement).encode())
    return ["--environment", "development", "--quarter", "2027-Q1", "--statement", "statement.json", "--records", "records", "--records-tree", x.tree]


def test_hostile_bytes_through_a_real_pipe(tmp_path):
    x = inputs()
    x.statement["stated_utc"] = "9999-01-01T00:00:00Z"
    argv = on_disk(tmp_path, x)
    good = json.dumps(x.snapshot).encode()
    done = process(argv, tmp_path, stdin=b"\xef\xbb\xbf" + good)           # a byte order mark is read, and the real clock runs
    assert (done.returncode, done.stderr) == (1, b"") and json.loads(done.stdout)["problems"] == ["time_in_the_future"]
    name = "\u0101\u4e2d marker"
    hostile = {"an unknown key": json.dumps({**x.snapshot, name: 1}, ensure_ascii=False).encode(), "no JSON": name.encode(), "latin": b'{"\xe9":1}',
               "a key twice": good[:-1] + b',"quarter":"2027-Q1"}', "not a number": good.replace(b'"first_seq": 201', b'"first_seq": NaN'),
               "very deep": b"[" * 200_000, "nothing": b""}
    for case, data in hostile.items():
        done = process(argv, tmp_path, stdin=data)
        assert (done.returncode, done.stderr) == (2, b""), case
        assert json.loads(done.stdout)["problems"] == ["input: snapshot"] and b"marker" not in done.stdout, case


def test_a_closed_output_is_never_exit_0(tmp_path):
    assert process(["--check"], tmp_path).returncode == 0
    reading, writing = os.pipe()
    os.close(reading)
    try:
        done = process(["--check"], tmp_path, stdout=writing)
    finally:
        os.close(writing)
    assert (done.returncode, done.stderr) == (2, b"")


def test_no_setting_of_the_process_changes_or_stops_the_audit(tmp_path):
    """The operator can have the settings of the serving revision, or settings that the application refuses, in the same shell."""
    x = inputs()
    x.snapshot["environment"] = x.statement["environment"] = "production"
    argv = ["--environment", "production", *on_disk(tmp_path, x)[2:]]
    data = json.dumps(x.snapshot).encode()

    def said(**variables):
        done = process(argv, tmp_path, stdin=data, variables=variables)
        return done.returncode, json.loads(done.stdout), done.stderr

    expected = (1, {"report": "qcai-x6-quarterly-audit", "format_version": 1, "environment": "production", "quarter": "2027-Q1", "state": "refused",
                    "problems": ["reviewer_pool_unstaffed"]}, b"")
    assert said() == expected
    names = ("ROLLOUT_CONTROLLER", "ROLLOUT_COHORT", "ROLLOUT_SMOKE", "ROLLOUT_AUDIT", "ROLLOUT_REFRESH")
    assert said(**dict.fromkeys(names, "on")) == expected
    for name in names:
        assert said(**{name: "on"}, ENVIRONMENT="production") == expected, name
    assert said(ENVIRONMENT="production", RATE_LIMIT_STORAGE="memory", GUEST_TOKEN_SECRET="synthetic-marker") == expected
    assert said(ENVIRONMENT="marker", TWO_PASS_TUTOR="marker", ENFORCE_CORPUS_GOVERNANCE="marker", CONFIG_PACKAGE_PATH="marker.json") == expected
    done = process(["--check"], tmp_path, variables={"ENVIRONMENT": "production", "RATE_LIMIT_STORAGE": "memory"})
    assert (done.returncode, done.stderr) == (0, b"")


BROKEN = dedent("""
    import runpy, sys
    class Broken:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "app.core.db":
                raise RuntimeError("synthetic-marker")
    sys.meta_path.insert(0, Broken())
    path = sys.argv.pop(1)
    sys.argv[0] = path
    if sys.argv[1:] == ["import"]:
        sys.path.insert(0, path.rpartition("/")[0])
        try:
            import x6_quarterly_audit
        except RuntimeError:
            raise SystemExit(7)
    runpy.run_path(path, run_name="__main__")
""")


def test_an_application_that_does_not_load_is_an_unreadable_input(tmp_path):
    x = inputs()
    argv, program = on_disk(tmp_path, x), ["-c", BROKEN, SCRIPT.as_posix()]
    sample = {"report": "qcai-x6-audit-sample", "format_version": 1}
    audit = {"report": "qcai-x6-quarterly-audit", "format_version": 1, "environment": "development", "quarter": "2027-Q1"}
    for arguments, head in ((["--check"], sample), (argv, audit)):
        done = process(arguments, tmp_path, stdin=json.dumps(x.snapshot).encode(), program=program)
        assert (done.returncode, done.stderr, done.stdout.count(b"\n")) == (2, b"", 1)
        assert json.loads(done.stdout) == {**head, "state": "refused", "problems": ["input: settings"]}
    assert process(["import"], tmp_path, program=program).returncode == 7        # an importing module still sees the error


PROBE = dedent("""
    import os, runpy, sys
    path, tests, expected = sys.argv[1:4]
    sys.path.insert(0, tests)
    import network_guard
    network_guard.install()
    seen = []
    class CheckBeforeImport:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "app" or fullname.startswith("app."):
                assert os.environ.get("DATABASE_URL") == os.environ.get("TEST_DATABASE_URL") == expected, "database not chosen before the app import"
                seen.append(fullname)
            if fullname == "app.core.db":
                assert sys.modules["app.core.config"].Settings.model_config["env_file"] is None, "a settings file could be read"
    sys.meta_path.insert(0, CheckBeforeImport())
    sys.argv = [path, "--check"]
    try:
        runpy.run_path(path, run_name="__main__")
    except SystemExit as stop:
        assert (stop.code, bool(seen)) == ((2, False) if expected == "refuse" else (0, True)), (stop.code, seen[:3])
    else:
        raise AssertionError("no exit code")
    assert network_guard.take_blocked() == []
""")


@pytest.mark.parametrize("mode", ["unset", "scratch", "test-only", "repository", "test-repository"])
def test_the_program_chooses_its_database_before_the_first_app_import_and_connects_nowhere(tmp_path, mode):
    memory, scratch = "sqlite:///:memory:", f"sqlite:///{(tmp_path / 'scratch.db').as_posix()}"
    (tmp_path / "worktree").mkdir()
    (tmp_path / "worktree" / ".git").write_text("gitdir: fixture\n", encoding="utf-8")
    inside = f"sqlite:///{(tmp_path / 'worktree' / 'data.db').as_posix()}"
    database, test_database, expected = {"unset": (None, None, memory), "scratch": (scratch, None, scratch), "test-only": (None, scratch, scratch),
                                         "repository": (inside, memory, "refuse"), "test-repository": (memory, inside, "refuse")}[mode]
    env = {name: value for name, value in os.environ.items() if name not in ("DATABASE_URL", "TEST_DATABASE_URL")}
    env.update({name: value for name, value in (("DATABASE_URL", database), ("TEST_DATABASE_URL", test_database)) if value})
    env.update(TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path))
    done = subprocess.run([sys.executable, "-B", "-c", PROBE, str(SCRIPT), str(Path(__file__).parent), expected], cwd=tmp_path, env=env, capture_output=True,
                          text=True, timeout=90)
    assert done.returncode == 0, done.stderr[-900:]


def test_the_script_imports_no_process_network_or_loader_module():
    allowed = {"argparse", "collections", "datetime", "hashlib", "pathlib", "re", "sys", "phase12_harness_db", "phase12_packet", "rollback_by_digest", "",
               "app.core", "app.core.config", "app.core.reviewer_access", "app.services.v3.rules"}
    source = SCRIPT.read_text(encoding="utf-8")
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module or "")
    assert found == allowed and "__import__" not in source and "ROLLOUT_" not in source
    assert imported_process_uses(SCRIPT.name, source, path=SCRIPT) == []
