"""scripts/restore_drill.py: the restore drill's tooling (Phase 11 design E21, E25; build plan C12; AC-11-7, Tier L).

counts, compare and verify run on SQLite here and on both PostgreSQL drivers in CI; the Tier L round trip (`local`)
runs on PostgreSQL only, through pg_dump and pg_restore. The tests prove the compare rules (one missing row, one
missing table), the report's format (no URL, credential or row content; the teardown listing and the lifetime
required), that no URL reaches a command line, that the only processes the script starts are pg_dump and pg_restore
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


def _report() -> dict:
    """A well-formed Tier L report, as local writes it."""
    return {
        "report": "restore-drill", "format_version": 1, "tier": "L", "started_utc": "2026-12-01T10:00:00Z", "finished_utc": "2026-12-01T10:00:12Z",
        "lifetime_s": 12.0, "order": ["restore", "count", "verify", "connect"],
        "steps": ["source", "dump", "restore", "count", "verify", "connect", "teardown"],
        "source": _counts(security_events=3, rate_limit_counters=5), "target": _counts(security_events=3, rate_limit_counters=5),
        "compare": {"ok": True, "problems": []}, "verify": {"ok": True, "ledger": {"ok": True, "records": 0}},
        "teardown": {"dropped": ["drill_source_0", "drill_restore_0"], "listing": [], "ok": True}, "ok": True,
    }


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
    # A Tier C report also needs the backup id, the AC-11-7 times and the RTO comparison, with the repoint separate.
    tier_c = {**_report(), "tier": "C"}
    assert {problem.removeprefix("missing ") for problem in RD.report_problems(tier_c)} == set(RD.TIER_C_KEYS)


def _tier_c_report() -> dict:
    """A well-formed Tier C report: a restore verified 3 h after it started, inside the package's 4 h RTO."""
    from app.core.config_package import get_config_package

    rto_s = get_config_package().operations.dr.rto_database_hours * 3600
    return {**_report(), "tier": "C", "backup_id": "1800000000000", "restore_started_utc": "2026-12-01T10:00:00Z",
            "verified_utc": "2026-12-01T13:00:00Z", "restore_to_verified_s": 10800, "rto_s": rto_s, "within_rto": True,
            "repoint_s": None}


def test_a_tier_c_report_s_rto_fields_must_agree_with_each_other_and_the_package():
    # AC-11-7's measure: rto_s is the package's RTO in seconds, within_rto is restore_to_verified_s <= rto_s, and the
    # measure is the time from the restore's start to the verification.
    assert RD.report_problems(_tier_c_report()) == []
    assert RD.report_problems({**_tier_c_report(), "repoint_s": 900.5}) == []
    over = {**_tier_c_report(), "verified_utc": "2026-12-01T14:00:01Z", "restore_to_verified_s": 14401, "within_rto": False}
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


def test_the_tier_c_plan_compares_a_frozen_clone_with_a_restore_of_its_own_backup():
    # Both sides of the tolerance-0 compare are one moment: the clone is frozen, the on-demand backup is taken of the
    # clone, and the scratch instance restores that backup; both instances get the drill's one-time password, since
    # counts connects to both. The restore never takes a backup of the live qcai-db, which a clone taken now does not match.
    plan = RD.tier_c_plan()

    def index(prefix: str) -> int:
        found = [number for number, line in enumerate(plan) if line.startswith(prefix)]
        assert len(found) == 1, (prefix, found)
        return found[0]

    clone = index("gcloud sql instances clone qcai-db <clone-instance> ")
    clone_password = index("gcloud sql users set-password <drill-user> --instance <clone-instance> ")
    backup = index("gcloud sql backups create --instance <clone-instance> ")
    backup_id = index("gcloud sql backups list --instance <clone-instance> ")
    scratch = index("gcloud sql instances create <scratch-instance> ")
    restore = index("gcloud sql backups restore <clone-backup-id> --restore-instance <scratch-instance> --backup-instance <clone-instance> ")
    scratch_password = index("gcloud sql users set-password <drill-user> --instance <scratch-instance> ")
    clone_counts = index("python scripts/restore_drill.py counts --report <clone-counts.json>")
    restored_counts = index("python scripts/restore_drill.py counts --report <restored-counts.json>")
    compare = index("python scripts/restore_drill.py compare <clone-counts.json> <restored-counts.json>")
    assert clone < clone_password < clone_counts and clone < backup < backup_id < restore and scratch < restore < scratch_password < restored_counts
    assert max(clone_counts, restored_counts) < compare
    assert "--point-in-time" not in " ".join(plan)
    assert not any("backups restore" in line and "--backup-instance qcai-db" in line for line in plan)
    assert not any("backups create" in line and "--instance qcai-db" in line for line in plan)
    # The one read of qcai-db (its backups, for Q-03) writes nothing.
    assert all(line.endswith(RD.READ_MARK) for line in plan if "--instance qcai-db" in line)
    # The runbook says why, and its order step 3 never compares a clone taken at recovery time with an earlier backup.
    runbook = (REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md").read_text(encoding="utf-8")
    tiers = runbook.split("## Tier L (CI) and Tier C (Cloud SQL)", 1)[1]
    assert "an on-demand backup is taken of that frozen clone, and the scratch instance restores that same backup" in tiers
    assert "same-moment clone" not in runbook
    order = runbook.split("## The order", 1)[1].split("\n## ", 1)[0]
    assert "A clone taken at recovery time is not one moment with an earlier backup, so its counts are never compared with the restore." in order
    assert "possible only when point-in-time recovery is on, which is UNVERIFIED (Q-03)" in order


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
