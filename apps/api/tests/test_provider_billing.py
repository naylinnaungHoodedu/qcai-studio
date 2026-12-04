"""D-30 financial reconciliation uses the request deadline and preserves the dispatch fence."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.db_models import TutorProviderAttempt as Attempt, TutorProviderAccountingMovement as Movement
from app.db_models import TutorProviderKeyTombstone as Tombstone
from app.services.retention import run_retention_cleanup
from test_provider_attempts import grounded_api

NOW = datetime(2026, 12, 5, 0, 0, 20, tzinfo=UTC)


def test_deadline_plus_48_hours_estimates_once_without_changing_day_or_slot():
    deadline = NOW - timedelta(hours=48)
    start = deadline - timedelta(seconds=40)
    identifier = str(uuid4())
    fingerprint = uuid4().hex + uuid4().hex
    with SessionLocal.begin() as db:
        db.add(Tombstone(key_sha256=fingerprint, expires_at=start + timedelta(days=1)))
        db.add(
            Attempt(
                id=identifier,
                state="uncertain",
                generation=1,
                accounting_day=start.date(),
                reserved_micro_usd=931,
                settlement_state="held",
                slot_state="counted",
                dispatched_at=start,
                deadline_at=deadline,
            )
        )
    with SessionLocal() as db:
        run_retention_cleanup(db, NOW - timedelta(microseconds=1))
        assert db.get(Attempt, identifier).settlement_state == "held"
        for _ in range(2):
            run_retention_cleanup(db, NOW)
        row = db.get(Attempt, identifier)
        assert (row.state, row.settlement_state, row.slot_state) == ("uncertain", "estimated", "counted")
        assert row.accounting_day == start.date() and row.reported_micro_usd is None
        entries = list(db.scalars(select(Movement).where(Movement.attempt_id == identifier)))
        assert [(x.kind, x.micro_usd_delta, x.slot_delta) for x in entries] == [("estimate", 0, 0)]
        assert db.get(Tombstone, fingerprint) is not None


def test_live_route_records_absolute_deadline_including_pre_gateway_elapsed_time(grounded_api, monkeypatch):
    from app.gateway import claude_tutor as ct
    from app.services import provider_attempts as pa
    from test_provider_attempts import QUESTION, submission_key

    client, fake = grounded_api
    started = ct.time.monotonic() - 12
    before = datetime.now(UTC)
    captured = []
    original = pa.Submission.dispatch

    def capture(owner, now):
        result = original(owner, now)
        with SessionLocal() as db:
            captured.append(db.get(Attempt, owner.attempt_id).deadline_at)
        return result

    monkeypatch.setattr(pa.Submission, "dispatch", capture)
    from contextlib import contextmanager

    original_clock = ct.turn_clock

    @contextmanager
    def elapsed(_):
        with original_clock(started):
            yield

    monkeypatch.setattr(ct, "turn_clock", elapsed)
    res = client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": submission_key()})
    assert res.status_code == 200 and len(fake.calls) == 1
    from app.services.ledger import _utc

    assert abs((_utc(captured[0]) - before).total_seconds() - (ct.STREAM_DEADLINE_SECONDS - 12)) < 2


# The dispatch crosses a UTC month boundary. All money stays on its October day.
START = datetime(2026, 10, 31, 23, 59, 50, tzinfo=UTC)
END = START + timedelta(seconds=40)
CHECK = datetime(2026, 11, 8, tzinfo=UTC)
MODEL = "claude-opus-5-5"


def financial_fixture(db):
    from app.gateway.claude_tutor import BUDGET_REGISTRY
    from app.gateway.controls import DatabaseBudget

    budget = DatabaseBudget(BUDGET_REGISTRY, 7_000_000)
    key = "apikey_" + uuid4().hex
    row = Attempt(
        id=str(uuid4()),
        state="uncertain",
        generation=1,
        accounting_day=START.date(),
        reserved_micro_usd=500,
        settlement_state="held",
        slot_state="counted",
        billing_key_id=key,
        dispatched_at=START,
        deadline_at=END,
    )
    db.add(row)
    witness_at = START.replace(hour=15, minute=0, second=5)
    db.add(
        Attempt(
            id=str(uuid4()),
            state="completed",
            generation=1,
            accounting_day=START.date(),
            reserved_micro_usd=100,
            reported_micro_usd=8,
            settlement_state="actual",
            slot_state="counted",
            dispatched_at=witness_at,
            deadline_at=witness_at + timedelta(seconds=40),
            billing_key_id=key,
            measured_usage={
                MODEL: dict(
                    input_tokens=2,
                    output_tokens=0,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=0,
                    requests=1,
                )
            },
        )
    )
    db.flush()
    assert budget.reserve_charge_in(db.connection(), 500, START.date())[0]
    db.add(Movement(attempt_id=row.id, kind="reserve", micro_usd_delta=500, slot_delta=1))
    return row, budget


def evidence(key, tokens=10, requests=1):
    first = START.replace(second=0)
    seek_end = END.replace(second=0) + timedelta(minutes=1)
    query = dict(
        starting_at=first.isoformat(),
        ending_at=seek_end.isoformat(),
        time_bucket_width="1m",
        api_key_ids=[key],
        group_by=["api_key_id", "model"],
    )
    group = dict(model=MODEL, api_key_id=key)
    common = dict(starting_at=first.isoformat(), ending_at=(first + timedelta(minutes=1)).isoformat(), group=group)
    usage = dict(
        uncached_input_tokens=tokens,
        output_tokens=0,
        cache_read_input_tokens=0,
        cache_creation=dict(ephemeral_1h_input_tokens=0, ephemeral_5m_input_tokens=0),
        requests=requests,
    )
    cost = dict(amount=f"{tokens*4/10000:.6f}", list_amount=f"{tokens*4/10000:.6f}", currency="USD", requests=requests)

    def pages(kind, value):
        return [
            dict(
                endpoint="/v1/organizations/analytics/" + kind,
                cursor=None,
                response=dict(
                    has_more=False,
                    next_page=None,
                    data_refreshed_at=CHECK.isoformat(),
                    data=[dict(common, **{kind: value})] if requests else [],
                ),
            )
        ]

    document = dict(
        source="anthropic-organization-admin-analytics",
        query=query,
        usage_pages=pages("usage", usage),
        cost_pages=pages("cost", cost),
    )
    day = first.replace(hour=0, minute=0)
    day_end = day + timedelta(days=1)
    controls = []
    for left, right in ((day, day_end), (day_end, seek_end + timedelta(minutes=1))):
        part = deepcopy(document)
        part["query"].update(starting_at=left.isoformat(), ending_at=right.isoformat())
        for kind, values in (("usage", usage), ("cost", cost)):
            content = part[kind + "_pages"][0]["response"]["data"]
            if left != day:
                content.clear()
                continue
            witness = dict(
                common,
                starting_at=day.replace(hour=15).isoformat(),
                ending_at=day.replace(hour=15, minute=1).isoformat(),
                group=dict(group),
            )
            measured = dict(values, requests=1)
            if kind == "usage":
                measured["uncached_input_tokens"] = 2
            else:
                measured.update(amount="0.000800", list_amount="0.000800")
            content.append(dict(witness, **{kind: measured}))
        controls.append(part)
    document["control_exports"] = controls
    return document


@pytest.mark.parametrize("residual", [0, 7, 200])
def test_owner_analytics_subtracts_measured_peers_posts_once_on_original_day(residual):
    from app.services import provider_billing as billing

    with SessionLocal.begin() as db:
        row, budget = financial_fixture(db)
        peer = Attempt(
            id=str(uuid4()),
            state="completed",
            generation=1,
            accounting_day=START.date(),
            reserved_micro_usd=200,
            reported_micro_usd=12,
            settlement_state="actual",
            slot_state="counted",
            dispatched_at=START,
            deadline_at=END,
            billing_key_id=row.billing_key_id,
            measured_usage={
                MODEL: dict(
                    input_tokens=3,
                    output_tokens=0,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=0,
                    requests=1,
                )
            },
        )
        db.add(peer)
        db.flush()
        billing.estimate_due(db, CHECK)
        old_spend = budget._spent(db.connection(), START.date().isoformat())[0]
        data = evidence(row.billing_key_id, 3 + residual, 1 + (residual > 0))
        for _ in range(2):
            assert billing.adjust_from_analytics(db, row.id, data, CHECK, budget) == residual * 4
        assert budget._spent(db.connection(), START.date().isoformat())[0] == old_spend - 500 + residual * 4
        assert budget._spent(db.connection(), CHECK.date().isoformat())[0] == 0
        assert row.slot_state == "counted" and row.settlement_state == "adjusted"
        entries = db.scalars(select(Movement).where(Movement.attempt_id == row.id, Movement.kind == "adjust")).all()
        assert len(entries) == 1 and entries[0].slot_delta == 0 and len(entries[0].evidence_sha256) == 64
        with pytest.raises(billing.EvidenceError, match="already"):
            billing.adjust_from_analytics(db, row.id, evidence(row.billing_key_id, 22), CHECK, budget)


@pytest.mark.parametrize(
    "fault",
    [
        "overlap",
        "partial-peer",
        "wrong-key",
        "multiple-keys",
        "wrong-usage-row-key",
        "wrong-cost-row-key",
        "wrong-model",
        "incomplete-page",
        "stale",
        "logs",
        "invoice",
        "excess-requests",
        "malformed-empty",
        "wrong-endpoint",
    ],
)
def test_unattributable_or_invoiced_evidence_keeps_estimate(fault):
    from app.services import provider_billing as billing
    from app.db_models import TutorProviderInvoiceMonth as Invoice

    # Use an isolated transaction for the final-invoice marker shared by this month's attempts.
    with SessionLocal() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        data = evidence(row.billing_key_id)
        if fault in {"overlap", "partial-peer"}:
            other = Attempt(
                id=str(uuid4()),
                state="uncertain",
                generation=1,
                accounting_day=START.date(),
                reserved_micro_usd=200,
                settlement_state="estimated",
                slot_state="counted",
                dispatched_at=START,
                deadline_at=END,
                billing_key_id=row.billing_key_id,
            )
            if fault == "partial-peer":
                other.settlement_state = "actual"
                other.dispatched_at = START - timedelta(minutes=1)
            db.add(other)
            db.flush()
        elif fault == "invoice":
            billing.close_invoice(db, START.strftime("%Y-%m"), CHECK)
            assert db.get(Invoice, START.strftime("%Y-%m")).final_at is not None
        elif fault == "wrong-key":
            data["query"]["api_key_ids"] = ["apikey_other"]
        elif fault == "multiple-keys":
            data["query"]["api_key_ids"].append("apikey_other")
        elif fault in {"wrong-usage-row-key", "wrong-cost-row-key"}:
            report = "usage_pages" if fault == "wrong-usage-row-key" else "cost_pages"
            entry = data[report][0]["response"]["data"][0]
            entry["group"] = {**entry["group"], "api_key_id": "apikey_other"}
        elif fault == "wrong-model":
            data["cost_pages"][0]["response"]["data"][0]["group"]["model"] = "other-model"
        elif fault == "incomplete-page":
            data["usage_pages"][0]["response"].update(has_more=True, next_page="next")
        elif fault == "stale":
            data["usage_pages"][0]["response"]["data_refreshed_at"] = END.isoformat()
        elif fault == "logs":
            data = {"source": "application-log", "observed_cost": 5}
        elif fault == "excess-requests":
            data = evidence(row.billing_key_id, 20, 2)
        elif fault == "malformed-empty":
            for kind in ("usage_pages", "cost_pages"):
                data[kind][0]["response"]["data"] = {}
        elif fault == "wrong-endpoint":
            data["cost_pages"][0]["endpoint"] = "/v1/organizations/analytics/usage"
        with pytest.raises((billing.EvidenceError, ValueError)):
            billing.adjust_from_analytics(db, row.id, data, CHECK, budget)
        assert db.get(Movement, (row.id, "adjust")) is None
        db.refresh(row)
        assert row.settlement_state == "estimated" and row.slot_state == "counted"


def test_adjust_cli_requires_the_attempts_original_invoice_month(tmp_path, capsys):
    import json
    from app.services import provider_billing as billing
    from app.workers import provider_billing as worker

    with SessionLocal.begin() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        attempt = row.id
        data = evidence(row.billing_key_id, 200, 1)
    path = tmp_path / "synthetic-owner-export.json"
    path.write_text(json.dumps(data), encoding="utf8")
    args = ["adjust", "--attempt", attempt, "--evidence", str(path)]
    flag = "--owner-verified-export-and-open-invoice"
    for supplied in ([], [flag], [flag, "2026-11"]):
        with pytest.raises(SystemExit) as stopped:
            worker.main([*args, *supplied])
        assert stopped.value.code == 2 and "2026-10" in capsys.readouterr().err
        with SessionLocal() as db:
            assert db.get(Movement, (attempt, "adjust")) is None
    assert worker.main([*args, flag, "2026-10"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"original_month": "2026-10", "posted_micro_usd": 800}
    assert "2026-10" in captured.err


def test_linked_replays_have_specific_expiry_and_legacy_guest_aging():
    from app.services.erasure import guest_retention_age_columns
    from app.services.retention import retention_classes

    policy = retention_classes()["tutor_turn_idempotency"]
    assert "linked-key-expiry" in policy
    for privacy in (False, True):
        assert guest_retention_age_columns(privacy)["tutor_turn_idempotency"] == "created_at"


@pytest.mark.parametrize("already_estimated", [False, True])
def test_recovered_own_response_settles_instead_of_correcting(already_estimated):
    from app.services import provider_billing as billing
    from test_claude_tutor import final_message

    with SessionLocal.begin() as db:
        row, budget = financial_fixture(db)
        if already_estimated:
            billing.estimate_due(db, CHECK)
        message = final_message()
        assert billing.recover_response(db, row.id, 1, message, MODEL, budget)
        assert not billing.recover_response(db, row.id, 1, message, MODEL, budget)
        assert db.get(Movement, (row.id, "settle")) is not None
        assert db.get(Movement, (row.id, "adjust")) is None
        assert row.state == "publication_blocked" and row.slot_state == "counted" and row.settlement_state == "actual"


def test_recovered_late_http_reply_settles_and_keeps_answer_unpublished(grounded_api, monkeypatch):
    import threading
    from app.gateway import claude_tutor as ct
    from test_provider_attempts import QUESTION, attempt_record, submission_key

    client, provider = grounded_api
    entered, release = threading.Event(), threading.Event()
    workers = []
    stream = provider.beta.messages.stream

    def delayed_stream(**kwargs):
        result = stream(**kwargs)
        final = result.get_final_message

        def delayed_final():
            workers.append(threading.current_thread())
            entered.set()
            assert release.wait(15)
            return final()

        result.get_final_message = delayed_final
        return result

    def waiter(done, timeout):
        assert entered.wait(8)

    monkeypatch.setattr(provider.beta.messages, "stream", delayed_stream)
    monkeypatch.setattr(ct, "_wait", waiter)
    key = submission_key()
    headers = {"Idempotency-Key": key}
    try:
        first = client.post("/assistant/chat", json={"message": QUESTION}, headers=headers)
        assert first.status_code == 503 and attempt_record(key)[1][:3] == ("uncertain", "held", "counted")
    finally:
        release.set()
        for worker in workers:
            worker.join(10)
    assert workers and not workers[0].is_alive()
    retry = client.post("/assistant/chat", json={"message": QUESTION}, headers=headers)
    assert retry.status_code == 503 and len(provider.calls) == 1 and "answer" not in retry.json()
    assert attempt_record(key)[1][:3] == ("publication_blocked", "actual", "counted")
    assert [kind for kind, _, _ in attempt_record(key)[2]] == ["reserve", "settle"]
    assert client.get("/assistant/threads").json() == []


def test_complete_empty_provider_reports_release_estimate_without_returning_slot():
    from app.services import provider_billing as billing

    with SessionLocal.begin() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        assert billing.adjust_from_analytics(db, row.id, evidence(row.billing_key_id, 0, 0), CHECK, budget) == 0
        assert row.slot_state == "counted" and row.settlement_state == "adjusted"
        assert db.get(Movement, (row.id, "adjust")).micro_usd_delta == -500


@pytest.mark.parametrize("shape", ["absent", "empty_wrong_id"])
def test_downward_adjustment_needs_observed_usage_for_the_recorded_key(shape):
    from app.services import provider_billing as billing

    with SessionLocal() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        data = evidence(row.billing_key_id, 0, 0)
        if shape == "absent":
            data.pop("control_exports", None)
        else:
            # Correctly formed filters can still name the wrong key at dispatch.
            row.billing_key_id = "apikey_" + uuid4().hex
            db.flush()
            data = evidence(row.billing_key_id, 0, 0)
        with pytest.raises(billing.EvidenceError):
            billing.adjust_from_analytics(db, row.id, data, CHECK, budget)
        assert db.get(Movement, (row.id, "adjust")) is None
        db.refresh(row)
        assert row.settlement_state == "estimated"


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize("settled", [False, True])
def test_downward_adjustment_needs_each_padding_minute_explained(side, settled):
    from app.services import provider_billing as billing

    with SessionLocal.begin() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        data = evidence(row.billing_key_id, 0, 0)
        minute = (
            START.replace(second=0) - timedelta(minutes=1)
            if side == "before"
            else END.replace(second=0) + timedelta(minutes=1)
        )
        day_report, overflow = data["control_exports"]
        dest = day_report if side == "before" else overflow
        for kind in ("usage", "cost"):
            key = kind + "_pages"
            observed = deepcopy(day_report[key][0]["response"]["data"][-1])
            observed.update(starting_at=minute.isoformat(), ending_at=(minute + timedelta(minutes=1)).isoformat())
            dest[key][0]["response"]["data"].append(observed)
        if settled:
            db.add(
                Attempt(
                    id=str(uuid4()),
                    state="completed",
                    generation=1,
                    accounting_day=minute.date(),
                    reserved_micro_usd=100,
                    reported_micro_usd=8,
                    settlement_state="actual",
                    slot_state="counted",
                    dispatched_at=minute + timedelta(seconds=3),
                    deadline_at=minute + timedelta(seconds=40),
                    billing_key_id=row.billing_key_id,
                    measured_usage={
                        MODEL: dict(
                            input_tokens=2,
                            output_tokens=0,
                            cache_creation_input_tokens=0,
                            cache_read_input_tokens=0,
                            requests=1,
                        )
                    },
                )
            )
            db.flush()
            assert billing.adjust_from_analytics(db, row.id, data, CHECK, budget) == 0
        else:
            with pytest.raises(billing.EvidenceError):
                billing.adjust_from_analytics(db, row.id, data, CHECK, budget)
            assert db.get(Movement, (row.id, "adjust")) is None


@pytest.mark.parametrize("fault", ["wrong_tokens", "wrong_requests", "missing_mature_control", "different_core"])
def test_owner_export_must_reconcile_independent_settled_day_usage(fault):
    from app.services import provider_billing as billing

    with SessionLocal() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        data = evidence(row.billing_key_id, 10, 1)
        day = data["control_exports"][0]
        observed = day["usage_pages"][0]["response"]["data"][-1]["usage"]
        if fault == "wrong_tokens":
            observed["uncached_input_tokens"] += 1
        elif fault == "wrong_requests":
            observed["requests"] += 1
            day["cost_pages"][0]["response"]["data"][-1]["cost"]["requests"] += 1
        elif fault == "missing_mature_control":
            day["usage_pages"][0]["response"]["data"] = []
            day["cost_pages"][0]["response"]["data"] = []
        else:
            day["cost_pages"][0]["response"]["data"][0]["cost"]["amount"] = "0.000001"
        with pytest.raises(billing.EvidenceError):
            billing.adjust_from_analytics(db, row.id, data, CHECK, budget)
        assert db.get(Movement, (row.id, "adjust")) is None


@pytest.mark.parametrize("kind", ["usage_pages", "cost_pages"])
@pytest.mark.parametrize("control", [False, True])
def test_correction_waits_for_each_provider_page_to_mature(kind, control):
    from app.services import provider_billing as billing

    with SessionLocal() as db:
        row, budget = financial_fixture(db)
        billing.estimate_due(db, CHECK)
        data = evidence(row.billing_key_id, 0, 0)
        pages = data["control_exports"][-1] if control else data
        raw = pages[kind][0]["response"]
        raw["data_refreshed_at"] = (CHECK - timedelta(seconds=1)).isoformat()
        with pytest.raises(billing.EvidenceError, match="matur"):
            billing.adjust_from_analytics(db, row.id, data, CHECK, budget)
        assert db.get(Movement, (row.id, "adjust")) is None
        raw["data_refreshed_at"] = CHECK.isoformat()
        assert billing.adjust_from_analytics(db, row.id, data, CHECK, budget) == 0


def test_retention_purges_final_financial_rows_in_dependency_order(fresh_database_url):
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import Session
    from app.db_models import Base, TutorProviderInvoiceMonth as Invoice

    # Jan 31 plus thirteen calendar months lands on leap day.
    closed = datetime(2023, 1, 31, 12, tzinfo=UTC)
    due = datetime(2024, 2, 29, 12, tzinfo=UTC)
    engine = create_engine(fresh_database_url)
    deleted = []
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            for month, final in (("2022-11", closed), ("2022-12", None)):
                db.add(Invoice(month=month, final_at=final))
            for tag, month, settlement in (("final", 11, "adjusted"), ("hold", 11, "held"), ("open", 12, "actual")):
                db.add(Attempt(id=tag, state="uncertain", generation=1,
                               accounting_day=closed.date().replace(year=2022, month=month, day=1),
                               slot_state="counted", settlement_state=settlement, reserved_micro_usd=1))
                db.flush()
                db.add(Movement(attempt_id=tag, kind="reserve", micro_usd_delta=1, slot_delta=1))
            db.commit()
            run_retention_cleanup(db, due - timedelta(seconds=1))
            assert db.get(Attempt, "final") is not None

            @event.listens_for(engine, "before_cursor_execute")
            def track(conn, cursor, statement, params, context, many):
                if statement.startswith("DELETE FROM tutor_provider_"):
                    deleted.append(statement.split()[2])

            counts = run_retention_cleanup(db, due)
            assert counts[Movement.__tablename__] == counts[Attempt.__tablename__] == 1
            assert deleted.index(Movement.__tablename__) < deleted.index(Attempt.__tablename__)
            assert db.get(Attempt, "final") is None and db.get(Movement, ("final", "reserve")) is None
            assert db.get(Attempt, "hold") and db.get(Invoice, "2022-11")
            assert db.get(Attempt, "open") and db.get(Invoice, "2022-12")
            db.get(Attempt, "hold").settlement_state = "estimated"
            db.commit()
            deleted.clear()
            run_retention_cleanup(db, due)
            assert deleted.index(Movement.__tablename__) < deleted.index(Attempt.__tablename__) < deleted.index(Invoice.__tablename__)
            assert db.get(Invoice, "2022-11") is None
            assert db.get(Invoice, "2022-12") is not None
    finally:
        engine.dispose()


def test_erasure_removes_paid_replay_but_retains_only_independent_finances(grounded_api):
    import json
    from app.api.routes import assistant
    from app.core.config import get_settings
    from app.db_models import TutorProviderReplayLink, TutorTurnIdempotency
    from app.services import learner_record_privacy
    from app.services.provider_billing import FINANCIAL_TABLES
    from test_provider_attempts import QUESTION, submission_key

    client, fake = grounded_api
    user = client.app.dependency_overrides[assistant.get_current_user]()
    res = client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": submission_key()})
    assert res.status_code == 200 and len(fake.calls) == 1
    with SessionLocal.begin() as db:
        replay = db.scalars(select(TutorTurnIdempotency).where(TutorTurnIdempotency.user_id == user.user_id)).one()
        link = db.get(TutorProviderReplayLink, replay.id)
        replay_id, attempt_id = replay.id, link.attempt_id
        tables = {json.loads(line)["table"] for line in learner_record_privacy.iter_export(db, user.provider, user.user_id)}
        assert TutorProviderReplayLink.__tablename__ in tables and tables.isdisjoint(FINANCIAL_TABLES)
        receipt = learner_record_privacy.erase_subject(db, user.provider, user.user_id, get_settings())
        assert receipt["zero_counts"] and set(receipt["zero_counts"].values()) == {0}
    with SessionLocal() as db:
        assert db.get(TutorProviderReplayLink, replay_id) is None
        assert db.get(TutorTurnIdempotency, replay_id) is None
        assert db.get(Attempt, attempt_id).settlement_state == "actual"
        assert db.get(Movement, (attempt_id, "settle")) is not None
