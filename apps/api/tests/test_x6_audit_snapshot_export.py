"""scripts/export_x6_audit_snapshot.py: the read-only snapshot of one UTC quarter for the X6 audit (AC-12-5, PD-261,
DI-406). Every database here is new and synthetic; a real V3 scan makes the draws and real reviews close the items. The
expected snapshot is written out. The database and output rules that both export commands share are in
test_citation_span_export.py."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import io
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, event, insert, select, text, update
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.config_package import DEFAULT_PACKAGE_PATH, canonical_sha256, get_config_package
from app.core.db import Base, engine as suite_engine
from app.core.schema_upgrades import run_schema_upgrades
from app.db_models import (QAInteraction, ResponseLedgerHead, ResponseLedgerRecord, TutorThread, TutorTurn, V3Claim, V3Draw, V3Event,
                           V3GoldLabelRecord, V3QueueItem, V3Scan)
from app.services.erasure import erase_user
from app.services.v3 import metrics, queue
from app.services.v3.draw import draw_trigger, u64
from app.services.v3.scan import scan_until_done
from scripts import export_x6_audit_snapshot as command, read_only_export as shared
from package_history import history_path
from tutor_fakes import make_entry
import v3_fakes

SETTINGS = Settings(_env_file=None, environment="development", v3_queue="shadow", config_package_path=None)
PACKAGE = get_config_package(SETTINGS)
SEED = PACKAGE.v3.draw_seed
A, B = "synthetic-marker-reviewer-a", "synthetic-marker-reviewer-b"
KEYS = {A: "p-" + "a" * 32, B: "p-" + "b" * 32}
LEARNER = "synthetic-marker-learner"
MARKERS = ("marker", "turn-", "shadow-", "thread", "SUPPORTED", "claim-", "span-", "key-0000")
NOW = datetime(2027, 4, 2, 8, 0, 0, 700000, tzinfo=UTC)
RUNBOOK = Path(__file__).resolve().parents[3] / "infra" / "cloudrun" / "deployment.md"

# The key set of every object of the annex's SNAPSHOT.
TOP = ("report", "format_version", "environment", "quarter", "exported_utc", "ledger", "ledger_check", "draw", "classes", "non_auditable",
       "deliveries", "reviews")
PARTS = {
    "ledger": {"first_seq", "last_seq", "before_utc", "after_utc"},
    "ledger_check": {"status", "records", "first_seq", "last_seq", "head_hash"},
    "draw": {"rule", "packages", "scanned_to_seq", "counts"},
    "classes": {"considered", "not_drawn_di190", "shadow", "not_scanned", "other_quarter"},
    "non_auditable": {"tutor_turns", "qa_before_ledger", "ledger_disabled", "lost_records", "pending"},
}
ROWS = {"deliveries": {"seq", "delivered_utc", "draw_value", "x5_active", "drawn", "decision"}, "reviews": {"seq", "state", "rounds"}}


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def response_ids(kind: str, count: int) -> list[str]:
    """Synthetic turn ids whose draw value is below 1/20 (x6), from 1/20 to 1/5 (x5) or above (none)."""
    wanted = {"x6": "X6", "x5": "X5", "none": None}[kind]
    rates = dict(base=PACKAGE.v3.draw_rate, elevated=PACKAGE.v3.x5_rate, x5_active=True)
    found = (name for name in map(v3_fakes.synthetic_id, range(1, 5000)) if draw_trigger(SEED, name, **rates) == wanted)
    return [next(found) for _ in range(count)]


X6, X5, NONE = response_ids("x6", 4), response_ids("x5", 2), response_ids("none", 8)


def u(response_id: str) -> str:
    return hashlib.sha256(f"x6-draw-v1|{SEED}|{response_id}".encode()).hexdigest()[:16]


def entry(response_id: str, decision: str = "answer", *, quotable: bool = True):
    claim, span_id = v3_fakes.quotable_claim() if quotable else ("A marker sentence.", "span-" + "1" * 64)
    return make_entry(response_id, decision=decision, text=claim, span_id=span_id)


def claude(response_id: str):
    plain = entry(response_id)
    return plain.model_copy(update={"versions": plain.versions.model_copy(update={"generator_id": "claude-grounded-v1"})})


def append(factory, when: str, value) -> None:
    v3_fakes.append_all(factory, [value], now=utc(when))


def scan(factory, *, double_review: bool = False) -> None:
    with v3_fakes.double_review_selection(double_review):
        scan_until_done(settings=SETTINGS, package=PACKAGE, session_factory=factory, now=utc("2027-04-01T01:00:00"))


def item_of(db, seq: int) -> str:
    return db.scalar(text("SELECT item_id FROM v3_queue_items WHERE ledger_seq = :seq AND claim_key = ''"), {"seq": seq})


def review(factory, seq: int, user: str, value, when: str, client_key: str) -> None:
    now = utc(when)
    with factory() as db:
        item_id = item_of(db, seq)
        queue.claim_item(db, item_id, user_id=user, now=now, package=PACKAGE)
        queue.adjudicate(db, item_id, v3_fakes.supported_labels(value)(client_key), user_id=user, now=now, package=PACKAGE)


def export(engine, *arguments: str, quarter: str = "2027-Q1", environment: str = "development") -> tuple[int, bytes]:
    out = io.BytesIO()
    code = command.main(["--environment", environment, "--quarter", quarter, *arguments], engine=engine, stdout=out)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(shared, "clock", lambda: NOW)


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"report": "qcai-x6-reviewer-keys", "format_version": 1,
                                "reviewers": [{"account": name, "person": key} for name, key in KEYS.items()]}), encoding="utf-8")
    return str(path)


@pytest.fixture
def database():
    with v3_fakes.fresh_v3_sessions() as (factory, engine):
        yield factory, engine


def fill_quarter(factory) -> str:
    """Ten records over both borders of 2027-Q1: every class, an X5 window over 7 and 8, one closed and one open review.
    Returns the head hash."""
    values = {2: entry(X6[0]), 9: entry(X6[1], "abstain")}
    append(factory, "2026-12-31T23:59:58.900000", entry(NONE[0], "abstain"))
    append(factory, "2027-01-01T00:00:00", values[2])
    append(factory, "2026-12-31T23:59:59.999999", entry(NONE[1]))
    append(factory, "2027-01-04T10:15:07.250000", make_entry(delivery="shadow", shadowed_response_id=X6[0]))
    append(factory, "2027-02-01T09:00:00", claude(NONE[2]))
    append(factory, "2027-02-10T18:00:31.999999", entry(NONE[3], "abstain"))
    append(factory, "2027-02-10T18:02:12", entry(X5[0], "abstain"))
    append(factory, "2027-03-20T07:41:55", entry(NONE[4]))
    append(factory, "2027-03-31T23:59:59.999999", values[9])
    append(factory, "2027-04-01T00:00:00", entry(X6[2]))
    with factory() as db:
        db.execute(insert(V3Event).values(kind="model_change", payload="{}", from_ledger_seq=6, window_deliveries=2, created_at=NOW))
        db.commit()
    scan(factory, double_review=True)
    review(factory, 2, A, values[2], "2027-04-01T09:00:00.900000", "key-0000a")
    review(factory, 2, B, values[2], "2027-04-01T10:00:00", "key-0000b")
    review(factory, 9, B, values[9], "2027-04-01T11:00:00", "key-0000c")
    with factory() as db:
        return db.scalar(text("SELECT record_hash FROM response_ledger WHERE seq = 10"))


@pytest.fixture
def quarter(database):
    factory, engine = database
    return factory, engine, fill_quarter(factory)


def test_the_snapshot_holds_every_value_of_the_quarter(quarter, key_file, capsys):
    _, engine, head = quarter
    code, out = export(engine, "--reviewers", key_file)
    assert code == 0 and capsys.readouterr().err == ""
    assert json.loads(out) == {
        "report": "qcai-x6-audit-snapshot", "format_version": 1, "environment": "development", "quarter": "2027-Q1",
        "exported_utc": "2027-04-02T08:00:00Z",
        "ledger": {"first_seq": 2, "last_seq": 9, "before_utc": "2026-12-31T23:59:58Z", "after_utc": "2027-04-01T00:00:00Z"},
        "ledger_check": {"status": "ok", "records": 10, "first_seq": 1, "last_seq": 10, "head_hash": head},
        "draw": {"rule": "seeded-sha256-bernoulli-v1", "packages": [PACKAGE.sha256], "scanned_to_seq": 10,
                 "counts": {"considered": 5, "x6": 2, "x5": 1}},
        "classes": {"considered": 5, "not_drawn_di190": 1, "shadow": 1, "not_scanned": 0, "other_quarter": 1},
        "non_auditable": {"tutor_turns": 0, "qa_before_ledger": 0, "ledger_disabled": 0, "lost_records": 0, "pending": 0},
        "deliveries": [
            {"seq": 2, "delivered_utc": "2027-01-01T00:00:00Z", "draw_value": u(X6[0]), "x5_active": False, "drawn": "X6", "decision": "answer"},
            {"seq": 6, "delivered_utc": "2027-02-10T18:00:31Z", "draw_value": u(NONE[3]), "x5_active": False, "drawn": None, "decision": "abstain"},
            {"seq": 7, "delivered_utc": "2027-02-10T18:02:12Z", "draw_value": u(X5[0]), "x5_active": True, "drawn": "X5", "decision": "abstain"},
            {"seq": 8, "delivered_utc": "2027-03-20T07:41:55Z", "draw_value": u(NONE[4]), "x5_active": True, "drawn": None, "decision": "answer"},
            {"seq": 9, "delivered_utc": "2027-03-31T23:59:59Z", "draw_value": u(X6[1]), "x5_active": False, "drawn": "X6", "decision": "abstain"}],
        "reviews": [
            {"seq": 2, "state": "closed", "rounds": [{"round": 1, "reviewer": KEYS[A], "adjudicated_utc": "2027-04-01T09:00:00Z"},
                                                     {"round": 2, "reviewer": KEYS[B], "adjudicated_utc": "2027-04-01T10:00:00Z"}]},
            {"seq": 9, "state": "open", "rounds": [{"round": 1, "reviewer": KEYS[B], "adjudicated_utc": "2027-04-01T11:00:00Z"}]}]}


def test_the_key_sets_are_the_annex_s_and_the_bytes_are_the_same_each_time(quarter, key_file, monkeypatch):
    _, engine, _ = quarter
    code, out = export(engine, "--reviewers", key_file)
    snapshot = json.loads(out)
    assert code == 0 and tuple(snapshot) == TOP and out.endswith(b"}\n") and out.count(b"\n") == 1
    assert {name: set(snapshot[name]) for name in PARTS} == PARTS
    assert set(snapshot["draw"]["counts"]) == {"considered", "x6", "x5"}
    for name, keys in ROWS.items():
        assert snapshot[name] and all(set(row) == keys for row in snapshot[name]), name
    assert all(set(row) == {"round", "reviewer", "adjudicated_utc"} for item in snapshot["reviews"] for row in item["rounds"])
    # The batch size decides nothing: each number falls into its class whatever the page it is read in.
    for size in (1, 3):
        monkeypatch.setattr(shared, "BATCH", size)
        assert export(engine, "--reviewers", key_file) == (0, out)


def test_no_account_id_or_text_leaves(quarter, key_file, capsys):
    factory, engine, _ = quarter
    with factory() as db:
        db.execute(insert(TutorThread).values(id="thread-marker", user_id=LEARNER, title="marker title"))
        db.execute(insert(TutorTurn).values(id="turn-marker", thread_id="thread-marker", user_id=LEARNER, resolved_query="marker question",
                                            retrieval_mode="marker", provider="none", model="marker", decision="answer", decision_reason="marker",
                                            citations=[], claims=[], corpus_version="marker", policy_version="marker", created_at=utc("2027-02-01T00:00:00"),
                                            ledger_record_expected=True))
        db.execute(insert(QAInteraction).values(user_id=LEARNER, question="marker question", answer="marker answer", citations=[],
                                                created_at=utc("2027-02-01T00:00:00")))
        db.commit()
    code, out = export(engine, "--reviewers", key_file)
    said = out.decode("ascii") + capsys.readouterr().err
    assert code == 0 and json.loads(out)["non_auditable"]["lost_records"] == 1
    for marker in (*MARKERS, *X6, *X5, *NONE):
        assert marker not in said, marker
    with factory() as db:
        digests = [value for row in db.execute(text("SELECT item_id, response_digest FROM v3_queue_items")) for value in row]
        digests += [value for (value,) in db.execute(text("SELECT reviewer_digest FROM v3_gold_labels"))]
        hashes = [value for (value,) in db.execute(text("SELECT record_hash FROM response_ledger WHERE seq < 10"))]
    assert digests and not [value for value in (*digests, *hashes) if value in said]


def test_a_quarter_without_a_record_has_the_named_gap(quarter):
    _, engine, head = quarter
    code, out = export(engine, quarter="2026-Q3")
    snapshot = json.loads(out)
    assert code == 0 and snapshot["ledger"] == {"not_measured": "no_records"}
    assert snapshot["ledger_check"]["head_hash"] == head and snapshot["ledger_check"]["records"] == 10
    assert snapshot["draw"] == {"rule": "seeded-sha256-bernoulli-v1", "packages": [], "scanned_to_seq": 10, "counts": {"considered": 0, "x6": 0, "x5": 0}}
    assert not any(snapshot["classes"].values()) and snapshot["deliveries"] == snapshot["reviews"] == []


def test_the_border_seconds_belong_to_one_quarter_each(quarter):
    """The first and last microsecond of the quarter, and its two neighbours, which stand in the other quarters."""
    factory, engine, _ = quarter
    before = json.loads(export(engine, quarter="2026-Q4")[1])
    assert before["ledger"] == {"first_seq": 1, "last_seq": 3, "before_utc": None, "after_utc": "2027-01-04T10:15:07Z"}
    assert [row["seq"] for row in before["deliveries"]] == [1, 3] and before["classes"]["other_quarter"] == 1
    assert before["deliveries"][1]["delivered_utc"] == "2026-12-31T23:59:59Z"
    assert command.borders("2026-Q4") == (utc("2026-10-01"), utc("2027-01-01")) and command.borders("2027-Q2") == (utc("2027-04-01"), utc("2027-07-01"))
    assert command.borders("2027-Q3") == (utc("2027-07-01"), utc("2027-10-01"))


def test_a_border_time_stored_without_a_fraction_belongs_to_the_same_quarter(quarter, key_file):
    """The stored text is then equal to the border itself, as a PostgreSQL timestamp is, so < and <= differ."""
    factory, engine, _ = quarter
    before = json.loads(export(engine, "--reviewers", key_file)[1])
    with factory() as db:
        for table, number, when in (("response_ledger", "seq", "created_at"), ("v3_draws", "ledger_seq", "delivered_at")):
            _unguard(db, table)
            for seq, stamp in ((2, "2027-01-01 00:00:00"), (10, "2027-04-01 00:00:00")):
                assert db.execute(text(f"UPDATE {table} SET {when} = :at WHERE {number} = :seq"), {"at": stamp, "seq": seq}).rowcount == 1
        db.commit()
    after = json.loads(export(engine, "--reviewers", key_file)[1])
    assert {**after, "ledger_check": None} == {**before, "ledger_check": None}


def test_the_last_record_has_no_neighbour_and_a_quarter_must_be_over(quarter, monkeypatch, capsys):
    _, engine, _ = quarter
    monkeypatch.setattr(shared, "clock", lambda: utc("2027-06-30T23:59:59.999999"))
    assert export(engine, quarter="2027-Q2") == (1, b"")
    assert capsys.readouterr().err == "refused: quarter_not_over: the quarter has not ended\n"
    monkeypatch.setattr(shared, "clock", lambda: utc("2027-07-01T00:00:00"))
    code, out = export(engine, quarter="2027-Q2")
    assert code == 0 and json.loads(out)["ledger"] == {"first_seq": 10, "last_seq": 10, "before_utc": "2027-03-31T23:59:59Z", "after_utc": None}


def test_a_ledger_without_a_scan_and_a_scan_that_stopped_early(database):
    factory, engine = database
    append(factory, "2027-01-02T00:00:00", entry(X6[0]))
    append(factory, "2027-01-03T00:00:00", claude(NONE[0]))
    snapshot = json.loads(export(engine)[1])
    assert snapshot["draw"] == {"not_measured": "never_scanned"}
    assert snapshot["classes"] == {"considered": 0, "not_drawn_di190": 1, "shadow": 0, "not_scanned": 1, "other_quarter": 0}
    scan(factory)
    append(factory, "2027-01-04T00:00:00", entry(NONE[1]))
    snapshot = json.loads(export(engine)[1])
    assert snapshot["draw"]["scanned_to_seq"] == 2 and snapshot["ledger"]["last_seq"] == 3
    assert snapshot["classes"]["not_scanned"] == 1 and snapshot["classes"]["considered"] == 1


def test_an_empty_ledger_is_refused_and_one_record_is_enough(database, capsys):
    factory, engine = database
    assert export(engine) == (1, b"")
    assert capsys.readouterr().err.startswith("refused: ledger_empty: ")
    append(factory, "2027-01-02T00:00:00", entry(NONE[0]))
    assert export(engine)[0] == 0


@pytest.mark.parametrize("damage", ["DELETE FROM response_ledger_head", "UPDATE response_ledger_head SET seq = 0", "DELETE FROM response_ledger"])
def test_a_ledger_whose_head_and_records_disagree_is_not_called_empty(database, capsys, damage):
    """The check then reaches no record, and says why; only a check without a problem means an unused ledger."""
    factory, engine = database
    append(factory, "2027-01-02T00:00:00", entry(NONE[0]))
    append(factory, "2027-01-03T00:00:00", entry(NONE[1]))
    assert export(engine)[0] == 0
    with factory() as db:
        for table in ("response_ledger", "response_ledger_head"):
            _unguard(db, table)
        assert db.execute(text(damage)).rowcount
        db.commit()
    capsys.readouterr()
    assert export(engine) == (1, b"")
    assert capsys.readouterr().err == f"refused: ledger_not_walkable: {command.REFUSALS['ledger_not_walkable'][1]}\n"


def test_a_head_hash_that_is_no_hash_is_refused(quarter, key_file, capsys):
    factory, engine, _ = quarter
    with factory() as db:
        _unguard(db, "response_ledger")
        db.execute(text("UPDATE response_ledger SET record_hash = 'marker' WHERE seq = 10"))
        db.commit()
    assert export(engine, "--reviewers", key_file) == (1, b"")
    said = capsys.readouterr().err
    assert said.startswith("refused: stored_value_refused: ") and "marker" not in said


def test_a_broken_chain_is_exported_as_broken(quarter, key_file):
    factory, engine, _ = quarter
    with factory() as db:
        db.execute(text("DROP TRIGGER IF EXISTS " + db.scalar(text(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='response_ledger' AND sql LIKE '%BEFORE UPDATE%'"))))
        db.execute(update(ResponseLedgerRecord).where(ResponseLedgerRecord.seq == 6).values(decision="answer"))
        db.commit()
    code, out = export(engine, "--reviewers", key_file)
    assert code == 0 and json.loads(out)["ledger_check"]["status"] == "broken"


def test_an_open_review_whose_span_left_the_build_is_not_reviewable(database):
    factory, engine = database
    append(factory, "2027-01-02T00:00:00", entry(X6[0], quotable=False))
    append(factory, "2027-01-03T00:00:00", entry(X6[1]))
    scan(factory)
    assert json.loads(export(engine)[1])["reviews"] == [{"seq": 1, "state": "not_reviewable", "rounds": []}, {"seq": 2, "state": "open", "rounds": []}]


def governed(enforced: bool, environment: str = "production") -> Settings:
    return Settings(_env_file=None, environment=environment, enforce_corpus_governance=enforced, config_package_path=None)


def test_an_open_review_that_no_reviewer_can_take_is_not_reviewable(database):
    """Three more reasons beside a span that left the build: the authored text of the build, which is not quoted, a
    record that cannot be read, and, in the next test, the governance setting."""
    from app.services.store import get_course_store

    factory, engine = database
    authored = next(record for record in get_course_store().span_registry.records if record.item_kind == "authored")
    append(factory, "2027-01-02T00:00:00", make_entry(X6[0], decision="answer", text=authored.text[:200], span_id=authored.span_id))
    append(factory, "2027-01-03T00:00:00", entry(X6[1]))
    scan(factory)
    states = [row["state"] for row in json.loads(export(engine)[1])["reviews"]]
    assert states == ["not_reviewable", "open"]
    with factory() as db:
        _unguard(db, "response_ledger")
        db.execute(update(ResponseLedgerRecord).where(ResponseLedgerRecord.seq == 2).values(entry='{"x":1}'))
        db.commit()
    assert [row["state"] for row in json.loads(export(engine)[1])["reviews"]] == ["not_reviewable", "not_reviewable"]


def test_the_governance_setting_decides_an_open_review_and_is_needed_outside_development(database, monkeypatch, capsys):
    factory, engine = database
    append(factory, "2027-01-02T00:00:00", entry(X6[0]))
    scan(factory)
    seen = {}
    for environment, enforced in (("development", False), ("development", True), ("production", True)):
        monkeypatch.setattr("app.core.config.get_settings", lambda: governed(enforced, environment))
        code, out = export(engine, environment=environment)
        seen[environment, enforced] = (code, json.loads(out)["reviews"][0]["state"])
    assert seen == {("development", False): (0, "open"), ("development", True): (0, "not_reviewable"), ("production", True): (0, "not_reviewable")}
    assert capsys.readouterr().err == ""
    for environment in ("staging", "preview", "production"):
        monkeypatch.setattr("app.core.config.get_settings", lambda: governed(False, environment))
        assert export(engine, environment=environment) == (2, b"")
        assert capsys.readouterr().err == f"refused: governance_off: {command.REFUSALS['governance_off'][1]}\n"


def test_a_running_lease_is_no_finished_round(database):
    factory, engine = database
    append(factory, "2027-01-02T00:00:00", entry(X6[0]))
    scan(factory)
    with factory() as db:
        queue.claim_item(db, item_of(db, 1), user_id=A, now=utc("2027-04-01T09:00:00"), package=PACKAGE)
        db.commit()
        assert db.execute(select(V3Claim.adjudicated_at)).all() == [(None,)]
    code, out = export(engine)
    assert code == 0 and json.loads(out)["reviews"] == [{"seq": 1, "state": "open", "rounds": []}]


def test_a_claim_item_of_the_same_record_is_not_its_response_item(quarter, key_file):
    """Record 9 has an open response item with one round. Two closed claim items stand before and after it in every order."""
    factory, engine, _ = quarter
    before = export(engine, "--reviewers", key_file)
    with factory() as db:
        row = dict(db.execute(select(V3QueueItem.__table__).where(V3QueueItem.item_id == item_of(db, 9))).mappings().one())
        assert row["closed_at"] is None
        for number, name in enumerate(("0" * len(row["item_id"]), "z" * len(row["item_id"]))):
            db.execute(insert(V3QueueItem.__table__).values(**{**row, "item_id": name, "claim_key": f"claim-{number}", "subject": "claim", "closed_at": NOW}))
        db.commit()
    assert before[0] == 0 and export(engine, "--reviewers", key_file) == before


def test_an_erased_reviewer_is_a_named_gap(quarter, key_file):
    factory, engine, _ = quarter
    with factory() as db:
        erase_user(db, A)
        db.commit()
    rounds = json.loads(export(engine, "--reviewers", key_file)[1])["reviews"][0]["rounds"]
    assert rounds == [{"round": 1, "reviewer": {"not_measured": "erased"}, "adjudicated_utc": "2027-04-01T09:00:00Z"},
                      {"round": 2, "reviewer": KEYS[B], "adjudicated_utc": "2027-04-01T10:00:00Z"}]


def test_a_reviewer_without_a_key_is_refused_without_the_account(quarter, tmp_path, capsys):
    _, engine, _ = quarter
    path = tmp_path / "one.json"
    path.write_text(json.dumps({"report": "qcai-x6-reviewer-keys", "format_version": 1, "reviewers": [{"account": A, "person": KEYS[A]}]}))
    for arguments in ((), ("--reviewers", str(path))):
        assert export(engine, *arguments) == (1, b"")
        said = capsys.readouterr().err
        assert said == "refused: reviewer_without_a_key: a reviewer of the quarter is not in the --reviewers file\n"


@pytest.mark.parametrize("change", [
    lambda value: value.update(extra=1), lambda value: value.pop("format_version"), lambda value: value.update(format_version=True),
    lambda value: value.update(report="qcai-other"), lambda value: value.update(reviewers={}), lambda value: value["reviewers"].append("text"),
    lambda value: value["reviewers"].append(dict(value["reviewers"][0])), lambda value: value["reviewers"][0].update(person="p-" + "A" * 32),
    lambda value: value["reviewers"][0].update(person="Marker Name"), lambda value: value["reviewers"][0].update(name="marker"),
    lambda value: value["reviewers"][0].update(account="")])
def test_a_malformed_key_file_is_refused(quarter, key_file, tmp_path, capsys, change):
    _, engine, _ = quarter
    value = json.loads(open(key_file, encoding="utf-8").read())
    path = tmp_path / "changed.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(value).encode())
    assert export(engine, "--reviewers", str(path))[0] == 0      # a byte order mark is accepted
    capsys.readouterr()
    change(value)
    path.write_text(json.dumps(value), encoding="utf-8")
    assert export(engine, "--reviewers", str(path)) == (2, b"")
    said = capsys.readouterr().err
    assert said.startswith("refused: reviewers_unreadable: ") and "arker" not in said


def test_a_key_file_that_is_absent_repeated_large_or_in_a_checkout_is_refused(quarter, key_file, tmp_path, capsys, monkeypatch):
    _, engine, _ = quarter
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    inside, twice = checkout / "keys.json", tmp_path / "twice.json"
    data = open(key_file, "rb").read()
    inside.write_bytes(data)
    twice.write_bytes(data.replace(b'"format_version": 1', b'"format_version": 1, "format_version": 1'))
    for path in (tmp_path / "absent.json", inside, twice, tmp_path):
        assert export(engine, "--reviewers", str(path)) == (2, b""), path
        assert capsys.readouterr().err.startswith("refused: reviewers_unreadable: ")
    monkeypatch.setattr(command, "MAX_KEY_FILE_BYTES", len(data))
    assert export(engine, "--reviewers", key_file)[0] == 0
    monkeypatch.setattr(command, "MAX_KEY_FILE_BYTES", len(data) - 1)
    assert export(engine, "--reviewers", key_file) == (2, b"")


def _unguard(db, table: str) -> None:
    for name in db.scalars(text("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=:t"), {"t": table}).all():
        db.execute(text(f"DROP TRIGGER {name}"))


@pytest.mark.parametrize("table,change,code", [
    ("v3_draws", lambda: update(V3Draw).where(V3Draw.ledger_seq == 6).values(package_sha256="0" * 64), "draw_not_known"),
    ("v3_draws", lambda: update(V3Draw).where(V3Draw.ledger_seq == 6).values(rule="another-rule"), "draw_not_known"),
    ("v3_draws", lambda: update(V3Draw).where(V3Draw.ledger_seq == 6).values(drawn="X9"), "stored_value_refused"),
    ("response_ledger", lambda: update(ResponseLedgerRecord).where(ResponseLedgerRecord.seq == 6).values(decision="marker"), "stored_value_refused"),
    ("v3_queue_items", lambda: delete(V3QueueItem).where(V3QueueItem.ledger_seq == 9), "x6_without_a_review"),
    ("v3_gold_labels", lambda: delete(V3GoldLabelRecord).where(V3GoldLabelRecord.seq == 3), "review_rounds_disagree"),
])
def test_stored_state_that_cannot_be_exported_is_refused(quarter, key_file, capsys, table, change, code):
    factory, engine, _ = quarter
    assert export(engine, "--reviewers", key_file)[0] == 0
    with factory() as db:
        _unguard(db, table)
        db.execute(text("PRAGMA ignore_check_constraints=ON"))
        db.execute(change())
        db.commit()
    capsys.readouterr()
    assert export(engine, "--reviewers", key_file) == (1, b"")
    assert capsys.readouterr().err == f"refused: {code}: {command.REFUSALS[code][1]}\n"
    # The same damage outside the quarter does not concern it.
    assert export(engine, quarter="2026-Q4")[0] == 0


def test_the_draw_counts_come_from_the_draw_table_alone(quarter, key_file):
    """A drawn delivery that the walk files elsewhere stays visible: the two counts differ."""
    factory, engine, _ = quarter
    with factory() as db:
        _unguard(db, "response_ledger")
        db.execute(update(ResponseLedgerRecord).where(ResponseLedgerRecord.seq == 9).values(delivery="shadow"))
        db.commit()
    snapshot = json.loads(export(engine, "--reviewers", key_file)[1])
    assert snapshot["classes"]["considered"] == 4 and snapshot["draw"]["counts"] == {"considered": 5, "x6": 2, "x5": 1}


def test_the_draw_value_uses_the_seed_of_the_package_that_drew(quarter, key_file, monkeypatch):
    import types

    _, engine, _ = quarter
    monkeypatch.setattr(command, "shipped_draws", lambda: {PACKAGE.sha256: types.SimpleNamespace(draw_seed="another seed")})
    rows = json.loads(export(engine, "--reviewers", key_file)[1])["deliveries"]
    assert rows[0]["draw_value"] == f"{u64('x6-draw-v1', 'another seed', X6[0]):016x}" != u(X6[0])


def test_every_shipped_package_with_a_draw_is_known():
    shipped = command.shipped_draws()
    files = [json.loads(path.read_text(encoding="utf-8")) for path in DEFAULT_PACKAGE_PATH.parent.glob("v*.json")]
    assert set(shipped) == {canonical_sha256(raw) for raw in files if raw.get("v3")} and shipped[PACKAGE.sha256].draw_seed == SEED
    # A retired package is not known, so a quarter with one of its draws is refused (draw_not_known) and never counted.
    retired = json.loads(history_path(6).read_text(encoding="utf-8"))
    assert retired["v3"] and canonical_sha256(retired) not in shipped


# created_at as the application writes it, and as the server default writes it on SQLite: without a fraction.
@pytest.mark.parametrize("form", ["%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"])
def test_the_five_classes_that_no_audit_can_reach_are_counted_for_the_quarter(database, form):
    factory, engine = database
    append(factory, "2027-02-01T00:00:00", entry(NONE[0]))
    with factory() as db:
        db.execute(insert(TutorThread).values(id="thread-1", user_id=LEARNER, title="t"))
        number = 0
        for when in ("2026-12-31T23:59:59", "2027-01-01T00:00:00", "2027-03-31T23:59:59", "2027-04-01T00:00:00"):
            stamp = utc(when).strftime(form)
            for expected in (None, False, True):
                number += 1
                name = f"turn-synthetic-{number}"
                db.execute(insert(TutorTurn).values(id=name, thread_id="thread-1", user_id=LEARNER, resolved_query="q", retrieval_mode="m", provider="none",
                                                    model="m", decision="answer", decision_reason="r", citations=[], claims=[], corpus_version="c",
                                                    policy_version="p", ledger_record_expected=expected))
                db.execute(text("UPDATE tutor_turns SET created_at = :at WHERE id = :id"), {"at": stamp, "id": name})
            row = db.execute(insert(QAInteraction).values(user_id=LEARNER, question="q", answer="a", citations=[])).inserted_primary_key[0]
            db.execute(text("UPDATE qa_interactions SET created_at = :at WHERE id = :id"), {"at": stamp, "id": row})
        db.commit()
    assert json.loads(export(engine)[1])["non_auditable"] == {"tutor_turns": 2, "qa_before_ledger": 1, "ledger_disabled": 2, "lost_records": 2, "pending": 0}


def test_the_five_classes_mean_what_the_v3_metrics_mean(database, monkeypatch):
    """Over a quarter that holds everything the two counts are equal, a turn inside the append horizon included."""
    from app.services.ledger import coverage_horizon_s

    factory, engine = database
    append(factory, "2027-02-01T00:00:00", entry(NONE[0]))
    end = utc("2027-04-01T00:00:00")
    now = end + timedelta(seconds=coverage_horizon_s() - 1)
    monkeypatch.setattr(shared, "clock", lambda: now)
    with factory() as db:
        db.execute(insert(TutorThread).values(id="thread-1", user_id=LEARNER, title="t"))
        for number, (when, expected) in enumerate([(end - timedelta(seconds=1), True), (end - timedelta(seconds=2), True), (utc("2027-01-05"), None),
                                                   (utc("2027-01-06"), False)]):
            db.execute(insert(TutorTurn).values(id=f"turn-{number}", thread_id="thread-1", user_id=LEARNER, resolved_query="q", retrieval_mode="m",
                                                provider="none", model="m", decision="answer", decision_reason="r", citations=[], claims=[],
                                                corpus_version="c", policy_version="p", created_at=when, ledger_record_expected=expected))
        db.execute(insert(QAInteraction).values(user_id=LEARNER, question="q", answer="a", citations=[], created_at=utc("2027-01-07")))
        db.commit()
        expected = metrics.non_auditable(db, now=now)
    assert expected == {"tutor_turns": 1, "qa_before_ledger": 1, "ledger_disabled": 1, "lost_records": 1, "pending": 1}
    assert json.loads(export(engine)[1])["non_auditable"] == expected


@pytest.mark.parametrize("arguments", [
    ["--quarter", "2027-Q1"], ["--environment", "development"], ["--environment", "test", "--quarter", "2027-Q1"],
    ["--environment", "development", "--quarter", "2027-Q5"], ["--environment", "development", "--quarter", "2027-q1"],
    ["--environment", "development", "--quarter", "2027-Q1", "--quarter", "2027-Q2"], ["--env", "development", "--quarter", "2027-Q1"]])
def test_wrong_arguments_exit_2(database, arguments, capsys):
    with pytest.raises(SystemExit) as stopped:
        command.main(arguments, engine=database[1], stdout=io.BytesIO())
    assert stopped.value.code == 2 and capsys.readouterr().out == ""


def test_the_export_leaves_every_table_as_it_was(quarter, key_file):
    factory, engine, _ = quarter

    def content():
        with factory() as db:
            tables = db.scalars(text("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")).all()
            return {name: db.execute(text(f'SELECT * FROM "{name}"')).all() for name in tables}

    before = content()
    assert before["v3_draws"] and before["response_ledger"] and export(engine, "--reviewers", key_file)[0] == 0
    assert content() == before


@pytest.mark.skipif(suite_engine.dialect.name != "postgresql", reason="another session time zone and a second writer need PostgreSQL")
def test_postgresql_gives_the_same_snapshot_in_another_time_zone_and_during_a_commit(quarter, key_file, fresh_database_url, monkeypatch):
    engine = create_engine(fresh_database_url)

    @event.listens_for(engine, "connect")
    def far_from_utc(connection, _):
        cursor = connection.cursor()
        cursor.execute("SET TIME ZONE 'Pacific/Kiritimati'")
        cursor.close()
        connection.commit()

    try:
        Base.metadata.create_all(engine)
        run_schema_upgrades(engine)
        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        head = fill_quarter(factory)
        with engine.connect() as connection:
            assert connection.scalar(text("SHOW TIME ZONE")) == "Pacific/Kiritimati"
        expected = json.loads(export(quarter[1], "--reviewers", key_file)[1])
        expected["ledger_check"]["head_hash"] = head        # each fill makes a shadow record with an id of its own
        real, written = command.ledger_range, []

        def ledger_range(db, start, end):
            append(factory, "2027-03-31T12:00:00", entry(NONE[5]))      # after the chain check, before the walk
            written.append(True)
            return real(db, start, end)

        monkeypatch.setattr(command, "ledger_range", ledger_range)
        code, out = export(engine, "--reviewers", key_file)
        assert code == 0 and written and json.loads(out) == expected
        monkeypatch.setattr(command, "ledger_range", real)
        later = json.loads(export(engine, "--reviewers", key_file)[1])
        assert later["ledger"]["last_seq"] == 11 and later["classes"]["not_scanned"] == 1
    finally:
        engine.dispose()


def test_the_docstring_and_the_runbook_state_what_decides_an_open_review_and_what_finds_a_row():
    said, runbook = " ".join(command.__doc__.split()), RUNBOOK.read_text(encoding="utf-8")
    for part in ("may not be quoted from it, or the ledger record cannot be read", "ENFORCE_CORPUS_GOVERNANCE"):
        assert part in said and part in runbook, part
    for part in ("(`governance_off`)", "the delivery time and the ledger number each let a holder of", "does not read the settings file of the working folder"):
        assert part in runbook, part


def test_the_docstring_names_every_refusal_with_its_exit_code():
    exits = command.__doc__.split("Exit codes: ", 1)[1]
    refused, rest = exits.split("; 2 wrong arguments", 1)
    for code, (exit_code, message) in command.REFUSALS.items():
        assert (code in refused, code in rest) == ((True, False) if exit_code == 1 else (False, True)), code
        assert message
    assert {exit_code for exit_code, _ in command.REFUSALS.values()} == {1, 2}
    assert ResponseLedgerHead.__tablename__ == "response_ledger_head" and V3Scan.__tablename__ == "v3_scans" and V3Claim.__tablename__ == "v3_claims"
