"""An error the Claude API reports inside an open stream keeps the turn's hold; only a refused request is refunded.

The installed SDK turns a server-sent `error` event into an exception with the stream's own HTTP status, 200: a plain
APIStatusError whatever the event's type, never one of the named classes (they need a status of 400 to 499, or 529). By
then the provider may have billed tokens, so the reservation is kept, as for a 5xx, on both accounting paths: the daily
budget alone (budget.release) and the paid submission journal (owner.account, `uncertain`). The real SDK runs over an
in-process transport on a loopback URL; nothing leaves the process.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging

import anthropic
import httpx2
import pytest

from app.core.structured_logging import FIELDS
from app.gateway import claude_tutor
from test_claude_tutor import CLAUDE_TUTOR_MODEL, GROUNDED, QUESTION, MemoryBudget, MemoryTurns, _sdk_through_mock_transport, call
from test_provider_attempts import attempt_record, grounded_api, submission_key

__all__ = ["grounded_api"]  # the fixture this module's tests request

ERROR_TYPES = ("overloaded_error", "rate_limit_error", "api_error", "invalid_request_error", "authentication_error",
               "billing_error", "permission_error", "not_found_error", "timeout_error")
# What each status that ends the request before a stream opens has always done: (status, logged error, reservation kept).
BEFORE_THE_STREAM = [
    (400, "bad_request", False), (401, "authentication", False), (402, "status_402", False), (403, "permission_denied", False),
    (404, "not_found", False), (429, "rate_limited", False), (500, "status_500", True), (529, "status_529", True),
]
# What the day has already spent on other turns. A release stops at 0, so on an empty day a second one leaves no trace;
# here it takes from the others' spend.
OTHERS_SPEND = 1_000_000


def _error(error_type: str) -> dict:
    return {"type": "error", "error": {"type": error_type, "message": "test"}}


def _stream_with_error(error_type: str, *, started: bool = True) -> httpx2.Response:
    """A stream answered with HTTP 200 that ends with an error event, after the message has started or before."""
    events = [("message_start", {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": CLAUDE_TUTOR_MODEL, "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 800, "output_tokens": 1}}})] if started else []
    events.append(("error", _error(error_type)))
    body = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode("utf-8"))


class _Sdk:
    """The real SDK client answering every request with one response; `calls` counts them."""

    def __init__(self, response) -> None:
        self.calls = 0

        def handler(_request: httpx2.Request) -> httpx2.Response:
            self.calls += 1
            return response()

        self.factory = _sdk_through_mock_transport(handler)


def _logged(caplog) -> dict:
    (fields,) = [getattr(record, FIELDS) for record in caplog.records if getattr(record, FIELDS, {}).get("event") == "claude_tutor.call"]
    return fields


@pytest.mark.parametrize("started", [True, False], ids=["after-message-start", "first-event"])
@pytest.mark.parametrize("error_type", ERROR_TYPES)
def test_the_sdk_gives_an_error_event_the_stream_s_status_and_no_named_class(error_type, started):
    # The named `except` branches of claude_tutor._call refund: an SDK that raised one of them here would refund a stream
    # that may have been billed.
    client = _Sdk(lambda: _stream_with_error(error_type, started=started)).factory("test-key")
    with pytest.raises(anthropic.APIStatusError) as raised:
        with client.beta.messages.stream(model=CLAUDE_TUTOR_MODEL, max_tokens=1, messages=[{"role": "user", "content": "q"}]) as stream:
            stream.get_final_message()
    assert type(raised.value) is anthropic.APIStatusError
    assert (raised.value.status_code, raised.value.type) == (200, error_type)


@pytest.mark.parametrize("started", [True, False], ids=["after-message-start", "first-event"])
@pytest.mark.parametrize("error_type", ["overloaded_error", "rate_limit_error", "api_error", "invalid_request_error"])
def test_an_error_event_inside_an_open_stream_keeps_the_reservation(caplog, error_type, started):
    budget, turns = MemoryBudget(), MemoryTurns()
    sdk = _Sdk(lambda: _stream_with_error(error_type, started=started))
    with caplog.at_level(logging.INFO):
        assert call(sdk, budget=budget, turns=turns) is None
    assert sdk.calls == 1 and budget.spent == budget.reserved[0] > 0
    assert turns.counts == {"principal-1": 1} and turns.given_back == []
    fields = _logged(caplog)
    assert (fields["decision"], fields["reason"], fields["error"]) == ("none", "error", "status_200")


@pytest.mark.parametrize(("status", "error", "kept"), [*BEFORE_THE_STREAM, (304, "status_304", True)])
def test_only_a_refused_request_gives_its_reservation_back(caplog, status, error, kept):
    budget = MemoryBudget()
    budget.spent = OTHERS_SPEND
    sdk = _Sdk(lambda: httpx2.Response(status, json=_error("test_error")))
    with caplog.at_level(logging.INFO):
        assert call(sdk, budget=budget) is None
    assert sdk.calls == 1 and budget.spent - OTHERS_SPEND == (budget.reserved[0] if kept else 0) and budget.reserved[0] > 0
    assert _logged(caplog)["error"] == error


def _submit(grounded_api, monkeypatch, sdk: _Sdk):
    """One paid submission through the route, sent twice with the same key; the first reply and what was accounted."""
    client, provider = grounded_api
    monkeypatch.setattr(provider, "beta", sdk.factory("test-key").beta)
    key = submission_key()
    budget = claude_tutor.default_budget(GROUNDED)
    assert budget.reserve(OTHERS_SPEND)
    before = budget.snapshot()["spent_today"]
    replies = [client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": key}) for _ in range(2)]
    assert sdk.calls == 1, "the same submission was sent twice"
    assert [reply.status_code for reply in replies] == [replies[0].status_code] * 2
    principal, attempt, moves = attempt_record(key)
    turns = claude_tutor.PrincipalTurns(30)
    assert turns.storage.get(turns.key(principal, datetime.now(UTC))) == 1
    return replies[0], attempt, moves, budget.snapshot()["spent_today"] - before


def _is_held(reply, attempt, moves, spent) -> bool:
    state, settlement, slot, reserved, reported = attempt
    assert reply.status_code == 503 and "answer" not in reply.json()
    assert reply.headers["X-Tutor-Submission-Status"] == "new-submission-required"
    return ((state, settlement, slot, reported) == ("uncertain", "held", "counted", None)
            and moves == [("reserve", reserved, 1)] and spent == reserved > 0)


@pytest.mark.parametrize("error_type", ["overloaded_error", "rate_limit_error"])
def test_a_paid_submission_whose_stream_reports_an_error_keeps_its_hold(grounded_api, monkeypatch, error_type):
    assert _is_held(*_submit(grounded_api, monkeypatch, _Sdk(lambda: _stream_with_error(error_type))))


@pytest.mark.parametrize(("status", "kept"), [(status, kept) for status, _, kept in BEFORE_THE_STREAM])
def test_a_paid_submission_is_released_only_when_its_request_was_refused(grounded_api, monkeypatch, status, kept):
    outcome = _submit(grounded_api, monkeypatch, _Sdk(lambda: httpx2.Response(status, json=_error("test_error"))))
    if kept:
        assert _is_held(*outcome)
        return
    reply, (state, settlement, slot, reserved, reported), moves, spent = outcome
    assert reply.status_code == 200 and reply.json()["provider"] == "none"
    assert (state, settlement, slot, reported) == ("completed", "released", "counted", None)
    assert moves == [("release", -reserved, 0), ("reserve", reserved, 1)] and spent == 0 < reserved
