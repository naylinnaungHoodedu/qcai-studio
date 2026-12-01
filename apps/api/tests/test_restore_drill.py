"""scripts/restore_drill.py: the restore drill's tooling (Phase 11 design E21, E25; build plan C12; AC-11-7, Tier L).

counts, compare and verify run on SQLite here and on both PostgreSQL drivers in CI; the Tier L round trip (`local`)
runs on PostgreSQL only, through pg_dump and pg_restore. The tests prove the compare rules (one missing row, one
missing table), the report's format (no URL, credential or row content; the teardown listing and the lifetime
required; `ok` follows from its parts, the order and, for Tier C, the RTO; the times and the two Tier C backups
agree), the Tier C plan (a qcai-db backup restored and timed, a same-moment compare, reachable scratch instances), that no URL reaches a command line, that the only processes the script starts are pg_dump and pg_restore
and that verify runs its three verifiers in this process, and, on PostgreSQL, that the round trip restores equal
counts with the triggers present and the verifiers passing, and counts before anything connects: start-up's retention
pass, run after the count, deletes seeded expired rows, so a count taken after it would differ. Synthetic rows only.
Tier L proves the tooling and the order; it does not evidence AC-11-7 (Tier C, DI-154).
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.core.db import Base, engine as SESSION_ENGINE
from app.core.schema_upgrades import run_schema_upgrades

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "restore_drill.py"
POSTGRES = SESSION_ENGINE.dialect.name == "postgresql"
on_postgres = pytest.mark.skipif(not POSTGRES, reason="the Tier L round trip needs PostgreSQL, pg_dump and pg_restore (CI's api-postgres legs)")


def _load():
    spec = importlib.util.spec_from_file_location("restore_drill", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["restore_drill"] = module
    spec.loader.exec_module(module)
    return module


RD = _load()


def _counts(**tables: int) -> dict:
    counts = {"alembic_version": 1, **tables}
    return {"tables": len(counts), "rows": sum(counts.values()), "alembic_revision": ["20261128_phase11_operations"], "counts": counts}


def _ledger(ok: bool = True) -> dict:
    """The ledger verifier's part of a verify report, as verify() writes it: ok exactly when no problem was found."""
    return {"ok": ok, "records": 0, "last_seq": None, "head_hash": None, "problem_count": 0 if ok else 1}


def _security_log(ok: bool = True) -> dict:
    return {"ok": ok, "events": 3, "last_seq": 3, "head_hash": "a" * 64, "problem_count": 0 if ok else 1}


def _ranking(ok: bool = True) -> dict:
    return {"ok": ok, "mismatch": None if ok else "state", "first_mismatch_seq": None}


def _verified() -> dict:
    """A verify part whose three verifiers passed."""
    return {"ok": True, "ledger": _ledger(), "security_log": _security_log(), "ranking": _ranking()}


def _common() -> dict:
    """The keys every report carries, well formed and passing."""
    return {
        "report": "restore-drill", "format_version": 1, "started_utc": "2026-12-01T10:00:00Z", "finished_utc": "2026-12-01T10:00:12Z",
        "lifetime_s": 12.0, "order": ["restore", "count", "verify", "connect"],
        "source": _counts(security_events=3, rate_limit_counters=5), "target": _counts(security_events=3, rate_limit_counters=5),
        "compare": {"ok": True, "problems": []}, "verify": _verified(),
        "teardown": {"created": ["drill_source_0", "drill_restore_0"], "dropped": ["drill_source_0", "drill_restore_0"], "listing": [],
                     "ok": True}, "ok": True,
    }


def _report() -> dict:
    """A well-formed Tier L report, as local writes it."""
    return {
        **_common(), "tier": "L", "steps": ["source", "dump", "restore", "count", "verify", "connect", "teardown"],
        "client_major": {"pg_dump": 16, "pg_restore": 16}, "server_major": 16,
        "triggers": {"ok": True, "source": 4, "target": 4, "problems": []},
        "connect": {"retention_deleted": {"rate_limit_counters": 3},
                    "changed_after_connect": ["rate_limit_counters: 5 rows in the source, 2 in the target"]},
    }


def _failed_compare() -> dict:
    """The compare of _common()'s source with a target holding four rate-limit counters instead of five (a table the
    verifiers do not read, so verify still matches the target)."""
    return {"ok": False, "problems": ["rate_limit_counters: 5 rows in the source, 4 in the target"]}


def _sqlite_database(tmp_path: Path) -> str:
    """A file database with the application's schema, as start-up builds it."""
    url = f"sqlite:///{(tmp_path / 'drill.db').as_posix()}"
    engine = create_engine(url)
    try:
        Base.metadata.create_all(bind=engine)
        run_schema_upgrades(engine)
    finally:
        engine.dispose()
    return url


class _Recorder:
    """Records every subprocess.run argv; passes through to the real call only when allowed."""

    def __init__(self, real=None):
        self.calls: list[list[str]] = []
        self.real = real

    def __call__(self, argv, *args, **kwargs):
        self.calls.append(list(argv))
        if self.real is None:
            raise AssertionError(f"restore_drill started a process: {argv[:1]}")
        return self.real(argv, *args, **kwargs)


def _forbid_other_process_apis(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("restore_drill used a process API other than subprocess.run")

    for name in ("system", "popen", "execv", "execvp", "execve", "spawnv", "spawnl", "startfile"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, refuse)
    for name in ("Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, refuse)


@pytest.fixture(scope="module")
def tier_l():
    """One Tier L round trip on the session's PostgreSQL server, with every process call recorded. The source also
    holds one ledger record, so the ledger verifier walks a real chain."""
    if not POSTGRES:
        pytest.skip("the Tier L round trip needs PostgreSQL")
    from app.services.ledger import append_ledger_entry
    from tutor_fakes import make_entry

    def seed(factory):
        append_ledger_entry(make_entry(), session_factory=factory, budget_ms=30000)

    recorder = _Recorder(real=subprocess.run)
    original = subprocess.run
    subprocess.run = recorder
    try:
        report = RD.local_round_trip(get_settings().database_url, seed=seed)
    finally:
        subprocess.run = original
    return report, recorder.calls


# --- compare ----------------------------------------------------------------------------------------------------------


def test_compare_detects_one_missing_row():
    source = _counts(security_events=3, rate_limit_counters=5)
    assert RD.compare_counts(source, copy.deepcopy(source)) == []
    target = _counts(security_events=3, rate_limit_counters=4)
    assert RD.compare_counts(source, target) == ["rate_limit_counters: 5 rows in the source, 4 in the target"]
    # The tolerance is package v9's operations.dr.row_count_tolerance, 0: one row is a difference.
    assert RD._tolerance() == 0 and RD.compare_counts(source, target, tolerance=RD._tolerance())


def test_compare_detects_one_missing_table():
    # An empty table missing from the restored copy: no count differs, only the table set.
    source = _counts(security_events=3, gateway_budget_windows=0)
    target = _counts(security_events=3)
    problems = RD.compare_counts(source, target)
    assert len(problems) == 1 and "the table sets differ" in problems[0] and "gateway_budget_windows" in problems[0]
    assert RD.compare_counts(target, source) and "only in the target ['gateway_budget_windows']" in RD.compare_counts(target, source)[0]
    other = _counts(security_events=3)
    other["alembic_revision"] = ["20261123_phase8_learner"]
    assert any("Alembic revision" in problem for problem in RD.compare_counts(target, other))
    assert RD.compare_counts({"counts": {}}, {"counts": {}}) == ["the source holds no table"]


def test_counts_are_exact_per_table_and_read_from_the_schema(tmp_path, monkeypatch):
    url = _sqlite_database(tmp_path)
    engine = create_engine(url)
    try:
        report = RD.count_tables(engine)
    finally:
        engine.dispose()
    # Every table of the schema, none hard-coded: the ORM's tables (this database has no alembic_version).
    assert set(report["counts"]) == set(Base.metadata.tables) and report["tables"] == len(Base.metadata.tables)
    assert all(type(value) is int for value in report["counts"].values()) and report["alembic_revision"] == []
    monkeypatch.setattr(RD, "_AMBIENT_URL", url)
    out = tmp_path / "counts.json"
    assert RD.main(["counts", "--report", str(out)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert set(written) == {"report", "tables", "rows", "alembic_revision", "counts"} and written["counts"] == report["counts"]


# --- the report -------------------------------------------------------------------------------------------------------


def test_report_schema_has_no_url_password_or_row_content():
    assert RD.report_problems(_report()) == []
    planted = {
        "a URL": lambda r: r["verify"].update(note="postgresql+psycopg://postgres:secret@db:5432/qcai"),
        "a password key": lambda r: r["teardown"].update(password="secret"),
        "a host key": lambda r: r.update(host="db.internal"),
        "a URL key": lambda r: r["source"].update(database_url="x"),
        "row content": lambda r: r["target"]["counts"].update(security_events="restore_drill.synthetic"),
        "a libpq password": lambda r: r["compare"]["problems"].append("PGPASSWORD=secret"),
    }
    for name, plant in planted.items():
        report = _report()
        plant(report)
        assert RD.report_problems(report), name
    # The Tier L report itself is checked by the script against this format before it reports ok.
    assert "report_problems" in SCRIPT.read_text(encoding="utf-8").split("def main(", 1)[1]


def test_report_requires_the_teardown_listing_and_lifetime():
    for broken in (
        lambda r: r["teardown"].pop("listing"),
        lambda r: r["teardown"].pop("dropped"),
        lambda r: r.pop("teardown"),
        lambda r: r.pop("lifetime_s"),
        lambda r: r.update(lifetime_s=-1),
        lambda r: r.update(lifetime_s="ten minutes"),
        lambda r: r.update(order=["restore", "connect", "count", "verify"]),
    ):
        report = _report()
        broken(report)
        assert RD.report_problems(report)
    # A Tier C report also needs both backups, the AC-11-7 times and the RTO comparison, with the repoint separate.
    tier_c = {**_common(), "tier": "C", "steps": list(RD.TIER_C_STEPS)}
    problems = RD.report_problems(tier_c)
    assert {problem.removeprefix("missing ") for problem in problems if problem.startswith("missing ")} == set(RD.TIER_C_KEYS)
    # With no within_rto and no backup_verify the drill cannot be ok, so the inherited ok true is one other problem; the
    # other is the inherited Tier L teardown, which names two databases, not Tier C's three scratch instances.
    assert [problem for problem in problems if not problem.startswith("missing ")] == [
        "a Tier C teardown.created names three distinct scratch instances, never qcai-db",
        "ok must be false: true exactly when compare, verify, teardown, backup_verify are ok and the order held, and the restore was within the RTO"]
    # A Tier L report needs its own keys too (local writes them all), and the triggers always count towards its ok.
    for key in RD.TIER_L_KEYS:
        report = _report()
        report.pop(key)
        assert f"missing {key}" in RD.report_problems(report), key
    no_triggers = _report()
    no_triggers.pop("triggers")
    assert any(problem.startswith("ok must be false") for problem in RD.report_problems(no_triggers))


def test_the_teardown_names_what_the_drill_created_and_shows_it_gone():
    # Lead audit 1: a teardown proves its own ok only if it names what the drill created. Without `created`, a report
    # that deleted nothing (dropped empty) or whose deletion of one database silently failed (left out of dropped and
    # still listed) passed with teardown.ok true.
    for make in (_report, _tier_c_report):
        assert RD.report_problems(make()) == [], make.__name__
        nothing_dropped = make()
        nothing_dropped["teardown"].update(dropped=[], listing=[])
        assert any(p.startswith("teardown.ok must be false") for p in RD.report_problems(nothing_dropped)), make.__name__
        one_left = make()
        survivor = one_left["teardown"]["created"][0]
        one_left["teardown"].update(dropped=one_left["teardown"]["created"][1:], listing=[*one_left["teardown"]["listing"], survivor])
        assert any(p.startswith("teardown.ok must be false") for p in RD.report_problems(one_left)), make.__name__
        # The same failures with ok false are honest reports: the teardown and the drill failed.
        honest = make()
        honest["teardown"].update(dropped=[], listing=[], ok=False)
        honest["ok"] = False
        assert RD.report_problems(honest) == [], make.__name__
        for created in (None, [], "drill_source_0", [1, 2]):
            missing = make()
            missing["teardown"]["created"] = created
            assert "teardown.created must list the databases or instances the drill created" in RD.report_problems(missing), created
    # Tier L creates exactly one source and one restore database, by their prefixes.
    wrong_l = _report()
    wrong_l["teardown"].update(created=["drill_source_0", "drill_source_1"], dropped=["drill_source_0", "drill_source_1"])
    assert "a Tier L teardown.created names one drill_source_ and one drill_restore_ database" in RD.report_problems(wrong_l)
    # Tier C creates three distinct scratch instances (clone, compare, scratch) and never deletes production's qcai-db.
    for created in (["drill-clone", "drill-compare"], ["drill-clone", "drill-clone", "drill-scratch"], ["drill-clone", "drill-compare", "qcai-db"]):
        wrong_c = _tier_c_report()
        wrong_c["teardown"].update(created=created, dropped=list(created))
        assert "a Tier C teardown.created names three distinct scratch instances, never qcai-db" in RD.report_problems(wrong_c), created
    production = _tier_c_report()
    production["teardown"]["dropped"] = [*production["teardown"]["dropped"], "qcai-db"]
    assert "a Tier C teardown never drops qcai-db" in RD.report_problems(production)
    # Review 4: a dropped or listing holding an entry that is not a name (None, 0, "") skipped every teardown check, so
    # a teardown that deleted nothing, or that dropped qcai-db and left the clone listed, passed with ok true. Such a
    # teardown is refused, whatever its ok says.
    refused = "the teardown must list what was deleted and the listing read afterwards, by name"
    tier_l_none = _report()
    tier_l_none["teardown"] = {"dropped": [None], "listing": [], "ok": True}
    tier_l_blank = _report()
    tier_l_blank["teardown"].update(dropped=[], listing=[""])
    tier_c_zero = _tier_c_report()
    tier_c_zero["teardown"] = {"created": ["qcai-db"], "dropped": ["qcai-db", 0], "listing": ["drill-clone"], "ok": True}
    for name, report in (("Tier L dropped [None]", tier_l_none), ("Tier L listing ['']", tier_l_blank), ("Tier C dropped qcai-db and 0", tier_c_zero)):
        problems = RD.report_problems(report)
        assert refused in problems, (name, problems)
        assert RD.report_problems({**report, "ok": False}), name


def test_a_report_names_its_format_and_a_tier_l_report_its_matching_clients():
    # Lead audit 1: the report name and format version, and Tier L's client and server majors (CI fix 1), are checked
    # by report_problems, not only by local.
    for key, value in (("report", "restore-drill-compare"), ("format_version", 2), ("format_version", "1")):
        assert f"{key} must be {getattr(RD, 'REPORT_NAME' if key == 'report' else 'FORMAT_VERSION')!r}" in RD.report_problems(
            {**_report(), key: value}), (key, value)
    for client_major, server_major in (({"pg_dump": 17, "pg_restore": 16}, 16), ({"pg_dump": 16}, 16), ({"pg_dump": 16, "pg_restore": 16}, "16"),
                                       ({"pg_dump": 15, "pg_restore": 15}, 15), ("16", 16)):
        report = {**_report(), "client_major": client_major, "server_major": server_major}
        assert "a Tier L report's client_major names pg_dump and pg_restore at the server_major, 16 or later" in RD.report_problems(report), (
            client_major, server_major)


def test_a_report_names_tier_l_or_c_and_a_mislabelled_tier_skips_no_check():
    # report_problems is the only check on a hand-filled Tier C report, so a tier it does not know is refused rather
    # than skipping every Tier C and RTO check.
    over_rto = {**_tier_c_report(), "verified_utc": "2026-12-02T13:46:39Z", "restore_to_verified_s": 99999, "within_rto": False}
    for tier in ("Cloud SQL", "c", "", None, 3):
        problems = RD.report_problems({**over_rto, "tier": tier})
        assert f"tier must be one of ['L', 'C'], not {tier!r}" in problems, tier
    # Relabelled L, the same report lacks Tier L's keys; with every Tier C key removed it is still refused.
    relabelled = {key: value for key, value in over_rto.items() if key not in RD.TIER_C_KEYS}
    assert {f"missing {key}" for key in RD.TIER_L_KEYS} <= set(RD.report_problems({**relabelled, "tier": "L"}))
    assert RD.report_problems({**relabelled, "tier": "Cloud SQL"})
    assert RD.report_problems(_report()) == [] and RD.report_problems(_tier_c_report()) == []


def _tier_c_report() -> dict:
    """A well-formed Tier C report: the compare restore (the frozen clone's backup) counted equal with the clone and
    verified 3 h after it started, inside the package's 4 h RTO, and the qcai-db backup restored, counted and verified
    as the backup-set check, within a drill that ran from 09:55 to 15:00."""
    from app.core.config_package import get_config_package

    rto_s = get_config_package().operations.dr.rto_database_hours * 3600
    return {**_common(), "tier": "C", "started_utc": "2026-12-01T09:55:00Z", "finished_utc": "2026-12-01T15:00:00Z", "lifetime_s": 18300,
            "steps": list(RD.TIER_C_STEPS),
            "teardown": {"created": ["drill-clone", "drill-compare", "drill-scratch"], "dropped": ["drill-compare", "drill-scratch", "drill-clone"],
                         "listing": ["qcai-db"], "ok": True},
            "compare_backup_id": "1800000000123", "restore_started_utc": "2026-12-01T10:00:00Z",
            "verified_utc": "2026-12-01T13:00:00Z", "restore_to_verified_s": 10800, "rto_s": rto_s, "within_rto": True,
            "repoint_s": None, "backup_id": "1800000000000", "backup_target": _counts(security_events=3, rate_limit_counters=4),
            "backup_verify": _verified()}


def test_a_drill_report_s_ok_follows_from_its_parts_its_order_and_for_tier_c_the_rto():
    # drill_report_format.md: ok is true exactly when compare, verify and teardown are ok (and the triggers, when the
    # report has them) and steps ran restore, count and verify before any connect; for Tier C also within the RTO.
    assert RD.report_problems(_report()) == [] and RD.report_problems(_tier_c_report()) == []
    for make in (_report, _tier_c_report):
        tier_part = {
            # Tier L's triggers, Tier C's backup-set check: each failure is stated consistently with its own data.
            _report: ("failed triggers", lambda r: r.update(triggers={"ok": False, "source": 4, "target": 3, "problems": ["the triggers differ"]})),
            _tier_c_report: ("a failed qcai-db backup verifier", lambda r: r.update(backup_verify={**_verified(), "ok": False, "ranking": _ranking(False)})),
        }[make]
        for name, broken in {
            "a failed compare": lambda r: r.update(target=_counts(security_events=3, rate_limit_counters=4), compare=_failed_compare()),
            "a failed verifier": lambda r: r["verify"].update(ok=False, ledger=_ledger(False)),
            "a drill copy left behind": lambda r: r["teardown"].update(ok=False, listing=[r["teardown"]["dropped"][0]]),
            tier_part[0]: tier_part[1],
            "connect before count and verify": lambda r: r.update(steps=["restore", "connect", "count", "verify"]),
            "verify before count": lambda r: r.update(steps=["restore", "verify", "count", "connect"]),
            "no verify step": lambda r: r.update(steps=["restore", "count", "connect"]),
            "steps that are not a list": lambda r: r.update(steps="restore, count, verify"),
        }.items():
            report = copy.deepcopy(make())
            broken(report)
            assert RD.report_problems(report), (make.__name__, name)
            # The same failure reported honestly (ok false) is a valid report of a failed drill, unless the order broke.
            report["ok"] = False
            order_broke = not RD.order_held(report["steps"])
            assert bool(RD.report_problems(report)) == order_broke, (make.__name__, name)
    # The finding's case: every part failed, connect first and 18000 s against a 14400 s RTO, filed as ok.
    tier_c = _tier_c_report()
    failed = {**tier_c, "target": _counts(), "compare": {"ok": False, "problems": ["x"]}, "verify": {**_verified(), "ok": False, "ledger": _ledger(False)},
              "teardown": {"ok": False, "listing": ["drill-clone"], "dropped": ["drill-clone"]},
              "steps": ["connect", "restore", "count", "verify"], "verified_utc": "2026-12-01T15:00:00Z", "restore_to_verified_s": 18000,
              "within_rto": False}
    problems = RD.report_problems(failed)
    assert any(problem.startswith("ok must be false") for problem in problems)
    assert "steps must run restore, count and verify once each, in that order, all before any connect" in problems
    # A Tier C restore past the RTO is not ok, whatever else passed.
    over = {**tier_c, "verified_utc": "2026-12-01T14:00:01Z", "restore_to_verified_s": 14401, "within_rto": False}
    assert any(problem.startswith("ok must be false") for problem in RD.report_problems(over))
    assert RD.report_problems({**over, "ok": False}) == []
    # A report whose ok is false while everything passed misstates the drill too.
    assert any(problem.startswith("ok must be true") for problem in RD.report_problems({**_report(), "ok": False}))
    assert "ok must be true or false" in RD.report_problems({**_report(), "ok": "yes"})


def test_each_part_s_ok_follows_from_the_data_the_report_carries():
    # A hand-filled Tier C report is checked only by report_problems, so a part's own ok is not trusted: compare.ok is
    # recomputed from source and target, verify.ok (and backup_verify.ok) from the three verifiers, teardown.ok from the
    # listing, triggers.ok from its counts, and the qcai-db backup's counts must exist. Each case keeps every ok true.
    for make in (_report, _tier_c_report):
        for name, broken in {
            "counts that differ, compare ok": lambda r: r.update(target=_counts(security_events=3, rate_limit_counters=1)),
            "a table missing from the target, compare ok": lambda r: r.update(target=_counts(security_events=3)),
            "a failed ledger, verify ok": lambda r: r["verify"].update(ledger=_ledger(False)),
            "a failed security log, verify ok": lambda r: r["verify"].update(security_log=_security_log(False)),
            "a failed ranking replay, verify ok": lambda r: r["verify"].update(ranking=_ranking(False)),
            "a verifier not stated, verify ok": lambda r: r["verify"].pop("ranking"),
            "a drill copy still listed, teardown ok": lambda r: r["teardown"].update(listing=[r["teardown"]["dropped"][-1]]),
            "a compare that is not a part": lambda r: r.update(compare=True),
        }.items():
            report = copy.deepcopy(make())
            broken(report)
            assert RD.report_problems(report), (make.__name__, name)
        # compare.ok false while the counts are equal misstates the compare too.
        assert any(problem.startswith("compare.ok must be true") for problem in RD.report_problems(
            {**make(), "compare": {"ok": False, "problems": []}, "ok": False}))
    for name, broken in {
        "differing trigger counts, triggers ok": {"triggers": {"ok": True, "source": 4, "target": 3, "problems": []}},
        "no trigger, triggers ok": {"triggers": {"ok": True, "source": 0, "target": 0, "problems": []}},
    }.items():
        assert any(problem.startswith("triggers.ok must be false") for problem in RD.report_problems({**_report(), **broken})), name
    # Trigger counts not stated: the part's shape is refused before its ok is weighed.
    assert "triggers must state ok, the source and target trigger counts and problems" in RD.report_problems(
        {**_report(), "triggers": {"ok": True, "problems": []}})
    for name, broken in {
        "a qcai-db backup never counted": {"backup_target": {}},
        "a null backup_target": {"backup_target": None},
        "a backup_target with no table": {"backup_target": {**_counts(), "counts": {}}},
        "a failed qcai-db backup ledger, backup_verify ok": {"backup_verify": {**_verified(), "ledger": _ledger(False)}},
        "a backup_verify that is not a verify report": {"backup_verify": True},
    }.items():
        assert RD.report_problems({**_tier_c_report(), **broken}), name
    assert RD.report_problems(_report()) == [] and RD.report_problems(_tier_c_report()) == []


def test_each_verify_part_reads_the_database_its_counts_report_counted():
    # Review 4: nothing tied verify to the target's counts or backup_verify to the backup_target's, so a verify output
    # copied from another instance (production, an earlier drill, the clone) passed beside the restored instance's
    # counts; the fixture itself carried backup_target security_events 4 beside backup_verify events 3.
    assert RD.report_problems(_report()) == [] and RD.report_problems(_tier_c_report()) == []
    for make in (_report, _tier_c_report):
        report = make()
        report["verify"]["ledger"].update(records=999, last_seq=999, head_hash="b" * 64)
        report["verify"]["security_log"]["events"] = 12345
        problems = RD.report_problems(report)
        assert "verify.ledger.records must equal target.counts.response_ledger (0) when the ledger is ok, and never exceed it" in problems
        assert "verify.security_log.events must equal target.counts.security_events (3)" in problems
    mismatched = _tier_c_report()
    mismatched["backup_target"] = _counts(security_events=4, rate_limit_counters=5)
    assert RD.report_problems(mismatched) == ["backup_verify.security_log.events must equal backup_target.counts.security_events (4)"]
    emptied = _tier_c_report()
    emptied["backup_verify"]["security_log"].update(events=0, last_seq=None, head_hash=None)
    assert RD.report_problems(emptied) == ["backup_verify.security_log.events must equal backup_target.counts.security_events (3)"]
    # A ledger with records: equal counts pass; a failed ledger may count fewer records (one past the chain head is a
    # problem it does not count), never more.
    with_ledger = _report()
    with_ledger["source"] = with_ledger["target"] = _counts(security_events=3, rate_limit_counters=5, response_ledger=4)
    with_ledger["verify"]["ledger"].update(records=4, last_seq=4, head_hash="c" * 64)
    assert RD.report_problems(with_ledger) == []
    short = copy.deepcopy(with_ledger)
    short["verify"]["ledger"].update(records=3, last_seq=3)
    assert RD.report_problems(short) == [
        "verify.ledger.records must equal target.counts.response_ledger (4) when the ledger is ok, and never exceed it"]
    short["verify"]["ledger"].update(ok=False, problem_count=1)
    short["verify"]["ok"] = False
    short["ok"] = False
    assert RD.report_problems(short) == []


def test_a_tier_c_report_filled_from_the_documented_steps_is_accepted():
    # Review 4: the format said restore, count and verify appear once each, but a Tier C drill counts the clone first
    # and restores, counts and verifies twice, so a faithful step list was refused. The format names each Tier C step
    # (TIER_C_STEPS), restore, count and verify only for the compare instance's timed restore, in the plan's order.
    doc = (REPO_ROOT / "docs" / "operations" / "dr" / "drill_report_format.md").read_text(encoding="utf-8")
    filling = doc.split("\n## Filling a Tier C report\n", 1)[1].split("\n## ", 1)[0]
    documented = re.findall(r"`(\w+)`", filling.split("`steps` is exactly", 1)[1].split("\n", 1)[0].split(":", 1)[1].split(".", 1)[0])
    assert documented == list(RD.TIER_C_STEPS)
    report = {**_tier_c_report(), "steps": documented}
    assert RD.report_problems(report) == []
    # Each step is one command of the printed plan, in the plan's order.
    plan = RD.tier_c_plan()
    commands = {
        "clone": "gcloud sql instances clone qcai-db ", "clone_count": "python scripts/restore_drill.py counts --report <clone-counts.json>",
        "backup": "gcloud sql backups create --instance <clone-instance> ", "restore": "gcloud sql backups restore <clone-backup-id> ",
        "count": "python scripts/restore_drill.py counts --report <restored-counts.json>",
        "compare": "python scripts/restore_drill.py compare ", "verify": "python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the clone>",
        "backup_restore": "gcloud sql backups restore <qcai-db-backup-id> ", "backup_count": "python scripts/restore_drill.py counts --report <backup-counts.json>",
        "backup_verify": "python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the qcai-db backup>",
        "teardown": "gcloud sql instances delete <compare-instance> ",
    }
    assert list(commands) == list(RD.TIER_C_STEPS)
    indices = [_plan_index(plan, commands[step]) for step in RD.TIER_C_STEPS]
    assert indices == sorted(indices)
    # The review's list, the plan's steps named by what they do rather than by the format's names, is refused, as is
    # a Tier C step list that connects anything.
    generic = ["clone", "count", "backup", "restore", "count", "compare", "verify", "restore", "count", "verify", "teardown"]
    problems = RD.report_problems({**_tier_c_report(), "steps": generic})
    assert f"a Tier C report's steps must be {list(RD.TIER_C_STEPS)}" in problems
    assert RD.report_problems({**_tier_c_report(), "steps": [*RD.TIER_C_STEPS, "connect"], "ok": False}) == [
        f"a Tier C report's steps must be {list(RD.TIER_C_STEPS)}"]


def test_a_drill_report_s_times_and_backups_agree():
    # started_utc <= finished_utc, lifetime_s is their difference, and a Tier C restore and its verification lie inside them.
    for name, broken in {
        "a lifetime the times contradict": {"lifetime_s": 12.0},
        "a finish before the start": {"finished_utc": "2026-12-01T09:00:00Z", "lifetime_s": 0},
        "a start that is not a UTC ISO time": {"started_utc": "this morning"},
        "a restore before the drill started": {"started_utc": "2026-12-01T10:30:00Z", "lifetime_s": 16200},
        "a verification after the drill finished": {"finished_utc": "2026-12-01T12:00:00Z", "lifetime_s": 7500},
        "the same backup on both sides": {"compare_backup_id": "1800000000000"},
        "an empty qcai-db backup id": {"backup_id": ""},
        "a compare backup id that is not a string": {"compare_backup_id": 1800000000123},
        "row content in the restored backup's counts": {"backup_target": {**_counts(), "counts": {"security_events": "x"}}},
    }.items():
        assert RD.report_problems({**_tier_c_report(), **broken}), name
    assert RD.report_problems({**_report(), "lifetime_s": 600}) == ["lifetime_s must equal finished_utc minus started_utc"]
    assert RD.report_problems({**_report(), "lifetime_s": 12.9}) == []


def test_a_tier_c_report_s_rto_fields_must_agree_with_each_other_and_the_package():
    # AC-11-7's measure: rto_s is the package's RTO in seconds, within_rto is restore_to_verified_s <= rto_s, and the
    # measure is the time from the restore's start to the verification.
    assert RD.report_problems(_tier_c_report()) == []
    assert RD.report_problems({**_tier_c_report(), "repoint_s": 900.5}) == []
    # A restore past the RTO is reported as such (within_rto false), and the drill is then not ok.
    over = {**_tier_c_report(), "verified_utc": "2026-12-01T14:00:01Z", "restore_to_verified_s": 14401, "within_rto": False, "ok": False}
    assert RD.report_problems(over) == []
    for name, broken in {
        "a restore past the RTO claimed within it": {"verified_utc": "2026-12-02T13:46:39Z", "restore_to_verified_s": 99999},
        "an RTO that is not the package's": {"rto_s": 1, "within_rto": False},
        "an RTO enlarged to cover a slow restore": {"rto_s": 99999 * 2, "verified_utc": "2026-12-02T13:46:39Z", "restore_to_verified_s": 99999},
        "within_rto false for a restore inside the RTO": {"within_rto": False},
        "within_rto not a bool": {"within_rto": "yes"},
        "a measure that is not a number": {"restore_to_verified_s": "3 hours"},
        "a negative measure": {"restore_to_verified_s": -1},
        "a bool measure": {"restore_to_verified_s": True},
        "a measure the two times contradict": {"restore_to_verified_s": 600},
        "a time that is not a UTC ISO time": {"verified_utc": "after lunch"},
        "an RTO that is not a number": {"rto_s": "4 h"},
        "a repoint duration that is not a number": {"repoint_s": "fast"},
        "a negative repoint duration": {"repoint_s": -5},
    }.items():
        assert RD.report_problems({**_tier_c_report(), **broken}), name
    # The finding's own case: 99999 s against an RTO of 1 s, claimed within it.
    contradiction = {**_tier_c_report(), "verified_utc": "2026-12-02T13:46:39Z", "restore_to_verified_s": 99999, "rto_s": 1, "within_rto": True}
    assert any(problem.startswith("rto_s must be the package's RTO") for problem in RD.report_problems(contradiction))
    assert "within_rto must equal restore_to_verified_s <= rto_s" in RD.report_problems(
        {**_tier_c_report(), "verified_utc": "2026-12-02T13:46:39Z", "restore_to_verified_s": 99999})
    # A Tier L report carries none of these keys and is not held to them.
    assert RD.tier_c_rto_problems(_report()) == []


def test_the_report_format_doc_names_every_report_key():
    doc = (REPO_ROOT / "docs" / "operations" / "dr" / "drill_report_format.md").read_text(encoding="utf-8")
    for key in (*RD.REPORT_KEYS, *RD.TIER_C_KEYS, "client_major", "server_major", "triggers", "connect"):
        assert f"| `{key}` |" in doc, key
    log = (REPO_ROOT / "docs" / "operations" / "dr" / "DRILL_LOG.md").read_text(encoding="utf-8")
    assert "| 2026-10-28 | C (Cloud SQL, Phase 0) | 1793189202039 | 16 of 16 equal, 295 rows equal |" in log
    # A dated record without a path outside the repository.
    assert not re.search(r"[A-Za-z]:[\\/]|/QC_AI_Studio|\.\./", log) and "DI-154" in log


def _checks_table() -> list[tuple[str, str, str]]:
    """The rows of drill_report_format.md's "Checks" table: (keys, check, problem template)."""
    doc = (REPO_ROOT / "docs" / "operations" / "dr" / "drill_report_format.md").read_text(encoding="utf-8")
    section = doc.split("\n## Checks\n", 1)[1].split("\n## ", 1)[0]
    return [(keys, check, problem) for keys, check, problem in re.findall(r"^\| (.+?) \| (.+?) \| `(.+)` \|$", section, flags=re.MULTILINE)
            if keys != "Key"]


def _template(problem: str) -> re.Pattern:
    """A Checks row's problem as a pattern: each <name> stands for the key, part, verifier or value it names."""
    return re.compile(re.sub(r"<\w+>", lambda _match: ".+?", re.escape(problem).replace(r"\<", "<").replace(r"\>", ">")))


def _with(**changes):
    def mutate(report: dict) -> None:
        report.update(copy.deepcopy(changes))
    return mutate


def _within(part: str, **changes):
    def mutate(report: dict) -> None:
        report[part].update(copy.deepcopy(changes))
    return mutate


def _report_check_cases() -> list[tuple[str, object, object, str]]:
    """(the Checks row's problem, the well-formed report it starts from, the one defect it makes, the problem required)."""
    L, C = _report, _tier_c_report
    rto_s = _tier_c_report()["rto_s"]
    cases = [("missing <key>", make, (lambda key: lambda r: r.pop(key))(key), f"missing {key}")
             for make, keys in ((L, (*RD.REPORT_KEYS, *RD.TIER_L_KEYS)), (C, RD.TIER_C_KEYS)) for key in keys]
    for side, make in (("source", L), ("target", L), ("backup_target", C)):
        cases += [
            ("<side> must be a counts report: tables, rows, alembic_revision and counts", make, _with(**{side: {"tables": 1}}),
             f"{side} must be a counts report: tables, rows, alembic_revision and counts"),
            ("<side>.counts holds something other than row counts", make, _with(**{side: {**_counts(security_events=-1)}}),
             f"{side}.counts holds something other than row counts"),
            ("<side>.tables must be the number of tables in <side>.counts", make, _with(**{side: {**_counts(security_events=3), "tables": 9}}),
             f"{side}.tables must be the number of tables in {side}.counts"),
            ("<side>.rows must be the sum of <side>.counts", make, _with(**{side: {**_counts(security_events=3), "rows": 99}}),
             f"{side}.rows must be the sum of {side}.counts"),
            ("<side>.alembic_revision must list one revision id per alembic_version row", make,
             _with(**{side: {**_counts(security_events=3), "alembic_revision": []}}),
             f"{side}.alembic_revision must list one revision id per alembic_version row"),
        ]
    for part, side, make in (("verify", "target", L), ("backup_verify", "backup_target", C)):
        cases += [
            ("<part> must be a verify report", make, _with(**{part: True}), f"{part} must be a verify report"),
            ("<part>.<verifier> must state ok true or false", make, _within(part, ledger={"records": 0}), f"{part}.ledger must state ok true or false"),
            ("<part>.<verifier> must state <fields>", make, _within(part, security_log={"ok": True, "events": 3}),
             f"{part}.security_log must state events, last_seq, head_hash, problem_count"),
            ("<part>.<verifier> must state <fields>", make, _within(part, ranking={"ok": True, "mismatch": None}),
             f"{part}.ranking must state mismatch, first_mismatch_seq"),
            ("<part>.<verifier>.ok must be true exactly when <rule>", make, _within(part, ledger={**_ledger(), "problem_count": 2}),
             f"{part}.ledger.ok must be true exactly when its problem_count is 0"),
            ("<part>.<verifier>.ok must be true exactly when <rule>", make, _within(part, ranking={**_ranking(), "mismatch": "state"}),
             f"{part}.ranking.ok must be true exactly when its mismatch is null"),
            ("<part>.ok must be true exactly when ledger, security_log, ranking are ok", make, _within(part, ok=False),
             f"{part}.ok must be true exactly when ledger, security_log, ranking are ok"),
            ("<part>.<verifier>.last_seq and head_hash must be null exactly when it counted nothing", make,
             _within(part, ledger={**_ledger(), "last_seq": 5}), f"{part}.ledger.last_seq and head_hash must be null exactly when it counted nothing"),
            ("<part>.<verifier>.last_seq and head_hash must be null exactly when it counted nothing", make,
             _within(part, security_log={**_security_log(), "head_hash": None}),
             f"{part}.security_log.last_seq and head_hash must be null exactly when it counted nothing"),
            # Review 4: a verify output of another database (its counts differ from the counts report beside it).
            ("<part>.ledger.records must equal <side>.counts.response_ledger (<rows>) when the ledger is ok, and never exceed it", make,
             _within(part, ledger={**_ledger(), "records": 999, "last_seq": 999, "head_hash": "b" * 64}),
             f"{part}.ledger.records must equal {side}.counts.response_ledger (0) when the ledger is ok, and never exceed it"),
            ("<part>.security_log.events must equal <side>.counts.security_events (<events>)", make,
             _within(part, security_log={**_security_log(), "events": 12345}),
             f"{part}.security_log.events must equal {side}.counts.security_events (3)"),
        ]
    cases += [
        ("report must be 'restore-drill'", L, _with(report="restore-drill-counts"), "report must be 'restore-drill'"),
        ("format_version must be 1", L, _with(format_version=True), "format_version must be 1"),
        ("tier must be one of ['L', 'C'], not <tier>", C, _with(tier="c"), "tier must be one of ['L', 'C'], not 'c'"),
        ("started_utc and finished_utc must be UTC ISO times", L, _with(started_utc="this morning"), "started_utc and finished_utc must be UTC ISO times"),
        ("finished_utc must not be before started_utc", L, _with(finished_utc="2026-12-01T09:00:00Z", lifetime_s=0),
         "finished_utc must not be before started_utc"),
        ("the report must state the drill's lifetime in seconds", L, _with(lifetime_s="12"), "the report must state the drill's lifetime in seconds"),
        ("lifetime_s must equal finished_utc minus started_utc", L, _with(lifetime_s=600), "lifetime_s must equal finished_utc minus started_utc"),
        ("the order must be ['restore', 'count', 'verify', 'connect']", L, _with(order=["restore", "connect", "count", "verify"]),
         "the order must be ['restore', 'count', 'verify', 'connect']"),
        # A verify run again after connect: restore, count and verify appear once each, all before any connect.
        ("steps must run restore, count and verify once each, in that order, all before any connect", L,
         _with(steps=["source", "dump", "restore", "count", "verify", "connect", "verify", "teardown"]),
         "steps must run restore, count and verify once each, in that order, all before any connect"),
        ("a Tier L report's steps must include connect, after verify", L, _with(steps=["source", "dump", "restore", "count", "verify", "teardown"]),
         "a Tier L report's steps must include connect, after verify"),
        ("compare must state ok true or false and its problems as a list", L, _with(compare={"ok": True}),
         "compare must state ok true or false and its problems as a list"),
        ("compare.problems must be the differences between source and target at tolerance <tolerance>", L, _with(compare={"ok": True, "problems": ["x"]}),
         "compare.problems must be the differences between source and target at tolerance 0"),
        ("compare.ok must be <value>: the counts of source and target <state>", L, _with(compare={"ok": False, "problems": []}),
         "compare.ok must be true: the counts of source and target are equal"),
        ("the teardown must list what was deleted and the listing read afterwards, by name", L, lambda r: r["teardown"].pop("listing"),
         "the teardown must list what was deleted and the listing read afterwards, by name"),
        ("the teardown must list what was deleted and the listing read afterwards, by name", L, _within("teardown", dropped=["drill_source_0", None]),
         "the teardown must list what was deleted and the listing read afterwards, by name"),
        ("the teardown must list what was deleted and the listing read afterwards, by name", C, _within("teardown", listing=["qcai-db", 0]),
         "the teardown must list what was deleted and the listing read afterwards, by name"),
        # The steps a Tier C drill runs under the names the format gives them; one left out breaks the order.
        ("a Tier C report's steps must be <steps>", C, _with(steps=[step for step in RD.TIER_C_STEPS if step != "backup"]),
         f"a Tier C report's steps must be {list(RD.TIER_C_STEPS)}"),
        ("teardown.created must list the databases or instances the drill created", L, _within("teardown", created=[]),
         "teardown.created must list the databases or instances the drill created"),
        ("a Tier L teardown.created names one drill_source_ and one drill_restore_ database", L,
         _within("teardown", created=["drill_source_0", "drill_source_1"], dropped=["drill_source_0", "drill_source_1"]),
         "a Tier L teardown.created names one drill_source_ and one drill_restore_ database"),
        ("a Tier C teardown.created names three distinct scratch instances, never qcai-db", C,
         _within("teardown", created=["drill-clone", "drill-compare"], dropped=["drill-clone", "drill-compare"]),
         "a Tier C teardown.created names three distinct scratch instances, never qcai-db"),
        ("a Tier C teardown never drops qcai-db", C, _within("teardown", dropped=["drill-compare", "drill-scratch", "drill-clone", "qcai-db"]),
         "a Tier C teardown never drops qcai-db"),
        ("teardown.ok must be <value>", L, _within("teardown", ok=False), "teardown.ok must be true"),
        ("ok must be true or false", L, _with(ok="yes"), "ok must be true or false"),
        ("ok must be <value>: true exactly when <parts> are ok and the order held", L, _with(ok=False),
         "ok must be true: true exactly when compare, verify, teardown, triggers are ok and the order held"),
        ("a Tier L report's client_major names pg_dump and pg_restore at the server_major, 16 or later", L,
         _with(client_major={"pg_dump": 17, "pg_restore": 16}), "a Tier L report's client_major names pg_dump and pg_restore at the server_major, 16 or later"),
        ("triggers must state ok, the source and target trigger counts and problems", L, _with(triggers={"ok": True, "source": 4, "target": 4}),
         "triggers must state ok, the source and target trigger counts and problems"),
        ("triggers.ok must be false unless the source and target trigger counts are equal and above zero", L,
         _with(triggers={"ok": True, "source": 0, "target": 0, "problems": []}),
         "triggers.ok must be false unless the source and target trigger counts are equal and above zero"),
        ("triggers.ok must be true exactly when triggers.problems is empty", L, _with(triggers={"ok": True, "source": 4, "target": 4, "problems": ["x"]}),
         "triggers.ok must be true exactly when triggers.problems is empty"),
        ("connect must state retention_deleted (rows deleted per table) and changed_after_connect (a list)", L,
         _within("connect", retention_deleted={"rate_limit_counters": -3}),
         "connect must state retention_deleted (rows deleted per table) and changed_after_connect (a list)"),
        ("connect.changed_after_connect must name a difference when the retention pass deleted a row", L, _within("connect", changed_after_connect=[]),
         "connect.changed_after_connect must name a difference when the retention pass deleted a row"),
        ("<key> must name a Cloud SQL backup", C, _with(backup_id=""), "backup_id must name a Cloud SQL backup"),
        ("<key> must name a Cloud SQL backup", C, _with(compare_backup_id=7), "compare_backup_id must name a Cloud SQL backup"),
        ("backup_id (the qcai-db backup) and compare_backup_id (the clone's backup) must differ", C, _with(compare_backup_id="1800000000000"),
         "backup_id (the qcai-db backup) and compare_backup_id (the clone's backup) must differ"),
        ("restore_started_utc and verified_utc must be UTC ISO times", C, _with(restore_started_utc="after breakfast", restore_to_verified_s="3 hours"),
         "restore_started_utc and verified_utc must be UTC ISO times"),
        ("restore_started_utc and verified_utc must lie, in that order, between started_utc and finished_utc", C,
         _with(started_utc="2026-12-01T10:30:00Z", lifetime_s=16200),
         "restore_started_utc and verified_utc must lie, in that order, between started_utc and finished_utc"),
        ("restore_to_verified_s must be a non-negative number of seconds", C, _with(restore_to_verified_s=-1),
         "restore_to_verified_s must be a non-negative number of seconds"),
        ("restore_to_verified_s must equal verified_utc minus restore_started_utc", C, _with(restore_to_verified_s=600),
         "restore_to_verified_s must equal verified_utc minus restore_started_utc"),
        ("rto_s must be the package's RTO, <seconds> s (operations.dr.rto.database_tier_hours x 3600)", C, _with(rto_s=1, within_rto=False, ok=False),
         f"rto_s must be the package's RTO, {rto_s} s (operations.dr.rto.database_tier_hours x 3600)"),
        ("within_rto must be true or false", C, _with(within_rto="yes"), "within_rto must be true or false"),
        ("within_rto must equal restore_to_verified_s <= rto_s", C, _with(within_rto=False, ok=False), "within_rto must equal restore_to_verified_s <= rto_s"),
        ("repoint_s must be null or a non-negative number of seconds", C, _with(repoint_s="fast"), "repoint_s must be null or a non-negative number of seconds"),
        ("backup_target must hold at least one table", C, _with(backup_target={"tables": 0, "rows": 0, "alembic_revision": [], "counts": {}}),
         "backup_target must hold at least one table"),
        ("<path>: a report holds no connection detail or credential", L, _within("source", host="db.internal"),
         "source.host: a report holds no connection detail or credential"),
        ("<path>: a report holds no URL or credential", L, _within("compare", note="postgresql://drill@db/qcai"), "compare.note: a report holds no URL or credential"),
    ]
    return cases


def test_every_check_of_the_report_format_has_a_failing_case():
    # drill_report_format.md's "Checks" table is the whole checker: every problem report_problems can report is a row,
    # and every row has a case here that makes only that defect, on an otherwise well-formed report of its tier, and
    # requires that problem. Removing any check from restore_drill.py removes its problem and fails its case.
    rows = _checks_table()
    templates = {problem for _keys, _check, problem in rows}
    assert len(templates) == len(rows), "each Checks row reports its own problem"
    cases = _report_check_cases()
    assert {template for template, *_rest in cases} == templates
    assert RD.report_problems(_report()) == [] and RD.report_problems(_tier_c_report()) == []
    for template, make, mutate, expected in cases:
        assert _template(template).match(expected), (template, expected)
        report = copy.deepcopy(make())
        mutate(report)
        problems = RD.report_problems(report)
        assert any(problem.startswith(expected) for problem in problems), (template, expected, problems)
    # Every key of the three key tables has a check of its own beyond its presence.
    keyed = " ".join(keys for keys, _check, _problem in rows if not keys.startswith("every key"))
    for key in (*RD.REPORT_KEYS, *RD.TIER_L_KEYS, *RD.TIER_C_KEYS):
        assert f"`{key}`" in keyed, key


# --- no URL on a command line -----------------------------------------------------------------------------------------


def test_database_url_never_on_argv(monkeypatch, capsys):
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    options = [node.args[0].value for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "add_argument" and node.args and isinstance(node.args[0], ast.Constant)]
    assert options and not [option for option in options if "url" in option.lower() or "dsn" in option.lower()]
    recorder = _Recorder()
    monkeypatch.setattr(subprocess, "run", recorder)
    for argv in (["counts", "--report", "postgresql://user:secret@host/db"], ["verify", "sqlite:///drill.db"],
                 ["counts", "--database-url", "postgresql+pg8000://u@h/d"]):
        assert RD.main(argv) == 2
        assert "never goes on the command line" in capsys.readouterr().err
    with pytest.raises(RD.DrillRefused):
        RD.run_pg_tool(["pg_dump", "--dbname=postgresql://user:secret@host/db"], env={})
    assert recorder.calls == []
    # The password goes to the client's environment only.
    from sqlalchemy.engine import make_url

    env = RD.libpq_environment(make_url("postgresql+psycopg://drill:one-time@127.0.0.1:5433/qcai_test?sslmode=require"), "drill_restore_x")
    assert (env["PGHOST"], env["PGPORT"], env["PGUSER"], env["PGPASSWORD"], env["PGDATABASE"], env["PGSSLMODE"]) == (
        "127.0.0.1", "5433", "drill", "one-time", "drill_restore_x", "require")
    assert "DATABASE_URL" not in env


@on_postgres
def test_the_round_trip_puts_no_url_password_or_host_on_any_argv(tier_l):
    report, calls = tier_l
    url = get_settings().database_url
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    secrets = [value for value in (str(parsed.password) if parsed.password else None, parsed.host, url) if value]
    assert calls and all("://" not in part and not any(secret in part for secret in secrets) for call in calls for part in call)
    assert url not in json.dumps(report)


# --- processes --------------------------------------------------------------------------------------------------------


def _process_calls(tree: ast.Module) -> list[tuple[str, str]]:
    """(enclosing function, callee) for every call of a process API in the module."""
    found = []
    for function in [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        for node in ast.walk(function):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id in {"subprocess", "os", "pty"} and node.func.attr not in {"environ", "devnull"}:
                    found.append((function.name, f"{node.func.value.id}.{node.func.attr}"))
    return found


def test_restore_drill_makes_no_process_call_but_pg_dump_and_pg_restore(tmp_path, monkeypatch, capsys, request):
    # The round trip runs first (once per module), before any process API below is patched.
    round_trip = request.getfixturevalue("tier_l") if POSTGRES else None
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imports = {alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    imports |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert "pty" not in imports and "shutil" not in imports
    # One process call site, behind the literal allow-list.
    assert {call for call in _process_calls(tree) if not call[1].startswith("os.environ")} == {("run_pg_tool", "subprocess.run")}
    assert RD.PG_TOOLS == ("pg_dump", "pg_restore")
    for program in ("psql", "createdb", "gcloud", "python", "sh"):
        with pytest.raises(RD.DrillRefused):
            RD.run_pg_tool([program, "--version"], env={})

    # Every mode but local, run with every process API recording or refusing: no process at all.
    recorder = _Recorder()
    monkeypatch.setattr(subprocess, "run", recorder)
    _forbid_other_process_apis(monkeypatch)
    url = _sqlite_database(tmp_path)
    monkeypatch.setattr(RD, "_AMBIENT_URL", url)
    source, target = tmp_path / "source.json", tmp_path / "target.json"
    assert RD.main(["counts", "--report", str(source)]) == 0
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    assert RD.main(["compare", str(source), str(target)]) == 0
    assert RD.main(["verify"]) == 0
    assert RD.main(["plan"]) == 0
    capsys.readouterr()
    assert recorder.calls == []
    if not POSTGRES:
        # On SQLite local is refused before any process starts.
        monkeypatch.setattr(RD, "_AMBIENT_URL", url)
        assert RD.main(["local"]) == 2 and recorder.calls == []
        return
    # On PostgreSQL the round trip's calls: only the two clients (their versions, the dump and the restore).
    _report, calls = round_trip
    assert {call[0] for call in calls} == set(RD.PG_TOOLS)
    assert [call[:2] for call in calls if call[1] == "--version"] == [["pg_dump", "--version"], ["pg_restore", "--version"]]
    dump = next(call for call in calls if call[0] == "pg_dump" and call[1] != "--version")
    restore = next(call for call in calls if call[0] == "pg_restore" and call[1] != "--version")
    assert "--format=custom" in dump and not any(part.startswith("--create") for part in restore)
    assert any(part.startswith("--dbname=drill_restore_") for part in restore)


def test_a_client_whose_major_differs_from_the_server_s_is_refused_before_any_database_is_created(monkeypatch):
    """A newer client's dump or restore is not guaranteed to load into an older server (branch CI run 46343749276: a
    newer runner pg_restore sent SET transaction_timeout to the postgres:16 service). local refuses the pairing first."""
    assert RD.client_server_mismatch({"pg_dump": 16, "pg_restore": 16}, 16) is None
    for majors in ({"pg_dump": 18, "pg_restore": 18}, {"pg_dump": 16, "pg_restore": 17}, {"pg_dump": 17, "pg_restore": 16}):
        text = RD.client_server_mismatch(majors, 16)
        assert text and "major version 16" in text and "://" not in text
    monkeypatch.setattr(RD, "client_major", lambda tool: 18)
    monkeypatch.setattr(RD, "_server_major", lambda engine: 16)

    def no_database(*args, **kwargs):
        raise AssertionError("a database was created or a client ran after a refused version pairing")

    monkeypatch.setattr(RD, "build_source", no_database)
    monkeypatch.setattr(RD, "run_pg_tool", no_database)
    with pytest.raises(RD.DrillRefused, match="must have the server's major version 16"):
        RD.local_round_trip("postgresql+psycopg://drill@127.0.0.1:1/qcai_test")
    # The module docstring's exit codes name this refusal among the exit-2 causes.
    exit_codes = " ".join(RD.__doc__.split("Exit codes:", 1)[1].split())
    assert "a missing or older client, or a client major that differs from the server's" in exit_codes.split("2 usage or a refusal", 1)[1]


def test_verify_calls_the_three_verifiers_in_process(tmp_path, monkeypatch):
    url = _sqlite_database(tmp_path)
    engine = create_engine(url)
    try:
        factory = sessionmaker(bind=engine)
        # Unpatched, on an empty schema: each verifier runs and passes.
        recorder = _Recorder()
        monkeypatch.setattr(subprocess, "run", recorder)
        _forbid_other_process_apis(monkeypatch)
        result = RD.verify(factory)
        assert result["ok"] is True and {"ledger", "security_log", "ranking"} <= set(result)
        assert recorder.calls == []
        calls = []
        real = {name: getattr(RD, name) for name in ("verify_response_ledger", "verify_security_log", "replay_check")}

        def ledger(db, *, expected_head=None):
            calls.append(("ledger", db.get_bind() is engine, expected_head))
            return real["verify_response_ledger"](db, expected_head=expected_head)

        def security(db):
            calls.append(("security_log", db.get_bind() is engine, None))
            return real["verify_security_log"](db)

        def ranking(*, session_factory):
            calls.append(("ranking", session_factory is factory, None))
            return real["replay_check"](session_factory=session_factory)

        monkeypatch.setattr(RD, "verify_response_ledger", ledger)
        monkeypatch.setattr(RD, "verify_security_log", security)
        monkeypatch.setattr(RD, "replay_check", ranking)
        head = (7, "a" * 64)
        result = RD.verify(factory, expected_ledger_head=head)
        assert calls == [("ledger", True, head), ("security_log", True, None), ("ranking", True, None)]
        # The expected head is not in an empty chain: the ledger verifier fails, and so does the drill's verify.
        assert result["ledger"]["ok"] is False and result["ok"] is False
        assert recorder.calls == []
    finally:
        engine.dispose()
    # The script imports the verifiers; it names no worker or script to run.
    source = SCRIPT.read_text(encoding="utf-8")
    assert "from app.services.ledger import parse_head, verify_response_ledger" in source
    assert "from app.services.security_log import verify_security_log" in source and "from app.workers.ranking import replay_check" in source
    assert "python -m" not in source.split('"""', 2)[2].split("def tier_c_plan", 1)[0]


def test_plan_prints_the_tier_c_steps_marked_and_runs_nothing(monkeypatch, capsys):
    recorder = _Recorder()
    monkeypatch.setattr(subprocess, "run", recorder)
    _forbid_other_process_apis(monkeypatch)
    assert RD.main(["plan"]) == 0 and recorder.calls == []
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("gcloud ")]
    assert len(lines) >= 8
    for line in lines:
        verb = line.split("  #", 1)[0].split()[3]
        mark = RD.READ_MARK if verb in ("list", "describe") else RD.WRITE_MARK
        assert line.endswith(mark), line
    runbook = (REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md").read_text(encoding="utf-8")
    for line in lines:
        assert " ".join(line.split()) in " ".join(runbook.split()), line
    # The runbook's Tier C block is the plan, line for line in both directions: no step only one of them has. The plan's
    # python lines add a parenthesised note on where they connect, which the runbook's prose gives instead.
    block = runbook.split("`python scripts/restore_drill.py plan` prints these steps:", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    printed = [" ".join(re.sub(r"\s{3,}\(.*\)$", "", line).split()) for line in RD.tier_c_plan()]
    assert [" ".join(line.split()) for line in block.replace("\r\n", "\n").strip().splitlines()] == printed
    # Each part a Tier C operator fills comes from one file a step of the plan writes (drill_report_format.md).
    doc = " ".join((REPO_ROOT / "docs" / "operations" / "dr" / "drill_report_format.md").read_text(encoding="utf-8").split())
    filling = doc.split("## Filling a Tier C report", 1)[1].split(" ## ", 1)[0]
    for part, written in (("source", "<clone-counts.json>"), ("target", "<restored-counts.json>"), ("compare", "<compare.json>"),
                          ("verify", "<restored-verify.json>"), ("backup_target", "<backup-counts.json>"), ("backup_verify", "<backup-verify.json>")):
        writers = [line for line in RD.tier_c_plan() if f"--report {written}" in line]
        assert len(writers) == 1 and writers[0].startswith("python scripts/restore_drill.py "), (part, writers)
        assert f"`{part}` from `{written}`" in filling, part
    assert "`teardown.listing` is the instance listing the plan's last step reads" in filling
    assert RD.tier_c_plan()[-1].startswith("gcloud sql instances list ")


def _plan_index(plan: list[str], prefix: str) -> int:
    found = [number for number, line in enumerate(plan) if line.startswith(prefix)]
    assert len(found) == 1, (prefix, found)
    return found[0]


def test_the_tier_c_plan_compares_a_frozen_clone_with_a_restore_of_its_own_backup():
    # Both sides of the tolerance-0 compare are one moment: the clone is frozen, the on-demand backup is taken of the
    # clone, and the compare instance restores that backup; both get the drill's one-time password, since counts
    # connects to both. The compare never pairs the clone with the restore of a qcai-db backup, which a clone taken now
    # does not match.
    plan = RD.tier_c_plan()

    def index(prefix: str) -> int:
        return _plan_index(plan, prefix)

    clone = index("gcloud sql instances clone qcai-db <clone-instance> ")
    clone_password = index("gcloud sql users set-password <drill-user> --instance <clone-instance> ")
    backup = index("gcloud sql backups create --instance <clone-instance> ")
    backup_id = index("gcloud sql backups list --instance <clone-instance> ")
    instance = index("gcloud sql instances create <compare-instance> ")
    restore = index("gcloud sql backups restore <clone-backup-id> --restore-instance <compare-instance> --backup-instance <clone-instance> ")
    instance_password = index("gcloud sql users set-password <drill-user> --instance <compare-instance> ")
    clone_counts = index("python scripts/restore_drill.py counts --report <clone-counts.json>")
    restored_counts = index("python scripts/restore_drill.py counts --report <restored-counts.json>")
    compare = index("python scripts/restore_drill.py compare <clone-counts.json> <restored-counts.json>")
    assert clone < clone_password < clone_counts and clone < backup < backup_id < restore and instance < restore < instance_password < restored_counts
    assert max(clone_counts, restored_counts) < compare
    assert "--point-in-time" not in " ".join(plan)
    # The compare's restore is of the clone's backup into its own instance; the qcai-db backup never feeds the compare.
    assert not any("backups restore" in line and "--backup-instance qcai-db" in line and "<compare-instance>" in line for line in plan)
    assert "<backup-counts.json>" not in plan[compare]
    assert not any("backups create" in line and "--instance qcai-db" in line for line in plan)
    # The runbook says why, and its order step 3 never compares a clone taken at recovery time with an earlier backup.
    runbook = (REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md").read_text(encoding="utf-8")
    tiers = runbook.split("## Tier L (CI) and Tier C (Cloud SQL)", 1)[1]
    assert "an on-demand backup is taken of that frozen clone, and the compare instance restores that same backup" in tiers
    assert "same-moment clone" not in runbook
    order = runbook.split("## The order", 1)[1].split("\n## ", 1)[0]
    assert "A clone taken at recovery time is not one moment with an earlier backup, so its counts are never compared with the restore." in order
    assert "possible only when point-in-time recovery is on, which is UNVERIFIED (Q-03)" in order


def test_ac_11_7_is_timed_on_the_one_restore_whose_counts_are_compared_and_verified():
    # Design E21: "restore start to counts-equal-and-verifiers-pass on the restored instance within RTO, against counts
    # from a same-moment clone". The timed restore is the compare restore: restore_started_utc is the restore of the
    # clone's backup, and verified_utc the end of verify on the compare instance, after the compare found the counts
    # equal. The qcai-db backup's restore is never the timed one.
    plan = RD.tier_c_plan()

    def index(prefix: str) -> int:
        return _plan_index(plan, prefix)

    restore = index("gcloud sql backups restore <clone-backup-id> --restore-instance <compare-instance> ")
    restored_counts = index("python scripts/restore_drill.py counts --report <restored-counts.json>")
    compare = index("python scripts/restore_drill.py compare <clone-counts.json> <restored-counts.json>")
    verify = index("python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the clone>")
    assert restore < restored_counts < compare < verify
    assert "the restore's start is restore_started_utc" in plan[restored_counts]
    assert "the compare instance; its end, after the compare passed, is verified_utc" in plan[verify]
    timed = [line for line in plan if "verified_utc" in line or "restore_started_utc" in line]
    assert timed == [plan[restored_counts], plan[verify]]
    assert not any("<scratch-instance>" in line or "<backup-counts.json>" in line for line in timed)
    # The runbook's objective, its Tier C text and the report format name that same restore.
    runbook = " ".join((REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md").read_text(encoding="utf-8").split())
    rto_row = runbook.split("| RTO, database tier |", 1)[1].split(" | ", 1)[0]
    assert "from the restore's start to counts equal and verifiers passing on the restored instance" in rto_row
    assert "one restore: the compare restore of Tier C below, `restore_started_utc` to `verified_utc`" in rto_row
    assert "counts taken" not in runbook
    compare_bullet = runbook.split("- **The same-moment compare (AC-11-7).**", 1)[1].split(" - **", 1)[0]
    assert "The RTO is timed on this restore" in compare_bullet and "run after `compare` found the counts equal" in compare_bullet
    backup_bullet = runbook.split("- **The backup-set check (R-37, Q-03).**", 1)[1].split("Each scratch instance", 1)[0]
    assert "It is not timed" in backup_bullet and "RTO is timed" not in backup_bullet
    doc = (REPO_ROOT / "docs" / "operations" / "dr" / "drill_report_format.md").read_text(encoding="utf-8")
    assert "| `restore_started_utc` | when the restore of `compare_backup_id` started" in doc
    assert "| `verified_utc` | when the compare instance's counts were found equal to the clone's (`compare`) and every verifier passed on it" in doc
    assert "| `backup_id` | the `qcai-db` backup restored into the scratch instance" in doc and "not timed" in doc.split("| `backup_id` |", 1)[1].split("\n", 1)[0]
    # The verdict holds the same restore: a Tier C report is ok only with that compare ok and within the RTO.
    tier_c = _tier_c_report()
    unequal = {**tier_c, "target": _counts(security_events=3, rate_limit_counters=4), "compare": _failed_compare()}
    assert any(problem.startswith("ok must be false") for problem in RD.report_problems(unequal))
    assert RD.report_problems({**unequal, "ok": False}) == []


def test_the_tier_c_plan_checks_a_qcai_db_backup_untimed_on_reachable_scratch_instances():
    # R-37 and Q-03 ("restore tested?"): the drill restores qcai-db's own latest backup, the backup set the instance-loss
    # recovery uses, into a scratch instance, counts it and verifies it; it is not timed (AC-11-7 is the compare restore).
    plan = RD.tier_c_plan()

    def index(prefix: str) -> int:
        return _plan_index(plan, prefix)

    listing = index("gcloud sql backups list --instance qcai-db ")
    scratch = index("gcloud sql instances create <scratch-instance> ")
    restore = index("gcloud sql backups restore <qcai-db-backup-id> --restore-instance <scratch-instance> --backup-instance qcai-db ")
    password = index("gcloud sql users set-password <drill-user> --instance <scratch-instance> ")
    counts = index("python scripts/restore_drill.py counts --report <backup-counts.json>")
    verify = index("python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the qcai-db backup> --report <backup-verify.json>")
    assert listing < restore and scratch < restore < password < counts < verify
    # The restore writes only the scratch instance; every line naming qcai-db as --instance is a read, none sets its password.
    assert plan[restore].endswith(RD.WRITE_MARK)
    assert all(line.endswith(RD.READ_MARK) for line in plan if "--instance qcai-db" in line)
    # Every instance the drill creates is reachable through the Auth Proxy: a public IP and no authorized networks.
    creates = [line for line in plan if line.startswith("gcloud sql instances create ")]
    assert len(creates) == 2 and all("--assign-ip" in line.split() for line in creates)
    assert not any("--no-assign-ip" in line or "--authorized-networks" in line for line in plan)
    # Teardown deletes every instance created or cloned, then lists.
    for name in ("<scratch-instance>", "<compare-instance>", "<clone-instance>"):
        assert index(f"gcloud sql instances delete {name} ") > max(verify, index("python scripts/restore_drill.py compare "))
    assert plan[-1].startswith("gcloud sql instances list ")
    runbook = (REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md").read_text(encoding="utf-8")
    tiers = runbook.split("## Tier L (CI) and Tier C (Cloud SQL)", 1)[1].split("\n## ", 1)[0]
    for needed in ("restores the latest backup of `qcai-db` itself", "It is not timed", "`backup_verify`",
                   "a public IP and no authorized networks", "INFERRED"):
        assert needed in tiers, needed
    # The report format names both backups.
    doc = (REPO_ROOT / "docs" / "operations" / "dr" / "drill_report_format.md").read_text(encoding="utf-8")
    assert "| `backup_id` | the `qcai-db` backup restored" in doc and "| `compare_backup_id` | the on-demand backup of the frozen clone" in doc


# --- Tier L (PostgreSQL) ----------------------------------------------------------------------------------------------


@on_postgres
def test_tier_l_round_trip_counts_equal_triggers_present_verifiers_pass(tier_l):
    report, _calls = tier_l
    assert report["ok"] is True and RD.report_problems(report) == []
    assert report["compare"] == {"ok": True, "problems": []} and report["source"] == report["target"]
    counts = report["target"]["counts"]
    # The table set is the schema's: every ORM table plus alembic_version, stamped at the head.
    assert set(counts) == set(Base.metadata.tables) | {"alembic_version"}
    from app.services.ledger import SCHEMA_REVISION

    assert report["target"]["alembic_revision"] == [SCHEMA_REVISION]
    assert counts["security_events"] == 3 and counts["response_ledger"] == 1 and counts["rate_limit_counters"] == 5
    assert report["triggers"]["ok"] is True and report["triggers"]["target"] == report["triggers"]["source"] > 0
    verified = report["verify"]
    assert verified["ok"] is True and verified["ledger"] == {**verified["ledger"], "ok": True, "records": 1, "problem_count": 0}
    assert verified["security_log"]["ok"] is True and verified["security_log"]["events"] == 3 and verified["ranking"]["ok"] is True
    assert min(report["client_major"].values()) >= RD.MINIMUM_CLIENT_MAJOR and report["server_major"] >= RD.MINIMUM_CLIENT_MAJOR
    assert set(report["client_major"].values()) == {report["server_major"]}
    teardown = report["teardown"]
    assert teardown["ok"] is True and len(teardown["dropped"]) == 2 and not set(teardown["dropped"]) & set(teardown["listing"])
    assert sorted(teardown["created"]) == sorted(teardown["dropped"])
    assert all(name.startswith(("drill_source_", "drill_restore_")) for name in teardown["dropped"])
    assert report["lifetime_s"] >= 0 and report["finished_utc"] >= report["started_utc"]


@on_postgres
def test_counting_after_boot_differs_when_retention_eligible_rows_are_seeded(tier_l):
    report, _calls = tier_l
    steps = report["steps"]
    # Restore, count, verify, then and only then connect.
    assert steps.index("restore") < steps.index("count") < steps.index("verify") < steps.index("connect") < steps.index("teardown")
    # The count taken before connecting equals the source.
    assert report["compare"]["ok"] is True and report["target"]["counts"]["rate_limit_counters"] == 5
    # Connecting (start-up's database step) runs the retention pass, which deletes the three expired windows, so a count
    # taken after it differs from the source.
    assert report["connect"]["retention_deleted"].get("rate_limit_counters") == 3
    assert report["connect"]["changed_after_connect"] == ["rate_limit_counters: 5 rows in the source, 2 in the target"]
