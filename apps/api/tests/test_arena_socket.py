"""Arena socket principal, Origin and per-principal limits (plan task 1.4, AC-1-4)."""

import asyncio
import json
import logging
import re
import socket
import threading
import time
from collections import defaultdict
from contextlib import suppress
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect
from websockets.client import ClientProtocol
from websockets.exceptions import ConnectionClosed
from websockets.frames import Close, Opcode
from websockets.sync.client import connect as connect_on_the_wire
from websockets.typing import Origin
from websockets.uri import parse_uri

from app.api.routes import arena
from app.core.arena_tickets import ARENA_PROTOCOL, ARENA_TICKET_TTL_SECONDS, issue_arena_ticket, verify_arena_ticket
from app.core.config import DEVELOPMENT_GUEST_TOKEN_SECRET, Settings, get_settings
from app.core.db import SessionLocal
from app.core.guest_tokens import GUEST_TOKEN_COOKIE, guest_csrf_for, issue_guest_token
from app.core.rate_limit import SlidingWindowLimiter
from app.core.structured_logging import FIELDS
from app.db_models import ArenaMatchRecord, ArenaProfile
from app.main import app
from app.services import arena_engine
from app.services.arena_engine import ArenaService
from app.services.guest_sessions import revoke_guest
from app.services.public_handles import public_handle

TRUSTED_ORIGIN = "http://localhost:3000"
# The internal id shapes of test_api.INTERNAL_ID_PATTERN (AC-1-3): none may reach another player.
INTERNAL_ID_PATTERN = re.compile(
    r"(?i)\b(?:acct|guest|player|arena|bot)[-_][0-9a-f]{6,}"
    r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
)

client = TestClient(app)


@pytest.fixture(autouse=True)
def arena_on(monkeypatch):
    settings = Settings(environment="development", arena_enabled=True, allowed_origins=[TRUSTED_ORIGIN])
    monkeypatch.setattr(arena, "get_settings", lambda: settings)
    # Fresh per-principal limits for each test, at the route's own values.
    monkeypatch.setattr(
        arena, "_connection_attempts", SlidingWindowLimiter(limit=arena.ARENA_CONNECTIONS_PER_MINUTE, window_seconds=60)
    )
    monkeypatch.setattr(
        arena, "_messages", SlidingWindowLimiter(limit=arena.ARENA_MESSAGES_PER_10_SECONDS, window_seconds=10)
    )
    return settings


def _guest_id() -> str:
    return f"guest-{uuid4().hex}"


def _ticket(user_id: str, provider: str = "guest", secret: str = DEVELOPMENT_GUEST_TOKEN_SECRET, now: int | None = None) -> str:
    return issue_arena_ticket(secret, user_id, provider, now=now)[0]


def _open(ticket: str | None = None, origin: str | None = TRUSTED_ORIGIN, query: str = "?mode=bot&display_name=Pilot", protocols=None):
    if protocols is None:
        protocols = [ARENA_PROTOCOL, ticket] if ticket else [ARENA_PROTOCOL]
    headers = {"origin": origin} if origin is not None else {}
    return client.websocket_connect(f"/arena/ws{query}", subprotocols=protocols, headers=headers)


def _close_code(**kwargs) -> int:
    # A rejected socket's first frame is its close. Reading only that frame means a broken check fails the
    # test instead of leaving it waiting on an open socket.
    try:
        with _open(**kwargs) as websocket:
            message = websocket.receive()
    except WebSocketDisconnect as closed_before_accept:
        return closed_before_accept.code
    assert message["type"] == "websocket.close", f"the socket stayed open: {message}"
    return message["code"]


def _profile_count(player_id: str) -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(ArenaProfile).where(ArenaProfile.player_id == player_id))


def _results(*player_ids: str) -> dict[str, list[str]]:
    # Each player's recorded match results.
    results: dict[str, list[str]] = {player_id: [] for player_id in player_ids}
    with SessionLocal() as session:
        rows = session.execute(
            select(ArenaMatchRecord.player_id, ArenaMatchRecord.result).where(ArenaMatchRecord.player_id.in_(player_ids))
        ).all()
    for player_id, result in rows:
        results[player_id].append(result)
    return results


def _profile_standing(player_id: str) -> tuple[int, int, int, int]:
    with SessionLocal() as session:
        profile = session.scalars(select(ArenaProfile).where(ArenaProfile.player_id == player_id)).one()
        return profile.xp, profile.matches_played, profile.wins, profile.skill_rating


def _answer_for(challenge: dict) -> str:
    if challenge["options"]:
        return challenge["options"][0]
    prompt = challenge["prompt"].lower()
    if "softmax" in prompt:
        return "np.exp(shifted).sum()"
    if "optimizer" in prompt:
        return "step()"
    if "reward" in prompt:
        return "reward"
    return "target_network"


@pytest.mark.parametrize(
    "protocols",
    [[], [ARENA_PROTOCOL], [ARENA_PROTOCOL, "at1.not-a-ticket"], ["at1.only-a-ticket"]],
    ids=["no-subprotocol", "protocol-without-ticket", "malformed-ticket", "ticket-without-protocol"],
)
def test_socket_without_a_valid_ticket_closes_with_4401(protocols):
    assert _close_code(protocols=protocols) == 4401


def test_socket_with_two_tickets_closes_with_4401():
    first, second = _ticket(_guest_id()), _ticket(_guest_id())
    assert _close_code(protocols=[ARENA_PROTOCOL, first, second]) == 4401


@pytest.mark.parametrize(
    "origin",
    ["https://untrusted.example", "null", "http://localhost:3000.untrusted.example", None],
    ids=["foreign", "opaque", "lookalike", "missing"],
)
def test_socket_from_an_untrusted_or_missing_origin_closes_with_4403(origin):
    guest_id = _guest_id()
    ticket = _ticket(guest_id)

    assert _close_code(ticket=ticket, origin=origin) == 4403
    assert _profile_count(guest_id) == 0
    # The Origin is checked before the ticket is spent, so a hostile page cannot burn a learner's ticket.
    with _open(ticket=ticket) as websocket:
        assert websocket.receive_json()["type"] == "connected"


def test_forged_expired_future_and_foreign_key_tickets_close_with_4401():
    guest_id = _guest_id()
    now = int(time.time())
    valid = _ticket(guest_id)
    forged = valid[:-1] + ("0" if valid[-1] != "0" else "1")
    expired = _ticket(guest_id, now=now - ARENA_TICKET_TTL_SECONDS - 5)
    future = _ticket(guest_id, now=now + 600)
    foreign = _ticket(guest_id, secret="another-deployment-secret-of-sufficient-length")

    for ticket in (forged, expired, future, foreign):
        assert _close_code(ticket=ticket) == 4401
    assert _profile_count(guest_id) == 0


def test_a_ticket_opens_one_socket_only():
    ticket = _ticket(_guest_id())
    with _open(ticket=ticket) as websocket:
        assert websocket.receive_json()["type"] == "connected"

    assert _close_code(ticket=ticket) == 4401


def test_a_revoked_guest_ticket_closes_with_4401():
    guest_id = _guest_id()
    ticket = _ticket(guest_id)
    with SessionLocal() as session:
        revoke_guest(session, guest_id, "task 1.4 test")

    assert _close_code(ticket=ticket) == 4401
    assert _profile_count(guest_id) == 0


def test_the_player_is_the_ticket_principal_not_a_client_asserted_id():
    guest_id = _guest_id()
    victim = f"arena-victim-{uuid4().hex[:8]}"

    with _open(ticket=_ticket(guest_id), query=f"?mode=bot&player_id={victim}&display_name=Pilot") as websocket:
        connected = websocket.receive_json()

    with SessionLocal() as session:
        assert connected["public_handle"] == public_handle(session, guest_id)
    assert "player_id" not in connected
    assert _profile_count(guest_id) == 1
    assert _profile_count(victim) == 0


def test_bot_match_streams_rounds_and_sends_no_internal_id():
    guest_id = _guest_id()
    with _open(ticket=_ticket(guest_id)) as websocket:
        assert websocket.accepted_subprotocol == ARENA_PROTOCOL
        raw = [websocket.receive_text() for _ in range(3)]
        connected, match_found, challenge = (json.loads(text) for text in raw)
        assert [connected["type"], match_found["type"], challenge["type"]] == ["connected", "match_found", "challenge"]
        websocket.send_json({"type": "answer", "answer": _answer_for(challenge["challenge"])})
        raw.append(websocket.receive_text())
        round_result = json.loads(raw[-1])

    assert round_result["type"] == "round_result"
    assert round_result["correct_answer"]
    assert {player["public_handle"] for player in round_result["players"]} == {connected["public_handle"], "arena-bot"}
    for text in raw:
        assert guest_id not in text
        assert INTERNAL_ID_PATTERN.search(text) is None, text


class _ServerSocket:
    """The server side of one Arena socket, as the service sees it. As with uvicorn's, a send waits until the opening
    handshake has completed; after that, the send of whichever task runs first goes out first. A send of the frame type
    named by `stall` waits until `resume` is set, as a send to a slow client does. With `yields`, every send lets the
    other ready tasks run first, as a send to a busy transport does. Once closed, a send fails."""

    def __init__(self, handshake_done: bool = True, yields: bool = False):
        self.state = SimpleNamespace()
        self.handshake = asyncio.Event()
        if handshake_done:
            self.handshake.set()
        self.yields = yields
        self.sending = asyncio.Event()
        self.stall: str | None = None
        self.stalled = asyncio.Event()
        self.resume = asyncio.Event()
        self.attempts = 0
        self.frames: list[dict] = []
        self.close_code: int | None = None

    async def send_json(self, payload: dict) -> None:
        self.attempts += 1
        self.sending.set()
        if self.yields:
            await asyncio.sleep(0)
        await self.handshake.wait()
        if payload["type"] == self.stall:
            self.stalled.set()
            await self.resume.wait()
        if self.close_code is not None:
            raise RuntimeError("The socket is closed.")
        self.frames.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_code = code

    def types(self) -> list[str]:
        return [frame["type"] for frame in self.frames]


class _SlowClose(_ServerSocket):
    """A socket whose close waits until `close_done` is set, as uvicorn's waits for the client's closing handshake."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.closing = asyncio.Event()
        self.close_done = asyncio.Event()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_code = code
        self.closing.set()
        await self.close_done.wait()


async def _settle() -> None:
    # Every other task of the service runs to its end (a cancelled round timer included).
    others = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    await asyncio.wait_for(asyncio.gather(*others, return_exceptions=True), WIRE_TIMEOUT_SECONDS)


async def _until(condition) -> None:
    # Lets the service's tasks run until the condition holds, or fails the test after a timeout.
    async def poll() -> None:
        while not condition():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), WIRE_TIMEOUT_SECONDS)


async def _never_answers(self, match_id: str, round_number: int, bot_player_id: str) -> None:
    # A bot that answers only after the round has ended: every round ends by its timer.
    return None


def _round_ends_on_cue(monkeypatch) -> dict[int, asyncio.Event]:
    # Each round's timer fires when the test sets that round's event, still in the timer's own task.
    cues: dict[int, asyncio.Event] = defaultdict(asyncio.Event)

    async def round_timeout(self, match_id: str, round_number: int) -> None:
        await cues[round_number].wait()
        await self._finalize_round(match_id, round_number)

    monkeypatch.setattr(ArenaService, "_round_timeout", round_timeout)
    return cues


async def _rated_match(service: ArenaService) -> tuple[str, _ServerSocket, str, _ServerSocket]:
    # Two ranked players whose first challenge has reached both, level on score: the forfeit's penalty decides the winner.
    first_id, second_id = _guest_id(), _guest_id()
    first, second = _ServerSocket(), _ServerSocket()
    await service.connect(first, first_id, "Pilot", "ranked")
    await service.connect(second, second_id, "Pilot", "ranked")
    await _until(lambda: "challenge" in first.types() and "challenge" in second.types())
    for player in next(iter(service._matches.values())).players.values():
        player.score = 500
    return first_id, first, second_id, second


def test_a_newcomer_hears_connected_and_match_found_before_any_frame_another_task_sends_it():
    # The interleaving behind a CI failure, forced. The newcomer's connect matches it with the queued player, then
    # waits for its handshake to send `connected`. The handshake completes, but the queued player's handler is
    # runnable first: it leaves, and on main the frame its leave decided (then a forfeit's `match_complete`) reached the
    # newcomer before its connect resumed. Round 1's challenge has not reached the newcomer yet, so the match is void.
    departing_id, newcomer_id = _guest_id(), _guest_id()

    async def interleave() -> list[str]:
        service = ArenaService()
        departing, newcomer = _ServerSocket(), _ServerSocket(handshake_done=False)
        await service.connect(departing, departing_id, "Pilot", "ranked")
        joining = asyncio.create_task(service.connect(newcomer, newcomer_id, "Pilot", "ranked"))
        await newcomer.sending.wait()
        newcomer.handshake.set()
        await service.disconnect(departing_id, departing)
        await joining
        await _settle()
        return newcomer.types()

    assert asyncio.run(interleave()) == ["connected", "match_found", "challenge", "queue_status"]


@pytest.mark.parametrize(
    ("slow_frame", "frames"),
    [
        # The challenge never reached the slow player, so the match is void: the other player is queued again.
        ("challenge", ["connected", "match_found", "challenge", "queue_status"]),
        ("round_result", ["connected", "match_found", "challenge", "round_result", "match_complete"]),
    ],
)
def test_a_frame_decided_later_never_overtakes_one_decided_before_it(monkeypatch, slow_frame, frames):
    # A frame for the first player's socket is slow: the round's challenge, or the round's result once both players
    # have answered. That player leaves meanwhile; what the leave decides reaches the second player after that frame.
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    slow_id, other_id = _guest_id(), _guest_id()

    async def interleave() -> list[str]:
        service = ArenaService()
        slow, other = _ServerSocket(), _ServerSocket()
        slow.stall = slow_frame
        await service.connect(slow, slow_id, "Pilot", "ranked")
        await service.connect(other, other_id, "Pilot", "ranked")
        answering = None
        if slow_frame == "round_result":
            await _until(lambda: "challenge" in slow.types() and "challenge" in other.types())
            await service.handle_message(slow_id, {"type": "answer", "answer": "a"})
            answering = asyncio.create_task(service.handle_message(other_id, {"type": "answer", "answer": "b"}))
        await _until(slow.stalled.is_set)
        await service.disconnect(slow_id, slow)
        slow.resume.set()
        if answering is not None:
            await answering
        await _settle()
        return other.types()

    assert asyncio.run(interleave()) == frames


def test_a_replaced_socket_whose_send_fails_leaves_its_successor_registered():
    # A learner reconnects while the first socket still waits to send `connected`. The newer socket takes over and
    # closes the first; the first socket's send then fails. That socket gets no further send, and the newer one stays.
    player_id = _guest_id()

    async def interleave() -> tuple[dict, list[str], _ServerSocket]:
        service = ArenaService()
        first, second = _ServerSocket(handshake_done=False), _ServerSocket()
        connecting = asyncio.create_task(service.connect(first, player_id, "Pilot", "ranked"))
        await first.sending.wait()
        await service.connect(second, player_id, "Pilot", "ranked")
        first.handshake.set()
        await connecting
        return service.status(), second.types(), first

    status, second_types, first = asyncio.run(interleave())

    assert (first.close_code, first.attempts, first.frames) == (4409, 1, [])
    assert (status["connected_players"], status["queue_size"]) == (1, 1), status
    assert second_types[0] == "connected" and set(second_types[1:]) == {"queue_status"}, second_types


def test_a_connect_that_fails_sends_nothing_and_keeps_nothing_queued(monkeypatch):
    # The route closes such a socket with 4403; it never hears `connected`.
    async def refuse() -> tuple[list[dict], dict]:
        service = ArenaService()
        websocket = _ServerSocket()

        def unavailable(*args):
            raise HTTPException(status_code=409, detail="Arena principal is unavailable.")

        monkeypatch.setattr(service, "_build_bot_match", unavailable)
        with pytest.raises(HTTPException):
            await service.connect(websocket, _guest_id(), "Pilot", "bot")
        return websocket.frames, dict(service._outboxes)

    assert asyncio.run(refuse()) == ([], {})


def test_frames_a_cancelled_sender_leaves_queued_go_out_first_on_the_next_send():
    player_id = _guest_id()

    async def interleave() -> list[str]:
        service = ArenaService()
        websocket = _ServerSocket()
        await service.connect(websocket, player_id, "Pilot", "ranked")
        websocket.stall = "first"
        posted = [service._post(player_id, {"type": "first"}), service._post(player_id, {"type": "second"})]
        sending = asyncio.create_task(service._flush(posted))
        await websocket.stalled.wait()
        sending.cancel()
        with suppress(asyncio.CancelledError):
            await sending
        await service._flush([service._post(player_id, {"type": "third"})])
        return websocket.types()

    # `first` was in flight when its sender was cancelled; the rest keep their order.
    assert asyncio.run(interleave())[-2:] == ["second", "third"]


@pytest.mark.parametrize("how", ["leaves", "is-replaced"])
def test_a_socket_that_goes_takes_the_frames_a_cancelled_sender_left_for_it(how):
    player_id = _guest_id()

    async def interleave() -> dict:
        service = ArenaService()
        websocket = _ServerSocket()
        await service.connect(websocket, player_id, "Pilot", "ranked")
        websocket.stall = "first"
        posted = [service._post(player_id, {"type": "first"}), service._post(player_id, {"type": "second"})]
        sending = asyncio.create_task(service._flush(posted))
        await websocket.stalled.wait()
        sending.cancel()
        with suppress(asyncio.CancelledError):
            await sending
        if how == "is-replaced":
            successor = _ServerSocket()
            await service.connect(successor, player_id, "Pilot", "ranked")
            await _settle()  # The close runs in its own task.
            assert websocket.close_code == 4409
        await service.disconnect(player_id, websocket)
        return dict(service._outboxes)

    assert asyncio.run(interleave()) == {}


def test_a_send_in_flight_is_the_last_frame_of_a_socket_that_leaves():
    player_id = _guest_id()

    async def interleave() -> tuple[list[str], dict]:
        service = ArenaService()
        websocket = _ServerSocket()
        await service.connect(websocket, player_id, "Pilot", "ranked")
        websocket.stall = "first"
        posted = [service._post(player_id, {"type": "first"}), service._post(player_id, {"type": "second"})]
        sending = asyncio.create_task(service._flush(posted))
        await websocket.stalled.wait()
        await service.disconnect(player_id, websocket)
        websocket.resume.set()
        await sending  # The sender ends cleanly.
        return websocket.types(), dict(service._outboxes)

    types, outboxes = asyncio.run(interleave())

    assert types[-1] == "first" and "second" not in types, types
    assert outboxes == {}


def test_a_bot_match_whose_rounds_all_end_by_their_timer_runs_to_its_end(monkeypatch):
    # The timer's own task finalizes a round that times out and sends its result; that send must not end the match.
    monkeypatch.setattr(arena_engine, "ROUND_DURATION_SECONDS", 0.05)
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(ArenaService, "_bot_submit", _never_answers)

    async def play() -> list[str]:
        service = ArenaService()
        learner = _ServerSocket(yields=True)
        await service.connect(learner, _guest_id(), "Pilot", "bot")
        await _until(lambda: "match_complete" in learner.types())
        return learner.types()

    assert asyncio.run(play()) == ["connected", "match_found"] + ["challenge", "round_result"] * 5 + ["match_complete"]


def test_a_round_that_times_out_while_a_reconnecting_socket_handshakes_reaches_both_players(monkeypatch):
    # A learner reconnects mid-match, and the round times out while the new socket's opening handshake is still open.
    # The other player gets the result and the next round meanwhile; the new socket hears `connected` first, then the rest.
    cues = _round_ends_on_cue(monkeypatch)
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    player_id, other_id = _guest_id(), _guest_id()

    async def play() -> tuple[list[str], list[str], int | None]:
        service = ArenaService()
        old, other = _ServerSocket(), _ServerSocket(yields=True)
        await service.connect(old, player_id, "Pilot", "ranked")
        await service.connect(other, other_id, "Pilot", "ranked")
        await _until(lambda: "challenge" in other.types())
        new = _ServerSocket(handshake_done=False)
        connecting = asyncio.create_task(service.connect(new, player_id, "Pilot", "ranked"))
        await _until(new.sending.is_set)
        cues[1].set()
        await _until(lambda: other.types().count("challenge") == 2)
        new.handshake.set()
        await connecting
        await _until(lambda: len(new.types()) == 4)
        return new.types(), other.types(), old.close_code

    new_types, other_types, old_code = asyncio.run(play())

    assert other_types == ["connected", "match_found", "challenge", "round_result", "challenge"]
    assert new_types == ["connected", "match_found", "round_result", "challenge"]
    assert old_code == 4409


def test_a_slow_player_at_a_round_end_holds_neither_the_match_nor_the_other_player(monkeypatch):
    # Round 1 times out while the first player's socket is slow to take its result. The other player still gets the
    # result and round 2, and once the slow socket catches up, it gets every frame in order, the one in flight included.
    monkeypatch.setattr(arena_engine, "ROUND_DURATION_SECONDS", 0.05)
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    slow_id, other_id = _guest_id(), _guest_id()

    async def play() -> tuple[list[str], list[str]]:
        service = ArenaService()
        slow, other = _ServerSocket(), _ServerSocket()
        slow.stall = "round_result"
        await service.connect(slow, slow_id, "Pilot", "ranked")
        await service.connect(other, other_id, "Pilot", "ranked")
        await _until(slow.stalled.is_set)
        await _until(lambda: other.types().count("challenge") == 2)
        slow.resume.set()
        await _until(lambda: "match_complete" in slow.types() and "match_complete" in other.types())
        return slow.types(), other.types()

    slow_types, other_types = asyncio.run(play())

    rounds = ["challenge", "round_result"] * 5 + ["match_complete"]
    assert slow_types[slow_types.index("match_found"):] == ["match_found"] + rounds
    assert other_types == ["connected", "match_found"] + rounds


def test_a_match_that_ends_before_its_challenge_reached_both_players_is_void():
    # The queued player's socket is slow: its match_found is still in flight when that player leaves. The match never
    # reached that player, so nothing is rated, and the newcomer, who already had round 1, is queued again.
    leaver_id, newcomer_id = _guest_id(), _guest_id()

    async def interleave() -> tuple[list[dict], dict]:
        service = ArenaService()
        leaver, newcomer = _ServerSocket(), _ServerSocket()
        await service.connect(leaver, leaver_id, "Pilot", "ranked")
        leaver.stall = "match_found"
        joining = asyncio.create_task(service.connect(newcomer, newcomer_id, "Pilot", "ranked"))
        await _until(leaver.stalled.is_set)
        await _until(lambda: "challenge" in newcomer.types())
        await service.disconnect(leaver_id, leaver)
        leaver.resume.set()
        await joining
        await _settle()
        return newcomer.frames, service.status()

    frames, status = asyncio.run(interleave())

    assert [frame["type"] for frame in frames] == ["connected", "match_found", "challenge", "queue_status"]
    assert (frames[-1]["position"], frames[-1]["queue_size"]) == (1, 1)
    assert (status["queue_size"], status["active_matches"]) == (1, 0), status
    assert _results(leaver_id, newcomer_id) == {leaver_id: [], newcomer_id: []}


def test_a_ranked_match_whose_last_round_ends_before_its_challenge_reached_both_players_is_void(monkeypatch):
    # The slow player's socket is still taking round 1's challenge when round 5 ends; the other player has had all five
    # rounds meanwhile. The match never reached the slow player, so it is void: nobody is rated, and both are queued
    # again, which matches them with each other. Once the slow socket catches up, it takes the void match's frames in
    # order, then the new match's; that match has reached both players, so it is rated.
    monkeypatch.setattr(arena_engine, "ROUND_DURATION_SECONDS", 0.05)
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    slow_id, other_id = _guest_id(), _guest_id()
    rounds = ["challenge", "round_result"] * 5

    async def play() -> tuple[list[str], list[str]]:
        service = ArenaService()
        slow, other = _ServerSocket(), _ServerSocket()
        slow.stall = "challenge"
        await service.connect(slow, slow_id, "Pilot", "ranked")
        await service.connect(other, other_id, "Pilot", "ranked")
        await _until(lambda: len(other.types()) > len(rounds) + 2)
        # The first match is over, and the slow socket is still taking its first challenge.
        assert other.types()[: len(rounds) + 3] == ["connected", "match_found"] + rounds + ["match_found"]
        assert slow.types()[-1] == "match_found" and "challenge" not in slow.types(), slow.types()
        assert _results(slow_id, other_id) == {slow_id: [], other_id: []}
        assert _profile_standing(slow_id) == _profile_standing(other_id) == (0, 0, 0, 1000)
        slow.resume.set()
        await _until(lambda: "match_complete" in slow.types() and "match_complete" in other.types())
        return slow.types(), other.types()

    slow_types, other_types = asyncio.run(play())

    both_matches = ["match_found"] + rounds + ["match_found"] + rounds + ["match_complete"]
    assert other_types == ["connected"] + both_matches
    assert slow_types[slow_types.index("match_found"):] == both_matches
    assert _results(slow_id, other_id) == {slow_id: ["draw"], other_id: ["draw"]}


def test_a_player_waiting_when_such_a_match_ends_is_matched_with_the_player_the_match_reached(monkeypatch):
    # As above, but a third player has been waiting since round 1. The other player goes back to the front of the queue
    # and the slow player to its back, so the waiting player is matched with the other player, and the slow player waits.
    monkeypatch.setattr(arena_engine, "ROUND_DURATION_SECONDS", 0.05)
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    slow_id, other_id, waiting_id = _guest_id(), _guest_id(), _guest_id()
    rounds = ["challenge", "round_result"] * 5

    async def play() -> list[dict]:
        service = ArenaService()
        slow, other, waiting = _ServerSocket(), _ServerSocket(), _ServerSocket()
        slow.stall = "challenge"
        await service.connect(slow, slow_id, "Pilot", "ranked")
        await service.connect(other, other_id, "Pilot", "ranked")
        await _until(slow.stalled.is_set)
        await service.connect(waiting, waiting_id, "Pilot", "ranked")
        await _until(lambda: len(other.types()) > len(rounds) + 2)
        assert other.types()[len(rounds) + 2] == "match_found"
        assert service._player_match.get(other_id) == service._player_match.get(waiting_id) is not None
        assert slow_id not in service._player_match
        assert _results(slow_id, other_id) == {slow_id: [], other_id: []}
        slow.resume.set()
        await _until(lambda: "queue_status" in slow.types())
        return slow.frames

    slow_frames = asyncio.run(play())

    slow_types = [frame["type"] for frame in slow_frames]
    assert slow_types[slow_types.index("match_found"):] == ["match_found"] + rounds + ["queue_status"]
    assert (slow_frames[-1]["position"], slow_frames[-1]["queue_size"]) == (1, 1)


def test_a_bot_match_whose_learner_is_slow_to_take_its_first_challenge_ends_as_before_and_queues_no_one(monkeypatch):
    # A bot match rates no learner against another, so the rule above is for ranked matches only. This one ends after its
    # last round as it always has, with a result for its learner, and never puts that learner in the ranked queue.
    monkeypatch.setattr(arena_engine, "ROUND_DURATION_SECONDS", 0.05)
    monkeypatch.setattr(arena_engine, "ROUND_ADVANCE_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(ArenaService, "_bot_submit", _never_answers)
    learner_id = _guest_id()

    async def play() -> list[str]:
        service = ArenaService()
        learner = _ServerSocket()
        learner.stall = "challenge"
        await service.connect(learner, learner_id, "Pilot", "bot")
        await _until(lambda: service.status()["active_matches"] == 0)
        assert service.status()["queue_size"] == 0, service.status()
        learner.resume.set()
        await _until(lambda: "match_complete" in learner.types())
        await _settle()
        return learner.types()

    assert asyncio.run(play()) == ["connected", "match_found"] + ["challenge", "round_result"] * 5 + ["match_complete"]
    assert len(_results(learner_id)[learner_id]) == 1


def test_the_other_player_of_a_void_match_is_matched_at_once_with_a_player_waiting_meanwhile():
    leaver_id, newcomer_id, waiting_id = _guest_id(), _guest_id(), _guest_id()

    async def interleave() -> tuple[list[str], list[str]]:
        service = ArenaService()
        leaver, newcomer, waiting = _ServerSocket(), _ServerSocket(), _ServerSocket()
        await service.connect(leaver, leaver_id, "Pilot", "ranked")
        leaver.stall = "match_found"
        joining = asyncio.create_task(service.connect(newcomer, newcomer_id, "Pilot", "ranked"))
        await _until(lambda: leaver.stalled.is_set() and "challenge" in newcomer.types())
        await service.connect(waiting, waiting_id, "Pilot", "ranked")
        await service.disconnect(leaver_id, leaver)
        leaver.resume.set()
        await joining
        await _until(lambda: newcomer.types().count("challenge") == 2 and "challenge" in waiting.types())
        return newcomer.types(), waiting.types()

    newcomer_types, waiting_types = asyncio.run(interleave())

    assert newcomer_types == ["connected", "match_found", "challenge", "match_found", "challenge"]
    assert waiting_types[0] == "connected" and waiting_types[-2:] == ["match_found", "challenge"], waiting_types
    assert set(waiting_types[1:-2]) == {"queue_status"}, waiting_types


def test_a_player_whose_socket_takes_no_frame_leaves_before_the_route_sees_it():
    # The queued player's connection broke, and the route has not seen it yet. That player's match_found fails, so
    # the player has left: the match is void, and the newcomer is queued again.
    dead_id, newcomer_id = _guest_id(), _guest_id()

    async def interleave() -> tuple[list[str], dict]:
        service = ArenaService()
        dead, newcomer = _ServerSocket(), _ServerSocket()
        await service.connect(dead, dead_id, "Pilot", "ranked")
        dead.close_code = 1006
        await service.connect(newcomer, newcomer_id, "Pilot", "ranked")
        await _until(lambda: len(newcomer.types()) >= 3)
        return newcomer.types(), service.status()

    types, status = asyncio.run(interleave())

    assert types == ["connected", "match_found", "queue_status"]
    assert (status["connected_players"], status["queue_size"], status["active_matches"]) == (1, 1, 0), status
    assert _results(dead_id, newcomer_id) == {dead_id: [], newcomer_id: []}


def test_a_match_every_player_leaves_with_1012_is_dropped_unrated():
    # What a server shutdown does: uvicorn reports 1012 (Service Restart) to every socket.
    async def interleave() -> tuple[str, str, list[str], list[str], dict]:
        service = ArenaService()
        first_id, first, second_id, second = await _rated_match(service)
        await service.disconnect(first_id, first, close_code=1012)
        await service.disconnect(second_id, second, close_code=1012)
        await _settle()  # No hold is left running.
        return first_id, second_id, first.types(), second.types(), service.status()

    first_id, second_id, first_types, second_types, status = asyncio.run(interleave())

    assert "match_complete" not in first_types + second_types
    assert (status["connected_players"], status["active_matches"]) == (0, 0), status
    assert _results(first_id, second_id) == {first_id: [], second_id: []}


def test_a_lone_1012_leave_from_a_rated_match_is_a_forfeit_once_its_hold_expires(monkeypatch):
    # A client can send 1012 itself; with no second 1012 leave, it is an ordinary forfeit, after the hold.
    monkeypatch.setattr(arena_engine, "RESTART_HOLD_SECONDS", 0.2)

    async def interleave() -> tuple[str, str, list[str], list[str]]:
        service = ArenaService()
        leaver_id, leaver, stayer_id, stayer = await _rated_match(service)
        await service.disconnect(leaver_id, leaver, close_code=1012)
        during_hold = stayer.types()
        await _until(lambda: "match_complete" in stayer.types())
        return leaver_id, stayer_id, during_hold, stayer.types()

    leaver_id, stayer_id, during_hold, stayer_types = asyncio.run(interleave())

    assert "match_complete" not in during_hold
    assert stayer_types[-1] == "match_complete"
    assert _results(leaver_id, stayer_id) == {leaver_id: ["loss"], stayer_id: ["win"]}


def test_a_player_back_within_a_1012_hold_plays_on(monkeypatch):
    monkeypatch.setattr(arena_engine, "RESTART_HOLD_SECONDS", 0.2)

    async def interleave() -> tuple[str, str, list[str], list[str], dict]:
        service = ArenaService()
        leaver_id, leaver, stayer_id, stayer = await _rated_match(service)
        await service.disconnect(leaver_id, leaver, close_code=1012)
        back = _ServerSocket()
        await service.connect(back, leaver_id, "Pilot", "ranked")
        await asyncio.sleep(0.4)  # Past the hold.
        return leaver_id, stayer_id, back.types(), stayer.types(), service.status()

    leaver_id, stayer_id, back_types, stayer_types, status = asyncio.run(interleave())

    assert back_types == ["connected", "match_found"]
    assert "match_complete" not in stayer_types
    assert status["active_matches"] == 1
    assert _results(leaver_id, stayer_id) == {leaver_id: [], stayer_id: []}


def test_a_held_1012_leave_that_another_leave_follows_is_the_forfeit():
    # The other player then leaves otherwise, so the server is not shutting down: the held player left first.
    async def interleave() -> tuple[str, str]:
        service = ArenaService()
        held_id, held, other_id, other = await _rated_match(service)
        await service.disconnect(held_id, held, close_code=1012)
        await service.disconnect(other_id, other, close_code=1000)
        await _settle()  # The hold ended with the match.
        return held_id, other_id

    held_id, other_id = asyncio.run(interleave())

    assert _results(held_id, other_id) == {held_id: ["loss"], other_id: ["win"]}


def test_a_send_that_fails_during_a_shutdown_rates_nothing():
    # A rated match waits for the route's report of a socket whose send failed: that report carries the close code.
    async def interleave() -> tuple[str, str, list[str]]:
        service = ArenaService()
        first_id, first, second_id, second = await _rated_match(service)
        first.close_code = 1012
        await service._flush([service._post(first_id, {"type": "frame_during_shutdown"})])
        await service.disconnect(first_id, first, close_code=1012)
        await service.disconnect(second_id, second, close_code=1012)
        await _settle()
        return first_id, second_id, second.types()

    first_id, second_id, second_types = asyncio.run(interleave())

    assert "match_complete" not in second_types
    assert _results(first_id, second_id) == {first_id: [], second_id: []}


def test_a_reconnect_neither_waits_for_nor_is_delayed_by_the_close_of_the_socket_it_replaced():
    # The replaced socket's closing handshake never ends here. The reconnect still returns at once, and the match it
    # starts reaches both players.
    player_id, beaten_id, waiting_id = _guest_id(), _guest_id(), _guest_id()

    async def interleave() -> tuple[list[str], list[str], bool, int | None]:
        service = ArenaService()
        old, beaten = _SlowClose(), _ServerSocket()
        await service.connect(old, player_id, "Pilot", "ranked")
        await service.connect(beaten, beaten_id, "Pilot", "ranked")
        await _until(lambda: "challenge" in old.types() and "challenge" in beaten.types())
        await service.disconnect(beaten_id, beaten)  # The player stays connected, in no queue or match.
        waiting = _ServerSocket()
        await service.connect(waiting, waiting_id, "Pilot", "ranked")
        new = _ServerSocket()
        await asyncio.wait_for(service.connect(new, player_id, "Pilot", "ranked"), WIRE_TIMEOUT_SECONDS)
        await _until(lambda: "challenge" in new.types() and "challenge" in waiting.types())
        still_closing = old.closing.is_set() and not old.close_done.is_set()
        # The service holds the close's task until it ends.
        tracked = sum(not task.done() for task in service._background)
        old.close_done.set()
        return new.types(), waiting.types(), still_closing, tracked, old.close_code

    new_types, waiting_types, still_closing, tracked, old_code = asyncio.run(interleave())

    assert new_types == ["connected", "match_found", "challenge"]
    assert waiting_types[-2:] == ["match_found", "challenge"]
    assert (still_closing, tracked, old_code) == (True, 1, 4409)


def test_the_closes_a_connect_starts_have_begun_when_it_returns(monkeypatch):
    # A connect never waits for a close to end (above), but the closes it starts begin before it returns: a socket whose
    # close does not suspend is closed by then. Phase 8's privacy test relies on it for an erased player still queued.
    replaced_id, stale_id, next_id = _guest_id(), _guest_id(), _guest_id()
    ranked_player = ArenaService._ranked_player

    def unavailable_when_stale(self, player_id: str, *, create_missing: bool):
        if player_id == stale_id:
            raise arena_engine._UnavailableArenaPlayer(player_id)
        return ranked_player(self, player_id, create_missing=create_missing)

    async def replace() -> int | None:
        service = ArenaService()
        replaced = _ServerSocket()
        await service.connect(replaced, replaced_id, "Pilot", "ranked")
        await service.connect(_ServerSocket(), replaced_id, "Pilot", "ranked")
        return replaced.close_code

    async def drop_the_stale_player() -> tuple[int | None, list[str]]:
        service = ArenaService()
        stale = _ServerSocket()
        await service.connect(stale, stale_id, "Pilot", "ranked")
        monkeypatch.setattr(ArenaService, "_ranked_player", unavailable_when_stale)
        newcomer = _ServerSocket()
        await service.connect(newcomer, next_id, "Pilot", "ranked")
        return stale.close_code, newcomer.types()

    assert asyncio.run(replace()) == 4409
    assert asyncio.run(drop_the_stale_player()) == (4403, ["connected", "queue_status", "queue_status"])


def test_a_connect_that_fails_after_replacing_a_socket_closes_it_and_keeps_neither(monkeypatch):
    player_id = _guest_id()

    async def refuse() -> tuple[int | None, list[dict], dict, dict]:
        service = ArenaService()
        first, second = _ServerSocket(), _ServerSocket()
        await service.connect(first, player_id, "Pilot", "ranked")

        def unavailable(*args):
            raise HTTPException(status_code=409, detail="Arena principal is unavailable.")

        monkeypatch.setattr(service, "_build_bot_match", unavailable)
        with pytest.raises(HTTPException):
            await service.connect(second, player_id, "Pilot", "bot")
        await _settle()
        return first.close_code, second.frames, service.status(), dict(service._outboxes)

    first_code, second_frames, status, outboxes = asyncio.run(refuse())

    assert first_code == 4409
    assert (second_frames, outboxes) == ([], {})
    assert (status["connected_players"], status["queue_size"]) == (0, 0), status


def test_a_close_that_fails_is_logged_with_its_code_and_no_identifier(caplog):
    player_id = _guest_id()

    class _BrokenClose(_ServerSocket):
        async def close(self, code: int = 1000, reason: str = "") -> None:
            raise RuntimeError(f"Synthetic close failure for {player_id}.")

    async def replace() -> None:
        service = ArenaService()
        await service.connect(_BrokenClose(), player_id, "Pilot", "ranked")
        await service.connect(_ServerSocket(), player_id, "Pilot", "ranked")
        await _settle()

    caplog.set_level(logging.WARNING, logger=arena_engine.__name__)
    asyncio.run(replace())

    records = [record for record in caplog.records if record.name == arena_engine.__name__]
    assert len(records) == 1, [record.getMessage() for record in records]
    # A registered event with a constant message: the close code and the exception's class, never its text.
    fields = getattr(records[0], FIELDS, None)
    assert fields == {"event": "arena.close_failed", "close_code": 4409, "error": "RuntimeError"}, fields
    assert player_id not in records[0].getMessage() + json.dumps(fields)


def test_connected_is_a_new_socket_s_first_frame_while_the_socket_it_replaced_closes():
    player_id = _guest_id()

    async def interleave() -> list[str]:
        service = ArenaService()
        old, new = _SlowClose(), _ServerSocket()
        await service.connect(old, player_id, "Pilot", "ranked")
        connecting = asyncio.create_task(service.connect(new, player_id, "Pilot", "ranked"))
        await _until(old.closing.is_set)
        # Another task decides a frame for the principal while the old socket's closing handshake runs.
        await service._flush([service._post(player_id, {"type": "other_task_frame"})])
        old.close_done.set()
        await connecting
        return new.types()

    types = asyncio.run(interleave())

    assert types[0] == "connected" and types[-1] == "other_task_frame", types


def test_a_display_name_is_trimmed_and_never_defaults_to_the_player_id():
    guest_id = _guest_id()
    with _open(ticket=_ticket(guest_id), query="?mode=bot&display_name=" + "N" * 80) as websocket:
        assert websocket.receive_json()["display_name"] == "N" * arena.ARENA_DISPLAY_NAME_MAX_LENGTH
    other_id = _guest_id()
    with _open(ticket=_ticket(other_id), query="?mode=bot") as websocket:
        assert websocket.receive_json()["display_name"] == "Challenger"

    with SessionLocal() as session:
        names = dict(session.execute(select(ArenaProfile.player_id, ArenaProfile.display_name).where(ArenaProfile.player_id.in_([guest_id, other_id]))).all())
    assert names == {guest_id: "N" * arena.ARENA_DISPLAY_NAME_MAX_LENGTH, other_id: "Challenger"}


def test_connection_attempts_are_limited_per_principal():
    guest_id = _guest_id()
    # An unsupported mode closes each socket right after it is counted, so no match is started.
    for _ in range(arena.ARENA_CONNECTIONS_PER_MINUTE):
        assert _close_code(ticket=_ticket(guest_id), query="?mode=unsupported") == 4400
    assert _close_code(ticket=_ticket(guest_id), query="?mode=unsupported") == 4429
    # The limit is per principal: another learner is unaffected.
    assert _close_code(ticket=_ticket(_guest_id()), query="?mode=unsupported") == 4400


def test_ticket_endpoint_binds_the_ticket_to_the_resolved_principal():
    user = f"arena-ticket-{uuid4().hex[:8]}"
    response = client.post("/arena/ticket", headers={"x-demo-user": user, "x-demo-role": "learner"})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["protocol"] == ARENA_PROTOCOL and body["expires_in"] == ARENA_TICKET_TTL_SECONDS
    ticket = verify_arena_ticket(body["ticket"], arena.get_settings())
    assert (ticket.user_id, ticket.provider) == (user, "demo")


def test_ticket_endpoint_issues_a_guest_ticket_through_the_csrf_and_origin_checks():
    guest_id = _guest_id()
    issued = int(time.time())
    token = issue_guest_token(DEVELOPMENT_GUEST_TOKEN_SECRET, guest_id, issued)
    csrf = guest_csrf_for(DEVELOPMENT_GUEST_TOKEN_SECRET, guest_id, issued)
    guest_client = TestClient(app)
    guest_client.cookies.set(GUEST_TOKEN_COOKIE, token)

    missing_csrf = guest_client.post("/arena/ticket", headers={"origin": TRUSTED_ORIGIN})
    response = guest_client.post("/arena/ticket", headers={"origin": TRUSTED_ORIGIN, "x-qcai-csrf": csrf})

    assert missing_csrf.status_code == 403
    assert response.status_code == 200
    ticket = verify_arena_ticket(response.json()["ticket"], arena.get_settings())
    assert (ticket.user_id, ticket.provider) == (guest_id, "guest")


def test_ticket_endpoint_refuses_without_a_principal_or_while_disabled(monkeypatch):
    app.dependency_overrides[get_settings] = lambda: Settings(
        environment="development", enable_demo_auth=False, allowed_origins=[TRUSTED_ORIGIN]
    )
    try:
        anonymous = client.post("/arena/ticket")
    finally:
        app.dependency_overrides.pop(get_settings, None)
    disabled = Settings(environment="development", arena_enabled=False, allowed_origins=[TRUSTED_ORIGIN])
    monkeypatch.setattr(arena, "get_settings", lambda: disabled)
    while_disabled = client.post("/arena/ticket", headers={"x-demo-user": f"arena-off-{uuid4().hex[:8]}"})

    assert anonymous.status_code == 401
    assert while_disabled.status_code == 403


def test_tickets_signed_with_the_previous_key_still_verify_during_rotation():
    rotated = Settings(
        environment="development",
        guest_token_secret="the-new-guest-token-secret-of-sufficient-length",
        guest_token_previous_secret=DEVELOPMENT_GUEST_TOKEN_SECRET,
    )
    ticket = _ticket(_guest_id(), secret=DEVELOPMENT_GUEST_TOKEN_SECRET)

    assert verify_arena_ticket(ticket, rotated) is not None
    assert verify_arena_ticket(ticket, Settings(environment="development", guest_token_secret=rotated.guest_token_secret)) is None


def test_own_profile_reads_create_nothing_and_carry_no_internal_id():
    guest_id = _guest_id()
    guest_client = TestClient(app)
    guest_client.cookies.set(GUEST_TOKEN_COOKIE, issue_guest_token(DEVELOPMENT_GUEST_TOKEN_SECRET, guest_id, int(time.time())))

    before = guest_client.get("/arena/me")
    assert (before.status_code, before.json()) == (200, None)
    with _open(ticket=_ticket(guest_id)) as websocket:
        websocket.receive_json()
    own = guest_client.get("/arena/me")

    assert own.status_code == 200
    assert "player_id" not in own.json()
    assert INTERNAL_ID_PATTERN.search(own.text) is None
    with SessionLocal() as session:
        assert own.json()["public_handle"] == public_handle(session, guest_id)


def test_leaderboard_never_shows_a_player_id_as_the_display_name():
    guest_id = _guest_id()
    with SessionLocal() as session:
        top_xp = (session.scalar(select(func.max(ArenaProfile.xp))) or 0) + 1000
        session.add(
            ArenaProfile(
                player_id=guest_id,
                display_name=guest_id,
                xp=top_xp,
                matches_played=1,
                wins=1,
                skill_rating=1000,
                adaptive_level=2,
            )
        )
        session.commit()

    response = client.get("/arena/leaderboard", params={"limit": 1})

    assert response.json()[0]["display_name"] == "Challenger"
    assert guest_id not in response.text


def test_sliding_window_limiter_counts_per_key_within_the_window():
    limiter = SlidingWindowLimiter(limit=2, window_seconds=10)

    assert [limiter.allow("a", now=0.0), limiter.allow("a", now=1.0), limiter.allow("a", now=2.0)] == [True, True, False]
    assert limiter.allow("b", now=2.0) is True
    assert limiter.allow("a", now=10.5) is True


class _ReleaseRecordingArena(ArenaService):
    """Records the socket's state each time the route takes its player out of the Arena."""

    def __init__(self, refuse_connect: bool):
        super().__init__()
        self.refuse_connect = refuse_connect
        self.released_while: list[str] = []

    async def connect(self, websocket, player_id, display_name, mode):
        if self.refuse_connect:
            raise HTTPException(status_code=409, detail="Arena principal is unavailable.")
        await super().connect(websocket, player_id, display_name, mode)

    async def disconnect(self, player_id, websocket, *args, **kwargs):
        self.released_while.append(websocket.application_state.name)
        await super().disconnect(player_id, websocket, *args, **kwargs)


@pytest.mark.parametrize(
    ("frames", "refuse_connect", "code"),
    [
        (["x" * (arena.ARENA_MAX_MESSAGE_BYTES + 1)], False, 1009),
        ([b"\x00\x01"], False, 1003),
        (["not json"], False, 1003),
        (["[1, 2]"], False, 1003),
        ([json.dumps({"type": "noop"})] * (arena.ARENA_MESSAGES_PER_10_SECONDS + 1), False, 4429),
        ([], True, 4403),
    ],
    ids=["oversized", "binary", "not-json", "not-an-object", "flood", "principal-unavailable"],
)
def test_the_player_leaves_the_arena_before_each_close_the_server_starts(monkeypatch, frames, refuse_connect, code):
    # Once, and while the socket is still open: a close takes a round trip, and the player must not be matchable meanwhile.
    service = _ReleaseRecordingArena(refuse_connect)
    monkeypatch.setattr(arena, "get_arena_service", lambda: service)
    with _open(ticket=_ticket(_guest_id()), query="?mode=ranked&display_name=Pilot") as websocket:
        for frame in frames:
            if isinstance(frame, bytes):
                websocket.send_bytes(frame)
            else:
                websocket.send_text(frame)
        message = websocket.receive()
        while message["type"] != "websocket.close":
            message = websocket.receive()

    assert message["code"] == code
    assert service.released_while == ["CONNECTED"]


def test_a_client_that_closes_its_ranked_socket_leaves_the_arena(monkeypatch):
    service = ArenaService()
    monkeypatch.setattr(arena, "get_arena_service", lambda: service)
    with _open(ticket=_ticket(_guest_id()), query="?mode=ranked&display_name=Pilot") as websocket:
        assert websocket.receive_json()["type"] == "connected"
        assert websocket.receive_json()["type"] == "queue_status"
    # The client closed its socket: the next ranked guest finds the queue empty.
    with _open(ticket=_ticket(_guest_id()), query="?mode=ranked&display_name=Pilot") as websocket:
        assert websocket.receive_json()["type"] == "connected"
        queued = websocket.receive_json()

    assert (queued["type"], queued.get("position"), queued.get("queue_size")) == ("queue_status", 1, 1), queued
    assert service.status()["connected_players"] == 0


# On the wire: a real uvicorn server and a real WebSocket client. The test client reports a close sent before
# accept as its code, but a real client then sees only an HTTP 403 handshake rejection (task 1.4 finding).


@pytest.fixture
def live_arena(monkeypatch):
    # The server's own Arena state: no queued player or match of another test can reach these sockets.
    service = ArenaService()
    monkeypatch.setattr(arena, "get_arena_service", lambda: service)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("The test uvicorn server did not start.")
        time.sleep(0.05)

    def shut_down() -> None:
        # As on SIGTERM: uvicorn closes every socket with 1012, waits for the handlers, then stops.
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "the test uvicorn server did not stop"

    yield SimpleNamespace(url=f"ws://127.0.0.1:{port}/arena/ws", shut_down=shut_down)
    shut_down()
    listener.close()


@pytest.fixture
def live_arena_url(live_arena):
    return live_arena.url


# Every read below has a timeout, so a socket that wrongly stays open fails the test rather than hanging it.
WIRE_TIMEOUT_SECONDS = 5


def _on_the_wire(base_url: str, protocols: list[str], origin: str | None = TRUSTED_ORIGIN, mode: str = "bot"):
    return connect_on_the_wire(
        f"{base_url}?mode={mode}&display_name=Pilot", origin=origin, subprotocols=protocols, open_timeout=WIRE_TIMEOUT_SECONDS
    )


def _wire_close_code(base_url: str, origin: str | None, protocols: list[str]) -> int:
    with _on_the_wire(base_url, protocols, origin) as websocket:
        # A rejected socket's first frame is its close.
        with pytest.raises(ConnectionClosed) as excinfo:
            websocket.recv(timeout=WIRE_TIMEOUT_SECONDS)
    return excinfo.value.rcvd.code


def _wait_until_the_server_released_every_socket() -> None:
    # The service's own count, read between sockets: no connect runs meanwhile, so the read races no queue change.
    deadline = time.monotonic() + WIRE_TIMEOUT_SECONDS
    while arena.get_arena_service().status()["connected_players"]:
        assert time.monotonic() < deadline, "the server never released a closed socket"
        time.sleep(0.01)


def _wire_close_code_after_sending(base_url: str, frames: list[str | bytes]) -> int:
    # Ranked mode with no opponent goes quiet after the queue status, so only a close can end the wait.
    with _on_the_wire(base_url, [ARENA_PROTOCOL, _ticket(_guest_id())], mode="ranked") as websocket:
        assert json.loads(websocket.recv(timeout=WIRE_TIMEOUT_SECONDS))["type"] == "connected"
        for frame in frames:
            websocket.send(frame)
        with pytest.raises(ConnectionClosed) as excinfo:
            for _ in range(5):
                websocket.recv(timeout=WIRE_TIMEOUT_SECONDS)
    # The next ranked guest of a test must find this one gone, never queued and matched with it.
    _wait_until_the_server_released_every_socket()
    return excinfo.value.rcvd.code


def _raw_ranked_guest(base_url: str, guest_id: str | None = None) -> tuple[ClientProtocol, socket.socket]:
    # A ranked guest on a plain socket, driven by websockets' sans-I/O client: the test decides what goes out, so
    # unlike a real client it can leave the server's close frame unanswered.
    uri = parse_uri(f"{base_url}?mode=ranked&display_name=Pilot")
    protocol = ClientProtocol(
        uri, origin=Origin(TRUSTED_ORIGIN), subprotocols=[ARENA_PROTOCOL, _ticket(guest_id or _guest_id())]
    )
    connection = socket.create_connection((uri.host, uri.port), timeout=WIRE_TIMEOUT_SECONDS)
    protocol.send_request(protocol.connect())
    connection.sendall(b"".join(protocol.data_to_send()))
    return protocol, connection


def _raw_frames_until(protocol: ClientProtocol, connection: socket.socket, done) -> list:
    # The frames received until one satisfies `done`. Never sends: a close frame stays unanswered.
    frames: list = []
    while not any(done(frame) for frame in frames):
        data = connection.recv(65536)
        assert data, "the server ended the connection"
        protocol.receive_data(data)
        frames.extend(event for event in protocol.events_received() if hasattr(event, "opcode"))
    return frames


def _is_text(kind: str):
    return lambda frame: frame.opcode is Opcode.TEXT and json.loads(frame.data)["type"] == kind


def _wire_frames_until(websocket, kinds: set[str]) -> list[dict]:
    # The frames received until one of a type in `kinds`, that frame included.
    frames = [json.loads(websocket.recv(timeout=WIRE_TIMEOUT_SECONDS))]
    while frames[-1]["type"] not in kinds:
        frames.append(json.loads(websocket.recv(timeout=WIRE_TIMEOUT_SECONDS)))
    return frames


def _wire_close_of(websocket) -> int:
    with pytest.raises(ConnectionClosed) as excinfo:
        for _ in range(10):
            websocket.recv(timeout=WIRE_TIMEOUT_SECONDS)
    return excinfo.value.rcvd.code


def test_on_the_wire_a_client_sees_4401_and_4403_after_an_accepted_handshake(live_arena_url, monkeypatch):
    assert _wire_close_code(live_arena_url, TRUSTED_ORIGIN, [ARENA_PROTOCOL]) == 4401
    assert _wire_close_code(live_arena_url, "https://untrusted.example", [ARENA_PROTOCOL, _ticket(_guest_id())]) == 4403
    disabled = Settings(environment="development", arena_enabled=False, allowed_origins=[TRUSTED_ORIGIN])
    monkeypatch.setattr(arena, "get_settings", lambda: disabled)
    assert _wire_close_code(live_arena_url, TRUSTED_ORIGIN, [ARENA_PROTOCOL, _ticket(_guest_id())]) == 4403


def test_on_the_wire_oversized_binary_and_non_object_messages_close_the_socket(live_arena_url):
    assert _wire_close_code_after_sending(live_arena_url, ["x" * (arena.ARENA_MAX_MESSAGE_BYTES + 1)]) == 1009
    assert _wire_close_code_after_sending(live_arena_url, [b"\x00\x01"]) == 1003
    assert _wire_close_code_after_sending(live_arena_url, ["not json"]) == 1003
    assert _wire_close_code_after_sending(live_arena_url, ["[1, 2]"]) == 1003


def test_on_the_wire_a_socket_the_server_closes_leaves_the_ranked_queue_before_the_close_handshake(live_arena_url):
    # The departing guest leaves the server's close frame unanswered, so the closing handshake stays open (as on a slow
    # network). A newcomer who connects meanwhile must find the queue empty: no match with a player already closed.
    protocol, connection = _raw_ranked_guest(live_arena_url)
    try:
        queued = _raw_frames_until(protocol, connection, _is_text("queue_status"))
        protocol.send_text(("x" * (arena.ARENA_MAX_MESSAGE_BYTES + 1)).encode())
        connection.sendall(b"".join(protocol.data_to_send()))
        closing = _raw_frames_until(protocol, connection, lambda frame: frame.opcode is Opcode.CLOSE)
        with _on_the_wire(live_arena_url, [ARENA_PROTOCOL, _ticket(_guest_id())], mode="ranked") as newcomer:
            first = json.loads(newcomer.recv(timeout=WIRE_TIMEOUT_SECONDS))
            second = json.loads(newcomer.recv(timeout=WIRE_TIMEOUT_SECONDS))
    finally:
        connection.close()

    queued_types = [json.loads(frame.data)["type"] for frame in queued]
    assert queued_types[0] == "connected" and set(queued_types[1:]) == {"queue_status"}, queued_types
    assert [Close.parse(frame.data).code for frame in closing if frame.opcode is Opcode.CLOSE] == [1009]
    assert first["type"] == "connected"
    assert (second["type"], second.get("position"), second.get("queue_size")) == ("queue_status", 1, 1), second


def test_on_the_wire_a_match_with_a_player_whose_own_close_is_still_open_is_void(live_arena_url):
    # A ranked guest closes its socket but holds the TCP connection, so the closing handshake stays open (as on a slow
    # network) and the server has not seen the guest leave. A newcomer is matched with that guest meanwhile; the match
    # never reaches the guest, so no result is recorded, and the newcomer is queued again.
    leaver_id, newcomer_id = _guest_id(), _guest_id()
    protocol, connection = _raw_ranked_guest(live_arena_url, leaver_id)
    try:
        _raw_frames_until(protocol, connection, _is_text("queue_status"))
        protocol.send_close(1001)
        connection.sendall(b"".join(protocol.data_to_send()))
        _raw_frames_until(protocol, connection, lambda frame: frame.opcode is Opcode.CLOSE)
        with _on_the_wire(live_arena_url, [ARENA_PROTOCOL, _ticket(newcomer_id)], mode="ranked") as newcomer:
            matched = _wire_frames_until(newcomer, {"match_found"})
            connection.close()  # The guest's TCP connection ends, and the server sees the guest go.
            after = _wire_frames_until(newcomer, {"queue_status", "match_complete"})
    finally:
        connection.close()

    assert [frame["type"] for frame in matched] == ["connected", "match_found"]
    assert (after[-1]["type"], after[-1].get("position"), after[-1].get("queue_size")) == ("queue_status", 1, 1), after
    assert _results(leaver_id, newcomer_id) == {leaver_id: [], newcomer_id: []}


def test_on_the_wire_a_server_shutdown_rates_no_match_it_interrupts(live_arena):
    first_id, second_id = _guest_id(), _guest_id()
    with _on_the_wire(live_arena.url, [ARENA_PROTOCOL, _ticket(first_id)], mode="ranked") as first:
        _wire_frames_until(first, {"queue_status"})
        with _on_the_wire(live_arena.url, [ARENA_PROTOCOL, _ticket(second_id)], mode="ranked") as second:
            # Both have the first challenge, so the match would be rated if it ended now by a leave.
            _wire_frames_until(first, {"challenge"})
            _wire_frames_until(second, {"challenge"})
            live_arena.shut_down()
            codes = [_wire_close_of(first), _wire_close_of(second)]

    assert codes == [1012, 1012]
    assert _results(first_id, second_id) == {first_id: [], second_id: []}
    assert _profile_standing(first_id) == _profile_standing(second_id) == (0, 0, 0, 1000)


class _FailingRelease(ArenaService):
    async def disconnect(self, player_id, websocket, *args, **kwargs):
        await super().disconnect(player_id, websocket, *args, **kwargs)
        raise RuntimeError("Synthetic failure while leaving the Arena.")


@pytest.mark.parametrize(
    ("frames", "code"),
    [
        (["x" * (arena.ARENA_MAX_MESSAGE_BYTES + 1)], 1009),
        ([json.dumps({"type": "noop"})] * (arena.ARENA_MESSAGES_PER_10_SECONDS + 1), 4429),
    ],
    ids=["closed", "rejected"],
)
def test_on_the_wire_the_socket_is_closed_even_when_leaving_the_arena_fails(live_arena_url, monkeypatch, frames, code):
    # The failure still reaches the server's own error handling, after the close.
    service = _FailingRelease()
    monkeypatch.setattr(arena, "get_arena_service", lambda: service)
    assert _wire_close_code_after_sending(live_arena_url, frames) == code


def test_on_the_wire_a_message_flood_closes_with_4429(live_arena_url):
    flood = [json.dumps({"type": "noop"})] * (arena.ARENA_MESSAGES_PER_10_SECONDS + 1)
    assert _wire_close_code_after_sending(live_arena_url, flood) == 4429


def test_on_the_wire_a_newer_socket_replaces_the_older_one_with_4409(live_arena_url):
    guest_id = _guest_id()
    with _on_the_wire(live_arena_url, [ARENA_PROTOCOL, _ticket(guest_id)]) as first:
        assert first.subprotocol == ARENA_PROTOCOL
        assert json.loads(first.recv(timeout=WIRE_TIMEOUT_SECONDS))["type"] == "connected"
        with _on_the_wire(live_arena_url, [ARENA_PROTOCOL, _ticket(guest_id)]) as second:
            with pytest.raises(ConnectionClosed) as excinfo:
                for _ in range(10):
                    first.recv(timeout=WIRE_TIMEOUT_SECONDS)
            connected = json.loads(second.recv(timeout=WIRE_TIMEOUT_SECONDS))
            # The newer socket takes over the principal's match.
            assert connected["type"] == "connected"
            assert json.loads(second.recv(timeout=WIRE_TIMEOUT_SECONDS))["type"] == "match_found"

    assert excinfo.value.rcvd.code == 4409
