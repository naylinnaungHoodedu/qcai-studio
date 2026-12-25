"""A Claude answer that the tutor withholds leaves the V1 guard's stop line (DI-427).

`tutor.v1.legacy_guard_withheld` with check V1.1 or V1.2 is a stop-the-line signal with an alert
(infra/monitoring/stop-the-line.md). The legacy guard never saw a grounded Claude answer (P2-12-D-18), so one whose
source no longer resolved became today's abstention without a line: the only generated text that reaches learners in
production had no V1 signal. The learner's reply is unchanged; these tests pin the line, its reason codes and the texts
that explain them. The model is a fake client; nothing leaves the process.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from app.core.log_events import EVENTS
from app.core.structured_logging import FIELDS, JsonLineFormatter
from app.core.db import SessionLocal
from app.db_models import TutorTurn
from app.gateway import claude_tutor
from app.schemas import AssistantChatRequest
from app.services.contained_answers import ABSTENTION, EXTRACTIVE_MODE
from app.services.ledger import ClaudeRecordIncomplete
from app.services.tutor_orchestrator import TutorOrchestrator
from app.services.v1_checks import V1_METRICS
from app.services.v1_checks.legacy_guard import CLAUDE_CODES, claude_problem
from test_claude_tutor import GROUNDED, OPEN, QUESTION, FakeAnthropicClient, _service, _user, answer_payload, final_message

REPO_ROOT = Path(__file__).resolve().parents[3]
EVENT = "tutor.v1.legacy_guard_withheld"
GHOST = "span-" + "e" * 64
# Written out, not read from CLAUDE_CODES: the check decides which runbook line and alert an operator sees.
CHECKS = {
    "claude_empty_answer": "V1.2", "claude_unbound": "V1.2", "claude_not_cited": "V1.2",
    "claude_video_source": "V1.1", "claude_unresolvable": "V1.1", "claude_content_hash_mismatch": "V1.1",
    "claude_not_public": "V1.1",
}


@pytest.fixture(autouse=True)
def _own_counters():
    V1_METRICS.reset()
    yield
    V1_METRICS.reset()


def _candidate(question=QUESTION):
    candidate = _service(client=FakeAnthropicClient(final_message(answer_payload("S1")))).chat(question, principal="principal-1")
    assert candidate.provider == claude_tutor.PROVIDER and candidate.citations and candidate._claude.decision == "answer"
    return candidate


def _copy(candidate, *, citation=None, outcome=None, **update):
    """A copy with other values of the answer, of its first citation or of the validated outcome."""
    if citation is not None:
        update["citations"] = [candidate.citations[0].model_copy(update=citation), *candidate.citations[1:]]
    copy = candidate.model_copy(update=update)
    copy._claude = dataclasses.replace(candidate._claude, **(outcome or {}))
    return copy


def _turn(candidate, *, claude=GROUNDED, spans=None):
    """One tutor turn that gets this candidate: the response and the stored turn's decision and reason."""
    class Assistant:
        claude_settings = claude

        def chat(self, _message, **_kwargs):
            return candidate

    orchestrator = TutorOrchestrator(Assistant(), OPEN)
    if spans is not None:
        orchestrator._span_registry = lambda: spans
    with SessionLocal() as db:
        response = orchestrator.chat(db, _user(), AssistantChatRequest(message=QUESTION))
        stored = db.get(TutorTurn, response.turn_id)
        turn = (stored.provider, stored.decision, stored.decision_reason)
        db.rollback()
    return response, turn


def _lines(caplog):
    return [(record.levelno, record.name, getattr(record, FIELDS)) for record in caplog.records
            if getattr(record, FIELDS, {}).get("event") == EVENT]


def _guard():
    return V1_METRICS.detail_snapshot()["legacy_guard"]


def _private_registry():
    registry = _service().retrieval_engine.store.span_registry
    return SimpleNamespace(get=lambda span_id: record and dataclasses.replace(record, plane="private")
                           if (record := registry.get(span_id)) else None)


WITHHELD = {
    "claude_empty_answer": (lambda candidate: _copy(candidate, answer=" \n"), None),
    "claude_unbound": (lambda candidate: _copy(candidate, citations=[]), None),
    "claude_not_cited": (lambda candidate: _copy(candidate, outcome={"cited_span_ids": (GHOST,)}), None),
    "claude_video_source": (lambda candidate: _copy(candidate, citation={"source_kind": "video"}), None),
    "claude_unresolvable": (lambda candidate: _copy(candidate, citation={"span_id": GHOST}, outcome={
        "cited_span_ids": (GHOST, *candidate._claude.cited_span_ids)}), None),
    "claude_content_hash_mismatch": (lambda candidate: _copy(candidate, citation={"content_hash": "0" * 64}), None),
    "claude_not_public": (_copy, _private_registry),
}


@pytest.mark.parametrize("reason", sorted(WITHHELD))
def test_a_withheld_claude_answer_is_todays_abstention_and_leaves_one_stop_line(caplog, reason):
    tamper, spans = WITHHELD[reason]
    candidate = tamper(_candidate())
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response, turn = _turn(candidate, spans=spans() if spans else None)
    assert (response.provider, response.model, response.decision, response.answer, response.citations) == (
        "none", EXTRACTIVE_MODE, "abstain", ABSTENTION, [])
    assert turn == ("none", "abstain", "claude_citation_unresolved")
    # Exactly the registered fields: no question, no answer, no id.
    fields = {"event": EVENT, "check_id": CHECKS[reason], "reason_code": reason, "surface": "tutor"}
    assert _lines(caplog) == [(logging.WARNING, "qcai.tutor", fields)] and set(fields) - {"event"} == EVENTS[EVENT]
    # The written line as well: a constant message, and none of the question, the answer or a citation.
    (record,) = [record for record in caplog.records if getattr(record, FIELDS, {}).get("event") == EVENT]
    assert record.getMessage() == "The legacy guard withheld a Claude answer"
    written = JsonLineFormatter().format(record)
    private = [QUESTION, candidate.answer.strip(), *(value for citation in candidate.citations
                                                     for value in (citation.span_id, citation.content_hash))]
    assert [value for value in private if value and value in written] == []
    guard = _guard()
    assert (guard["checked"], guard["withheld"]) == ({"tutor": 1, "qa": 0}, {"tutor": 1, "qa": 0})
    assert guard["by_check"][CHECKS[reason]] == 1 and sum(guard["by_check"].values()) == 1


@pytest.mark.parametrize("question, reason", [(QUESTION, "no_approved_span"), ("grover", "no_match")])
def test_the_ledger_reason_of_a_withheld_claude_answer_is_the_quotation_retrievals(caplog, question, reason):
    # One guard code, two delivered reasons: so neither count can be subtracted from the other (observability.md).
    candidate = _copy(_candidate(question), citation={"content_hash": "0" * 64})
    assert bool(candidate._retrieval.results) == (reason == "no_approved_span")
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response, turn = _turn(candidate)
    assert turn == ("none", "abstain", "claude_citation_unresolved")
    assert [fields["reason_code"] for _, _, fields in _lines(caplog)] == ["claude_content_hash_mismatch"]
    delivery = response._followups.legacy
    assert (delivery.decision, delivery.reason) == ("abstain", reason)


@pytest.mark.parametrize("error", [ClaudeRecordIncomplete, ValueError, RuntimeError])
def test_a_record_that_cannot_be_prepared_names_the_exceptions_class_and_leaves_no_guard_line(caplog, monkeypatch, error):
    prepare = TutorOrchestrator._legacy_delivery

    def failing(self, *args, **kwargs):
        if kwargs.get("generator_id") == claude_tutor.GENERATOR_ID:
            raise error("private text")
        return prepare(self, *args, **kwargs)

    monkeypatch.setattr(TutorOrchestrator, "_legacy_delivery", failing)
    candidate = _candidate()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response, turn = _turn(candidate)
    assert response.answer == ABSTENTION and turn == ("none", "abstain", "claude_record_incomplete")
    assert _lines(caplog) == []
    failed = [getattr(record, FIELDS) for record in caplog.records
              if getattr(record, FIELDS, {}).get("event") == "claude_tutor.failed"]
    assert failed == [{"event": "claude_tutor.failed", "error": error.__name__}] and "private text" not in caplog.text


def test_every_reason_code_has_a_case():
    assert set(WITHHELD) == set(CLAUDE_CODES) and CLAUDE_CODES == CHECKS


def test_a_delivered_claude_answer_is_counted_and_leaves_no_line(caplog):
    candidate = _candidate()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response, turn = _turn(candidate)
    assert (response.provider, response.answer, turn[1]) == (claude_tutor.PROVIDER, candidate.answer, "answer")
    assert _lines(caplog) == []
    assert (_guard()["checked"]["tutor"], _guard()["withheld"]["tutor"]) == (1, 0)


def test_a_claude_candidate_after_the_mode_is_switched_off_leaves_no_claude_code(caplog):
    # The turn is today's containment then, which guards its own quotations.
    candidate = _copy(_candidate(), citation={"content_hash": "0" * 64})
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response, turn = _turn(candidate, claude=GROUNDED.model_copy(update={"mode": "off"}))
    assert response.provider == "none" and turn[2] != "claude_citation_unresolved"
    assert [fields for _, _, fields in _lines(caplog) if fields["reason_code"] in CLAUDE_CODES] == []


def test_the_first_failure_in_citation_order_names_the_reason():
    def citation(span_id, kind="lesson", digest="a"):
        return SimpleNamespace(span_id=span_id, source_kind=kind, content_hash=digest)

    spans = {"one": SimpleNamespace(content_hash="a", plane="public"), "two": SimpleNamespace(content_hash="b", plane="public"),
             "hidden": SimpleNamespace(content_hash="a", plane="private")}
    cited = {"one", "two", "hidden", "gone"}
    good = citation("one")
    assert claude_problem("An answer.", [good, citation("two", digest="b")], cited, spans) is None
    for bad, reason in [
        (citation("two"), "claude_content_hash_mismatch"), (citation("gone"), "claude_unresolvable"),
        (citation("hidden"), "claude_not_public"), (citation("one", kind="video"), "claude_video_source"),
        (citation("three"), "claude_not_cited"),
    ]:
        assert claude_problem("An answer.", [good, bad], cited, spans) == reason
        assert claude_problem("An answer.", [bad, citation("three", kind="video")], cited, spans) == reason
    # An answer without text is withheld whatever it cites.
    assert claude_problem("", [good], cited, spans) == claude_problem("\t", [], cited, spans) == "claude_empty_answer"
    assert claude_problem("An answer.", [], cited, spans) == "claude_unbound"


def test_the_alert_and_the_runbooks_cover_a_withheld_claude_answer():
    alerts = json.loads((REPO_ROOT / "infra/monitoring/alerts/events.json").read_text(encoding="utf-8"))["alerts"]
    (condition,) = [condition for alert in alerts for condition in alert["conditions"] if EVENT in condition.get("filter", "")]
    assert condition["filter"] == f'jsonPayload.event="{EVENT}" AND jsonPayload.check_id=("V1.1" OR "V1.2")'

    def text(path, start):
        (line,) = [line for line in (REPO_ROOT / path).read_text(encoding="utf-8").splitlines() if line.startswith(start)]
        return line

    observability = (REPO_ROOT / "infra/cloudrun/observability.md").read_text(encoding="utf-8")
    (phase4,) = re.findall(r"^## Phase 4 SLIs[^\n]*\n(.*?)(?=^## )", observability, re.MULTILINE | re.DOTALL)
    (row,) = [line for line in phase4.splitlines() if line.startswith(f"| `{EVENT}` |")]
    (listed,) = re.findall(r"`surface` `tutor`: V1\.1 with (.+?), V1\.2 with (.+?);", row)
    assert [set(re.findall(r"`(claude_\w+)`", codes)) for codes in listed] == [
        {code for code, check in CHECKS.items() if check == wanted} for wanted in ("V1.1", "V1.2")]
    assert "`claude_citation_unresolved`" in row and "only when the turn's quotation retrieval returned passages" in row
    delivered = text("infra/cloudrun/observability.md", "| Delivered abstention by reason |")
    assert "do not subtract one from the other" in delivered
    for path, start in [("infra/cloudrun/runbooks/delivered-v1-hard-failure.md", f"- `{EVENT}`"),
                        ("infra/monitoring/stop-the-line.md", "| delivered V1 hard failure |"),
                        ("docs/architecture/phase4-implementation-spec.md", f"| `{EVENT}` |")]:
        assert "Claude answer" in text(path, start), path
