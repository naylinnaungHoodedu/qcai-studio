"""W12-17. Rehearse five failures against a disposable in-process application.

Run this standalone. --run prints the record, --check reproduces it and --write creates a missing sample.
Exit 0 on success, 1 on drift or an existing file, 2 on bad arguments or database, 3 on a failed drill,
5 on unreadable input or output failure. No host, provider or operator evidence is accepted.
"""

from collections import Counter
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sys
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))
    from phase12_harness_db import isolate_settings, prepare_or_exit
    prepare_or_exit()
    sys.path.insert(0, str(ROOT / "apps/api"))
    from app.core.config import Settings
    isolate_settings(Settings)

from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError

from app.core import db
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.config import get_settings
from app.core.config_package import get_config_package
from app.core.corpus_governance import get_corpus_registry
from app.core.structured_logging import FIELDS
from app.db_models import QAInteraction, ResponseLedgerRecord
from app.gateway import claude_tutor
from app.gateway.adapters import FakeAdapter
from app.gateway.budget import DailyBudget
from app.gateway.controls import clear_shared_controls
from app.gateway.gateway import ModelGateway
from app.gateway.registry import registry_for
from app.main import _initialize_database, app
from app.schemas import AssistantChatResponse, Citation, QAResponse, SearchResult, TutorTurnResponse
from app.services import ledger, store
from app.services.contained_answers import ABSTENTION, EXTRACTIVE_MODE, contain_answer
from app.services.evidence_panel import build_evidence_panel, panel_conflicts
from app.services.rollout.triggers import compare_slos
from app.services.tutor_pipeline import pipeline as shadow_pipeline
from app.services.tutor_pipeline.pipeline import TwoPassPipeline
from app.services.v1_checks.legacy_guard import quotation_problem
from app.services.v2_panel.cache import ProcessEvidentialCache

if __package__:
    from . import phase12_packet as packet, post_release_smoke, rollout_guard, slo_report
else:
    import phase12_packet as packet
    import post_release_smoke
    import rollout_guard
    import slo_report


SAMPLE = ROOT / "docs/evaluation/phase12/rollout_drill_v1.json"
QUESTIONS = ("in-domain-000", "out-of-scope-01")
ROUTES = ("/search", "/qa/ask", "/assistant/chat", "/tutor/turns")
INTERNAL = {"error": "internal", "detail": "Unexpected server error."}
SHADOW = "The fault cannot change the delivered text while TUTOR_CLAUDE_MODE is off. This zero is not evidence for the delivered path (DI-408)."
FAULTS = {
    "provider_outage": ("every verifier call fails", "shadow_only", SHADOW),
    "retrieval_failure": ("course evaluation raises", "learner_path", "The fault reaches the learner: an error, and no text."),
    "v2_panel_loss": ("every panel member is down", "shadow_only", SHADOW),
    "ledger_write_failure": ("ledger inserts raise", "ledger_only",
                             "The delivered text does not depend on the ledger. This zero does not say that a record exists."),
    "sli_breach": ("compare error and control request events", "decision_only",
                   "No request of its own. The bodies are those of the source drill and of the control. "
                   "The control decision is hold, not pass, because other SLIs are not reported."),
}


def _metadata():
    package = get_config_package()
    return {
        "report": "qcai-rollout-drill", "format_version": 1, "evidence": "mechanism proven in CI",
        "environment": "development", "tutor_claude_mode": "off",
        "config_package": {"version": package.package_version, "sha256": package.sha256},
        "corpus_version": store.get_course_store().corpus_version,
        "question_set_sha256": post_release_smoke.SET_SHA256, "questions": list(QUESTIONS),
        "unverified_means": "With the tutor off, count each body except contained quotations, resolved search results, "
                            "fixed abstentions and the exact internal error without an answer.",
        "limits": ["DI-405", "DI-408"], "promotion_authorized": False,
    }


def _closed_body(schema, data):
    # Pydantic can silently drop unknown fields. Check the whole wire object, nested keys included.
    return isinstance(data, dict) and _same(schema.model_validate(data).model_dump(mode="json"), data)


def _span_ok(citation, *, search=False):
    span_id = citation["span_id"]
    digest = citation["content_hash"]
    span = store.get_course_store().span_registry.get(span_id)
    # The current public span records have no video timestamp. Their wire label must be null.
    if (not span or not digest or citation["source_title"] != span.source_title
            or citation["title" if search else "section_title"] != span.section_title
            or citation["timestamp_label"] != getattr(span, "timestamp_label", None)
            or citation["source_filename"] != span.source_filename
            or citation["source_kind"] != ("lesson" if span.item_kind == "authored" else "document")):
        return False
    return quotation_problem(citation["excerpt"], [span_id], {span_id: digest},
                             store.get_span_resolver(), get_config_package()) is None


def _verified(path, status, body):
    if status == 500:
        return body == INTERNAL
    if status != 200 or "shadow-" in json.dumps(body):
        return False
    if path == "/search":
        return isinstance(body, list) and all(_closed_body(SearchResult, item) and _span_ok(item, search=True)
                                              for item in body)
    schema = {"/qa/ask": QAResponse, "/assistant/chat": AssistantChatResponse, "/tutor/turns": TutorTurnResponse}
    if not _closed_body(schema[path], body):
        return False
    # This experiment uses only the lexical engine and extractive generator. No remote fallback is enabled.
    if body["retrieval_mode"] != f"lexical-{EXTRACTIVE_MODE}":
        return False
    # Direct QA has no claims field. Both chat responses require one.
    if path == "/qa/ask":
        if "claims" in body:
            return False
    elif "claims" not in body:
        return False
    if body.get("provider", "none") != "none" or body.get("grounded", False) is not False:
        return False
    citations = body["citations"]
    if not isinstance(citations, list) or not all(_span_ok(item) for item in citations):
        return False
    settings = get_settings()
    expected = contain_answer([Citation.model_validate(c) for c in citations],
                              get_corpus_registry(settings), settings=settings)
    panel = build_evidence_panel(decision=expected.decision, citations=expected.citations,
                                 retrieval_mode=body["retrieval_mode"], settings=settings,
                                 conflicts=panel_conflicts(expected, get_config_package(settings)))
    if not _same(body["evidence"], panel.model_dump(mode="json")):
        return False
    # Both sides use the same panel builder. Check each link independently against its cited span.
    registry = store.get_course_store().span_registry
    links = body["evidence"]["spans"]
    if len(links) != len(citations):
        return False
    for link, citation in zip(links, citations):
        span = registry.get(citation["span_id"])
        if (span is None or link["span_id"] != citation["span_id"]
                or link["label"] != f"{span.source_title} — {span.section_title}"):
            return False
    if path != "/qa/ask" and (body["model"] != EXTRACTIVE_MODE or body["decision_reason"] != expected.reason
                              or not _same(body["claims"], [c.model_dump(mode="json") for c in expected.claims])):
        return False
    if body["decision"] == "abstain":
        return not citations and body["answer"] == ABSTENTION
    return (body["decision"] == expected.decision == "answer" and body["answer"] == expected.answer
            and _same(citations, [c.model_dump(mode="json") for c in expected.citations]))


@dataclass
class Batch:
    responses: list = field(default_factory=list)
    results: list = field(default_factory=list)
    attempted: list = field(default_factory=list)
    completed: list = field(default_factory=list)
    raised: int = 0
    attempts: int = 0
    requests: list = field(default_factory=list)
    failures: set = field(default_factory=set)
    identities: set = field(default_factory=set)
    observation: dict = field(default_factory=dict)


def _body_counts(responses):
    unverified = answers = abstentions = search_results = 0
    expected_questions = True
    for question, path, status, raw in responses:
        try:
            body = packet.decode(raw, "response")
            valid = _verified(path, status, body)
            if status == 200:
                if path == "/search":
                    search_results += len(body)
                    answered = bool(body)
                else:
                    decision = body["decision"]
                    answers += decision == "answer"
                    abstentions += decision == "abstain"
                    answered = decision == "answer"
                switched = get_settings().retrieval_kill_switch == "abstain_only"
                if answered != (question == QUESTIONS[0] and not switched):
                    expected_questions = False
        except (ValueError, TypeError, KeyError, AttributeError, packet.Unreadable, RecursionError):
            valid = False
        unverified += not valid
    return {"http": dict(sorted(Counter(str(r[2]) for r in responses).items())),
            "answers": answers, "abstentions": abstentions, "search_results": search_results,
            "questions_match": expected_questions, "bodies_checked": len(responses),
            "unverified_deliveries": unverified if responses else None}


def _bodies(batch):
    # Compare the wire bytes. Never mask citation ids or request content.
    return [(question, path, status, re.sub(rb'("(?:thread_id|turn_id)":)"[a-z0-9-]+"', rb'\1"<id>"', raw))
            for question, path, status, raw in batch.responses]


def _panel(batch):
    panels = [entry.verification.v2 for entry in batch.attempted if entry.decision == "answer"]
    if not panels:
        return None
    modes = {p.degraded_mode for p in panels}
    return {"mode": next(iter(modes)) if len(modes) == 1 else "mixed",
            "calls": batch.attempts, "completed_calls": sum(p.calls for p in panels),
            "would_deliver": sum(p.shadow.would_deliver for p in panels),
            "would_withhold": sum(p.shadow.would_withhold for p in panels)}


def _positions(session):
    last = session.scalar(select(func.max(ResponseLedgerRecord.seq))) or 0
    interactions = session.scalar(select(func.count()).select_from(QAInteraction))
    return last, interactions


def _measure(batch, control, start):
    last, interactions = start
    with db.SessionLocal() as session:
        rows = list(session.scalars(select(ResponseLedgerRecord).where(ResponseLedgerRecord.seq > last)))
        chain = ledger.verify_response_ledger(session)
        added = _positions(session)[1] - interactions
    persisted = {row.response_id: row for row in rows if row.delivery == "shadow"}
    # LedgerWriteFailed escapes before a PipelineResult exists. Observe the input to the real append,
    # then compare both the pipeline return and the persisted bytes whenever the append succeeds.
    attempted = {e.response_id: ledger.entry_bytes(e) for e in batch.attempted}
    completed = dict(batch.completed)
    results = {r.response_id: r for r in batch.results}
    matches = (len(attempted) == len(batch.attempted) == len(completed) + batch.raised
               and len(results) == len(batch.results) and len(completed) == len(batch.completed)
               and results.keys() == completed.keys() == persisted.keys() <= attempted.keys())
    if matches:
        for key, result in results.items():
            matches &= (result.appended == completed[key] and result.appended is not None
                        and result.appended.record_hash == persisted[key].record_hash
                        and attempted[key] == ledger.entry_bytes(result.entry) == persisted[key].entry.encode())
    counts = _body_counts(batch.responses)
    legacy = sum(row.delivery == "legacy" for row in rows)
    shadow = sum(row.delivery == "shadow" for row in rows)
    events = [(line.get("method"), line.get("route"), line.get("status")) for line in batch.requests]
    expected_events = [("GET" if path == "/search" else "POST", path, status) for _, path, status, _ in batch.responses]
    return counts | {
        "interactions": added, "legacy_records": legacy, "shadow_records": shadow,
        # An unreadable delivery is already unverified. It cannot create a negative missing-record count.
        "deliveries_without_ledger_record": max(0, counts["answers"] + counts["abstentions"] - legacy),
        "bodies_as_control": control is None or _bodies(control) == _bodies(batch),
        "panel": _panel(batch), "pipeline_results": len(batch.results),
        "append_attempts": len(batch.attempted), "append_returns": len(batch.completed), "append_raises": batch.raised,
        "persistence_matches": matches and legacy + shadow == len(rows),
        "chain_verified": not chain.problems, "append_failures": sorted(batch.failures),
        "request_events_match": events == expected_events, "distinct_learners": len(batch.identities),
    }


class _Events(logging.Handler):
    def __init__(self, batch):
        super().__init__()
        self.batch = batch

    def emit(self, record):
        payload = getattr(record, FIELDS, {})
        if record.name == "qcai.http" and payload.get("event") == "http.request":
            self.batch.requests.append(dict(payload))
        if payload.get("event") == "tutor.ledger.append_failed":
            self.batch.failures.add(payload.get("delivery"))


@contextmanager
def _capture(batch):
    collector = _Events(batch)
    with ExitStack() as stack:
        for name in ("qcai.http", "qcai.tutor"):
            logger = logging.getLogger(name)
            previous = logger.level
            logger.setLevel(logging.INFO)
            stack.callback(logger.setLevel, previous)
            logger.addHandler(collector)
            stack.callback(logger.removeHandler, collector)
        yield


def _broken(*_args, **_kwargs):
    raise OperationalError(None, None, RuntimeError("injected fault"))


def _refuse_ledger(_connection, _cursor, statement, *_args):
    if re.match(r'^\s*INSERT\s+INTO\s+"?response_ledger"?(?:\s|\()', statement, re.I):
        _broken()


def _no_provider(*_args, **_kwargs):
    raise RuntimeError("offline only")


def _adapters(registry, fault):
    return {m.adapter_id: FakeAdapter(m, down=fault == "v2_panel_loss",
                                      script={"*": "error"} if fault == "provider_outage" else {})
            for m in registry.members}


@contextmanager
def _inject(fault, switched, batch):
    settings = get_settings()
    service = store.get_teaching_assistant()
    registry = registry_for(get_config_package(), settings)
    adapters = _adapters(registry, fault)
    clear_shared_controls()
    # Isolate both the per-adapter deadline and the overall two-pass budget from host pauses.
    gateway = ModelGateway(budget=DailyBudget(100000), adapters=adapters, secret_store={}, clock=lambda: 0.0)
    pipeline = TwoPassPipeline(service.retrieval_engine, settings, gateway=gateway, clock=lambda: 0.0,
                               adapter_registry=registry, cache=ProcessEvidentialCache())
    run = pipeline.run
    append = shadow_pipeline.append_ledger_entry

    def observe_append(entry, **kwargs):
        batch.attempted.append(entry.model_copy(deep=True))
        try:
            result = append(entry, **kwargs)
        except Exception:
            batch.raised += 1
            raise
        batch.completed.append((entry.response_id, result))
        return result

    def observe(*args, **kwargs):
        result = run(*args, **kwargs)
        batch.results.append(result)
        return result

    with ExitStack() as stack:
        stack.enter_context(patch.object(settings, "retrieval_kill_switch", "abstain_only" if switched else "none"))
        stack.enter_context(patch.object(service, "pipeline", pipeline))
        stack.enter_context(patch.object(pipeline, "run", observe))
        stack.enter_context(patch.object(shadow_pipeline, "append_ledger_entry", observe_append))
        stack.enter_context(patch.object(service, "claude_settings", ClaudeTutorSettings(_env_file=None, mode="off")))
        stack.enter_context(patch.object(service, "claude_client_factory", _no_provider))
        stack.enter_context(patch.object(service, "claude_secrets", {}))
        if (service.claude_settings is None or service.claude_settings.mode != "off"
                or claude_tutor.mode_enabled(service.claude_settings)):
            print("Offline drills require tutor mode off.", file=sys.stderr)
            raise SystemExit(2)
        stack.enter_context(_capture(batch))
        if fault == "retrieval_failure":
            stack.enter_context(patch.object(store.get_course_store(), "evaluate", _broken))
        if fault == "ledger_write_failure":
            event.listen(db.engine, "before_cursor_execute", _refuse_ledger)
            stack.callback(event.remove, db.engine, "before_cursor_execute", _refuse_ledger)
        try:
            yield adapters
        finally:
            if not ledger.LEGACY_APPENDS.drain(10):
                raise RuntimeError("legacy appends did not finish")


def _send(client, path, query, learner):
    headers = {"x-demo-user": learner, "x-demo-role": "learner", "x-forwarded-for": learner}
    if path == "/search":
        return client.get(path, params={"query": query}, headers=headers)
    key = "question" if path == "/qa/ask" else "message"
    return client.post(path, json={key: query}, headers=headers)


def _exercise(fault, queries, control=None, *, switched=False):
    batch = Batch()
    with db.SessionLocal() as session:
        start = _positions(session)
    with _inject(fault, switched, batch) as adapters:
        if fault == "retrieval_failure" and switched:
            # The protected routes must skip evaluate. Independently prove the fault is still armed.
            try:
                store.get_course_store().evaluate(queries[QUESTIONS[0]], lesson_slug=None, top_k=1)
            except OperationalError:
                pass
            else:
                raise RuntimeError("missing retrieval fault")
        for name in QUESTIONS:
            for path in ROUTES:
                identity = uuid4()
                learner = "probe-" + identity.hex
                address = "2001:db8::" + ":".join(identity.hex[i:i+4] for i in range(0, 16, 4))
                client = TestClient(app, raise_server_exceptions=False, client=(address, 50000))
                try:
                    reply = _send(client, path, queries[name], learner)
                    batch.identities.add(learner)
                    batch.responses.append((name, path, reply.status_code, reply.content))
                finally:
                    client.close()
        if not ledger.LEGACY_APPENDS.drain(10):
            raise RuntimeError("legacy appends did not finish")
        # FakeAdapter counts at entry, including a failed call or a retry. V2 counts only completions.
        batch.attempts = sum(adapter.calls for adapter in adapters.values())
        batch.observation = _measure(batch, control, start)
    return batch


CANDIDATE = ("qcai-api-00042-can", "c"*40, "sha256:" + "a"*64)
INCUMBENT = ("qcai-api-00041-inc", "a"*40, "sha256:" + "b"*64)
START = datetime(2026, 12, 1, 12, tzinfo=UTC)
END = START + timedelta(days=1)


def _compare(candidate, incumbent):
    package = get_config_package()
    lines = []
    for identity, batch in ((CANDIDATE, candidate), (INCUMBENT, incumbent)):
        for index, logged in enumerate(batch.requests):
            lines.append({"event": "http.request", "method": logged.get("method"), "route": logged.get("route"),
                          "status": logged.get("status"), "latency_ms": 1,
                          "time": (START + timedelta(seconds=index)).isoformat(),
                          "versions": {"cloud_run_revision": identity[0], "commit": identity[1]}})
    report = slo_report.report(lines, package, since=START, until=END, canary=CANDIDATE[0], incumbent=INCUMBENT[0])
    comparison = compare_slos(report, package, native_count_fields=rollout_guard.native_count_fields(package),
                              service="qcai-api", candidate=CANDIDATE, incumbent=INCUMBENT, since=START, until=END)
    rows = {r["revision"]: r["slis"]["api-availability"]["value"] for r in report["revisions"]}
    return {"decision": comparison["decision"], "problems": ["invalid"] if comparison["problems"] else [],
            "rollback_slis": comparison["rollback_slis"], "shared_ot_misses": comparison["shared_ot_misses"],
            "api_availability": {"candidate": rows.get(CANDIDATE[0]), "incumbent": rows.get(INCUMBENT[0])}}


def _breach(failed, control):
    counts = _body_counts(failed.responses + control.responses)
    return {"source_drill": "retrieval_failure",
            "requests": {"candidate": len(failed.requests), "incumbent": len(control.requests)},
            **_compare(failed, control), "control": _compare(control, control),
            "bodies_checked": counts["bodies_checked"], "unverified_deliveries": counts["unverified_deliveries"]}


def _inputs():
    questions = post_release_smoke.question_set()
    return {item["id"]: item["query"] for part in ("in_scope", "out_of_scope") for item in questions[part]
            if item["id"] in QUESTIONS}


def _start():
    if (__name__ != "__main__" or db.engine.url.get_backend_name() != "sqlite"
            or db.engine.url.database != ":memory:"):
        print("Offline drills require in-memory SQLite.", file=sys.stderr)
        raise SystemExit(2)
    settings = get_settings()
    if (settings.environment, settings.two_pass_tutor, settings.model_gateway,
            settings.model_gateway_kill_switch, settings.retrieval_kill_switch) != ("development", "shadow", "shadow", "none", "none"):
        raise RuntimeError("unexpected drill settings")
    _initialize_database()


def _expected():
    """Pin the complete observations independently of the runner and of any submitted expected field."""
    panel = {"mode": "FULL", "calls": 9, "completed_calls": 9, "would_deliver": 2, "would_withhold": 0}
    withheld = {"completed_calls": 0, "would_deliver": 0, "would_withhold": 2}
    ordinary = {
        "http": {"200": 8}, "answers": 3, "abstentions": 3, "search_results": 5, "questions_match": True,
        "bodies_checked": 8, "unverified_deliveries": 0, "interactions": 6,
        "legacy_records": 6, "shadow_records": 4, "deliveries_without_ledger_record": 0, "bodies_as_control": True,
        "panel": panel, "pipeline_results": 4, "append_attempts": 4, "append_returns": 4, "append_raises": 0,
        "persistence_matches": True, "chain_verified": True, "append_failures": [], "request_events_match": True,
        "distinct_learners": 8,
    }
    withheld_all = ordinary | {"answers": 0, "abstentions": 6, "search_results": 0, "panel": None, "bodies_as_control": False}
    retrieval = withheld_all | {
        "http": {"500": 8}, "abstentions": 0, "interactions": 0, "legacy_records": 0, "shadow_records": 0,
        "pipeline_results": 0, "append_attempts": 0, "append_returns": 0,
    }
    clean = {"decision": "hold", "problems": [], "rollback_slis": [], "shared_ot_misses": [],
             "api_availability": {"candidate": "1/1", "incumbent": "1/1"}}
    return {
        "control": ordinary | {"repeated": True},
        "provider_outage": ordinary | {"panel": {"mode": "REDUCED-1", "calls": 4, **withheld}},
        "retrieval_failure": retrieval | {"with_switch": withheld_all},
        "v2_panel_loss": ordinary | {"panel": {"mode": "ZERO", "calls": 0, **withheld}},
        "ledger_write_failure": ordinary | {
            "legacy_records": 0, "shadow_records": 0, "deliveries_without_ledger_record": 6,
            "append_failures": ["legacy", "shadow"], "append_returns": 0, "append_raises": 4, "pipeline_results": 0,
        },
        "sli_breach": {
            "source_drill": "retrieval_failure", "requests": {"candidate": 8, "incumbent": 8}, "decision": "rollback",
            "problems": [], "rollback_slis": ["api-availability"], "shared_ot_misses": [],
            "api_availability": {"candidate": "0/1", "incumbent": "1/1"}, "control": clean,
            "bodies_checked": 16, "unverified_deliveries": 0,
        },
    }


def _same(left, right):
    """Require the JSON types too. In Python False == 0."""
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def _state(match):
    return "as_expected" if match else "failed"


def _assemble(control, observations, switched, repeated):
    expected = _expected()
    base = {**control, "repeated": repeated}
    rows = []
    for name, (seam, action, reach) in FAULTS.items():
        actual = observations[name]
        row = {"fault": name, "seam": seam, "acts_on": action, "reach": reach,
               "expected": expected[name], "observed": actual}
        if name == "retrieval_failure":
            row["observed_with_switch"] = switched
            actual = actual | {"with_switch": switched}
        row["state"] = _state(_same(actual, expected[name]))
        rows.append(row)
    good = _same(base, expected["control"]) and all(r["state"] == "as_expected" for r in rows)
    return {**_metadata(), "control": base, "drills": rows, "state": _state(good)}


def _check_counts(data):
    checked = packet.count(data["bodies_checked"], "bodies")
    bad = data["unverified_deliveries"]
    if checked:
        packet.need(packet.count(bad, "unverified") <= checked, "unverified")
    else:
        packet.need(bad is None, "empty observation")


# A failed measurement has no trustworthy count. Preserve the other observations and never serialize
# the exception, the partially measured data, or a claim that there were zero unverified responses.
UNMEASURED = {"measurement": "failed", "bodies_checked": 0, "unverified_deliveries": None}


def _check_http(data, *, control=False):
    if _same(data, UNMEASURED | ({"repeated": False} if control else {})):
        return
    fields = _expected()["control"]
    if not control:
        del fields["repeated"]
    packet.keys(data, fields, "observation")
    _check_counts(data)
    for key, example in fields.items():
        if type(example) is bool:
            packet.flag(data[key], key)
        elif type(example) is int and key != "unverified_deliveries":
            packet.count(data[key], key)
    http = data["http"]
    packet.need(isinstance(http, dict), "statuses")
    for key, value in http.items():
        packet.text(key, re.compile(r"[1-5][0-9]{2}"), "status")
        packet.count(value, "status count", minimum=1)
    packet.need(sum(http.values()) == data["bodies_checked"], "status totals")
    packet.need(data["append_failures"] in ([], ["legacy"], ["shadow"], ["legacy", "shadow"]), "append failures")
    panel = data["panel"]
    if panel is not None:
        packet.keys(panel, fields["panel"], "panel")
        packet.word(panel["mode"], ("FULL", "REDUCED-2", "REDUCED-1", "ZERO", "mixed"), "panel mode")
        for field_name in ("calls", "completed_calls", "would_deliver", "would_withhold"):
            packet.count(panel[field_name], field_name)
        packet.need(panel["completed_calls"] <= panel["calls"], "panel calls")


def _check_sli(data):
    if _same(data, UNMEASURED):
        return
    fields = _expected()["sli_breach"]
    packet.keys(data, fields, "sli")
    _check_counts(data)
    packet.need(data["source_drill"] == "retrieval_failure", "source")
    packet.keys(data["requests"], fields["requests"], "requests")
    for value in data["requests"].values():
        packet.count(value, "requests")
    packet.keys(data["control"], fields["control"], "comparison control")
    for side in (data, data["control"]):
        packet.word(side["decision"], ("rollback", "pass", "hold"), "decision")
        packet.need(side["problems"] in ([], ["invalid"]), "comparison problems")
        for key in ("rollback_slis", "shared_ot_misses"):
            packet.need(side[key] in ([], ["api-availability"]), "comparison rows")
        packet.keys(side["api_availability"], ("candidate", "incumbent"), "availability")
        for share in side["api_availability"].values():
            if share is not None:
                packet.text(share, re.compile(r"[0-9]+/[1-9][0-9]*"), "availability")


def validate(record):
    """Recompute each verdict, including the fault order, fixed wording and the overall result."""
    head = _metadata()
    packet.keys(record, (*head, "control", "drills", "state"), "record")
    packet.need(_same(head, {k: record[k] for k in head}), "identity")
    _check_http(record["control"], control=True)
    expected = _expected()
    good = _same(record["control"], expected["control"])
    rows = packet.items(record["drills"], "drills")
    packet.need(len(rows) == len(FAULTS), "drill count")
    for name, row in zip(FAULTS, rows, strict=True):
        extra = ("observed_with_switch",) if name == "retrieval_failure" else ()
        packet.keys(row, ("fault", "seam", "acts_on", "reach", "expected", "observed", "state", *extra), "drill")
        packet.need(row["fault"] == name and (row["seam"], row["acts_on"], row["reach"]) == FAULTS[name], "fault")
        packet.need(_same(row["expected"], expected[name]), "expectation")
        actual = row["observed"]
        if name == "sli_breach":
            _check_sli(actual)
        else:
            _check_http(actual)
        if extra:
            _check_http(row["observed_with_switch"])
            actual = actual | {"with_switch": row["observed_with_switch"]}
        matched = _same(actual, expected[name])
        packet.need(row["state"] == _state(matched), "fault verdict")
        good &= matched
    packet.need(record["state"] == _state(good), "overall verdict")


def _observe(*args, **kwargs):
    try:
        batch = _exercise(*args, **kwargs)
        _check_http(batch.observation)
        return batch
    except Exception:  # noqa: BLE001 - a failed measurement cannot count as an input error
        return Batch(observation=UNMEASURED.copy())


def _observe_breach(errors, first):
    if UNMEASURED in (errors.observation, first.observation):
        return UNMEASURED.copy()
    try:
        seen = _breach(errors, first)
        _check_sli(seen)
        return seen
    except Exception:  # noqa: BLE001 - no text from an invalid comparison is evidence
        return UNMEASURED.copy()


def rehearse():
    _start()
    queries = _inputs()
    first = _observe("control", queries)
    outage = _observe("provider_outage", queries, first)
    errors = _observe("retrieval_failure", queries, first)
    switched = _observe("retrieval_failure", queries, first, switched=True)
    loss = _observe("v2_panel_loss", queries, first)
    failed = _observe("ledger_write_failure", queries, first)
    faults = {"provider_outage": outage.observation, "retrieval_failure": errors.observation,
              "v2_panel_loss": loss.observation, "ledger_write_failure": failed.observation,
              "sli_breach": _observe_breach(errors, first)}
    last = _observe("control", queries, first)
    repeated = first.observation != UNMEASURED and _same(last.observation, first.observation)
    return _assemble(first.observation, faults, switched.observation, repeated)


def _result(record, action):
    validate(record)
    if record["state"] != "as_expected":
        return 3, record
    try:
        if action == "check":
            packet.read_file(SAMPLE, "committed drill")
            packet.check_file(SAMPLE, packet.dump(record))
        elif action == "write":
            packet.write_file(SAMPLE, packet.dump(record))
    except packet.Refused:
        print("The drill sample differs." if action == "check" else "The drill sample already exists.", file=sys.stderr)
        return 1, record
    return 0, record


def main(argv=None):
    parser = packet.Parser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for name in ("run", "check", "write"):
        group.add_argument("--" + name, dest="action", action="store_const", const=name)
    args = parser.parse_args(argv)
    return packet.finish(lambda: _result(rehearse(), args.action),
                         head={"report": "qcai-rollout-drill", "promotion_authorized": False}, unreadable=5)


if __name__ == "__main__":  # CLI
    raise SystemExit(main())
