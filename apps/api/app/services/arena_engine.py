import asyncio
from collections import deque
import logging
import random
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, WebSocket
from sqlalchemy import select

from app.services.account_write_fence import lock_local_accounts
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.structured_logging import FIELDS
from app.db_models import ArenaMatchRecord, ArenaProfile
from app.schemas import ArenaLeaderboardEntry, ArenaProfileRead
from app.services.learner_record_lock import LearnerWriter, guard_order, phase8_writes_enabled
from app.services.public_handles import available_author, public_handles
from app.services.text_utils import sanitize_user_text


ROUND_COUNT = 5
ROUND_DURATION_SECONDS = 24
ROUND_ADVANCE_DELAY_SECONDS = 2.2
# Shown when a player gives no name. Never the player id, which is an internal identifier (R-03).
DEFAULT_DISPLAY_NAME = "Challenger"
BOT_PUBLIC_HANDLE = "arena-bot"
# Sent to a socket that a newer connection of the same principal replaced: one live socket per principal.
REPLACED_CLOSE_CODE = 4409
# What uvicorn reports to every socket when the server shuts down (Service Restart). A client can send it too.
SERVICE_RESTART_CLOSE_CODE = 1012
# How long a lone 1012 leave is held before it counts as a forfeit (see ArenaService.disconnect).
RESTART_HOLD_SECONDS = 15

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ArenaChallenge:
    id: str
    title: str
    topic: str
    difficulty: int
    kind: str
    scenario: str
    prompt: str
    options: list[str] = field(default_factory=list)
    accepted_answers: list[str] = field(default_factory=list)
    explanation: str = ""
    starter_code: str | None = None

    def to_client_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "topic": self.topic,
            "difficulty": self.difficulty,
            "kind": self.kind,
            "scenario": self.scenario,
            "prompt": self.prompt,
            "options": self.options,
            "starter_code": self.starter_code,
        }


CHALLENGE_BANK: list[ArenaChallenge] = [
    ArenaChallenge(
        id="qai-1",
        title="Hybrid Workflow Gatekeeper",
        topic="Quantum Systems",
        difficulty=1,
        kind="mcq",
        scenario="A portfolio-optimization team needs a compact quantum stage without replacing the classical pipeline.",
        prompt="Which architectural pattern best fits the source corpus?",
        options=[
            "Use a narrow quantum bottleneck inside a larger classical workflow",
            "Replace all preprocessing and post-processing with one variational circuit",
            "Avoid measurement and keep the model fully latent",
            "Skip routing and compilation analysis to preserve speedup claims",
        ],
        accepted_answers=["Use a narrow quantum bottleneck inside a larger classical workflow"],
        explanation="The course repeatedly argues for targeted quantum subroutines embedded inside larger classical systems.",
    ),
    ArenaChallenge(
        id="qai-2",
        title="Optimization Pressure",
        topic="Quantum Optimization",
        difficulty=2,
        kind="mcq",
        scenario="A logistics model must fit a constrained QUBO onto limited hardware.",
        prompt="Which step most directly reduces instance size before quantum execution?",
        options=[
            "Graph shrinking",
            "Increasing token overlap",
            "Removing the measurement stage",
            "Switching to a larger learning rate",
        ],
        accepted_answers=["Graph shrinking"],
        explanation="Graph shrinking is presented as a practical compression strategy for limited qubit budgets.",
    ),
    ArenaChallenge(
        id="qai-3",
        title="Stable Softmax Patch",
        topic="AI/ML",
        difficulty=2,
        kind="code",
        scenario="You need the missing line in a numerically stable softmax snippet.",
        prompt="Complete the missing expression after `shifted = logits - logits.max()`.",
        starter_code="probs = np.exp(shifted) / __________",
        accepted_answers=["np.exp(shifted).sum()", "exp(shifted).sum()"],
        explanation="The denominator in stable softmax is the sum of exponentiated shifted logits.",
    ),
    ArenaChallenge(
        id="qai-4",
        title="Routing Reality Check",
        topic="Quantum Hardware",
        difficulty=2,
        kind="mcq",
        scenario="A team claims algorithmic advantage but ignores sparse connectivity costs.",
        prompt="What practical effect can poor routing have?",
        options=[
            "It can add SWAP depth and destroy executable fidelity",
            "It removes the need for classical orchestration",
            "It guarantees thermodynamic advantage",
            "It automatically improves qubit coherence",
        ],
        accepted_answers=["It can add SWAP depth and destroy executable fidelity"],
        explanation="Routing overhead is treated as a physical systems bottleneck, not a cosmetic compiler concern.",
    ),
    ArenaChallenge(
        id="qai-5",
        title="Gradient Step",
        topic="AI/ML",
        difficulty=1,
        kind="code",
        scenario="A PyTorch training loop has already called `loss.backward()`.",
        prompt="Which call advances the optimizer?",
        starter_code="loss.backward()\noptimizer.__________",
        accepted_answers=["step()", "step"],
        explanation="`optimizer.step()` applies the update after gradients have been populated.",
    ),
    ArenaChallenge(
        id="qai-6",
        title="Kernel Placement",
        topic="Biomedical AI",
        difficulty=3,
        kind="mcq",
        scenario="A biomedical-imaging workflow wants a quantum contribution without replacing the entire model.",
        prompt="Where is the quantum component most plausibly placed?",
        options=[
            "As a kernel or compact feature transformation inside a classical pipeline",
            "As the only deployment-stage component",
            "Only after removing all regularization",
            "As a substitute for the data acquisition process",
        ],
        accepted_answers=["As a kernel or compact feature transformation inside a classical pipeline"],
        explanation="The practical application papers place the quantum role at a bounded, interpretable bottleneck.",
    ),
    ArenaChallenge(
        id="qai-7",
        title="Bellman Completion",
        topic="AI/ML",
        difficulty=3,
        kind="code",
        scenario="You are updating a Q-learning target.",
        prompt="Fill the missing token in `target = reward + gamma * max_next_q * (1 - done)`.",
        starter_code="target = ________ + gamma * max_next_q * (1 - done)",
        accepted_answers=["reward"],
        explanation="The immediate reward anchors the Bellman-style backup before discounted continuation.",
    ),
    ArenaChallenge(
        id="qai-8",
        title="Post-Quantum Urgency",
        topic="Cybersecurity",
        difficulty=3,
        kind="mcq",
        scenario="A security lead asks why post-quantum migration is urgent now rather than later.",
        prompt="Which argument best matches the industry-use-case lesson?",
        options=[
            "Store-now-decrypt-later risks make delayed migration dangerous",
            "Quantum networks eliminate all compliance obligations",
            "Classical cryptography has already failed everywhere",
            "Blockchains automatically become quantum-safe at runtime",
        ],
        accepted_answers=["Store-now-decrypt-later risks make delayed migration dangerous"],
        explanation="The lesson frames cybersecurity as a transition problem with present-day consequences.",
    ),
    ArenaChallenge(
        id="qai-9",
        title="QAOA Cost Layer",
        topic="Quantum Optimization",
        difficulty=4,
        kind="mcq",
        scenario="A candidate proposes the wrong gate family for the QAOA cost operator.",
        prompt="Which gates most naturally encode the cost Hamiltonian phase in a diagonal Ising/QUBO setting?",
        options=[
            "Z-rotation style phase operators",
            "Only Hadamard gates",
            "Measurement gates during state preparation",
            "Reset gates after every layer",
        ],
        accepted_answers=["Z-rotation style phase operators"],
        explanation="Diagonal cost Hamiltonians are typically represented through phase rotations in the computational basis.",
    ),
    ArenaChallenge(
        id="qai-10",
        title="Tensor Shape Guardrail",
        topic="AI/ML",
        difficulty=4,
        kind="code",
        scenario="A batch of 32 samples each has 128 features entering a dense layer.",
        prompt="What is the input tensor shape?",
        starter_code="shape = (____, ____)",
        accepted_answers=["32,128", "(32,128)", "32, 128", "(32, 128)"],
        explanation="The conventional batch-first shape is `(batch_size, feature_count)`.",
    ),
    ArenaChallenge(
        id="qai-11",
        title="Thermodynamic Framing",
        topic="Future Systems",
        difficulty=5,
        kind="mcq",
        scenario="An investor presentation talks only about runtime speedup.",
        prompt="What broader framing does the 2026 synthesis add?",
        options=[
            "Quantum advantage may also concern memory and energetic efficiency",
            "Hardware constraints no longer matter in advanced markets",
            "Thermodynamics replaces optimization completely",
            "All hybrid systems become end-to-end quantum models",
        ],
        accepted_answers=["Quantum advantage may also concern memory and energetic efficiency"],
        explanation="The future-facing material broadens advantage beyond speed into resource-efficiency arguments.",
    ),
    ArenaChallenge(
        id="qai-12",
        title="Target Update",
        topic="AI/ML",
        difficulty=5,
        kind="code",
        scenario="A reinforcement-learning system separates stable target evaluation from online updates.",
        prompt="Name the network copied periodically to stabilize TD targets.",
        starter_code="stable_values = __________(next_state)",
        accepted_answers=["target_network", "target_net", "target model", "target_model"],
        explanation="Target networks provide a slower-moving reference for temporal-difference updates.",
    ),
]


@dataclass
class MatchPlayer:
    player_id: str
    public_handle: str
    display_name: str
    adaptive_level: int
    websocket: WebSocket | None = None
    is_bot: bool = False
    score: int = 0
    correct_answers: int = 0
    submitted_answers: int = 0
    writer: LearnerWriter | None = None


@dataclass
class ArenaMatch:
    match_id: str
    mode: str
    players: dict[str, MatchPlayer]
    current_round: int = 0
    difficulty_band: int = 2
    used_challenge_ids: set[str] = field(default_factory=set)
    current_challenge: ArenaChallenge | None = None
    current_answers: dict[str, str] = field(default_factory=dict)
    current_answer_times: dict[str, float] = field(default_factory=dict)
    round_started_at: float = 0.0
    round_task: asyncio.Task | None = None
    # The match's challenge frames, and the players a send of one has reached. A ranked match that ends, by a leave or
    # after its last round, before a challenge has reached every human in it is void (see ArenaService._finish_match).
    challenge_frames: list[dict[str, Any]] = field(default_factory=list)
    challenged: set[str] = field(default_factory=set)
    # Players whose 1012 leave is held (see ArenaService.disconnect), each with the task that ends the hold.
    held_leavers: dict[str, asyncio.Task] = field(default_factory=dict)


def _normalize_answer(value: str) -> str:
    return "".join(ch.lower() for ch in value.strip() if ch.isalnum())


def _public_display_name(profile: ArenaProfile) -> str:
    # Before task 1.4 a profile could take the player id as its name; never publish that.
    if profile.display_name and profile.display_name != profile.player_id:
        return profile.display_name
    return DEFAULT_DISPLAY_NAME


def _public_handles(player_ids: list[str]) -> dict[str, str]:
    with SessionLocal() as session:
        return public_handles(session, player_ids)


def _socket_writer(websocket: WebSocket) -> LearnerWriter | None:
    return getattr(getattr(websocket, "state", None), "learner_writer", None)


def _rank_label_from_xp(xp: int) -> str:
    if xp >= 2200:
        return "Quantum Master"
    if xp >= 1500:
        return "Hybrid Strategist"
    if xp >= 900:
        return "Applied Challenger"
    if xp >= 400:
        return "Systems Apprentice"
    return "Launch Pad"


class _UnavailableArenaPlayer(Exception):
    def __init__(self, player_id: str):
        super().__init__("Arena principal is unavailable.")
        self.player_id = player_id


@dataclass
class _Outbox:
    """One socket's frames in the order the service decided them, sent by one task at a time.

    A frame is posted where it is decided, with no await in between, so no frame decided later can overtake it, and a
    socket's first frame is `connected`, posted as the socket is registered. A send awaits (a new socket's first one waits
    for the opening handshake), and frames posted meanwhile join the queue behind it instead of racing it.
    """

    player_id: str
    websocket: WebSocket
    frames: deque[dict[str, Any]] = field(default_factory=deque)
    sending: bool = False


class ArenaService:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._connections: dict[str, WebSocket] = {}
        self._matches: dict[str, ArenaMatch] = {}
        self._player_match: dict[str, str] = {}
        self._waiting_player_ids: deque[str] = deque()
        # By id() of a socket with frames still to send; the entry holds the socket, so the id cannot be reused meanwhile.
        self._outboxes: dict[int, _Outbox] = {}
        # The service's own tasks (socket closes, held leaves), referenced until they end.
        self._background: set[asyncio.Task] = set()

    def leaderboard(self, limit: int = 12) -> list[ArenaLeaderboardEntry]:
        with SessionLocal() as session:
            profiles = session.scalars(
                select(ArenaProfile).where(available_author(session, ArenaProfile.player_id))
                .order_by(ArenaProfile.xp.desc(), ArenaProfile.skill_rating.desc(), ArenaProfile.id.asc())
                .limit(limit)
            ).all()
        # Separate session: assigning handles commits, which would expire the profiles above.
        with SessionLocal() as session:
            handles = public_handles(session, (profile.player_id for profile in profiles), omit_unavailable=True)
        entries: list[ArenaLeaderboardEntry] = []
        for profile in profiles:
            if profile.player_id not in handles:
                continue
            win_rate = round((profile.wins / profile.matches_played) * 100, 1) if profile.matches_played else 0.0
            entries.append(
                ArenaLeaderboardEntry(
                    public_handle=handles[profile.player_id],
                    display_name=_public_display_name(profile),
                    xp=profile.xp,
                    matches_played=profile.matches_played,
                    wins=profile.wins,
                    skill_rating=profile.skill_rating,
                    adaptive_level=profile.adaptive_level,
                    win_rate_percent=win_rate,
                    rank_label=_rank_label_from_xp(profile.xp),
                )
            )
        return entries

    def profile(self, player_id: str, create_missing: bool = True) -> ArenaProfileRead | None:
        with SessionLocal() as session:
            profile = session.scalars(select(ArenaProfile).where(ArenaProfile.player_id == player_id)).first()
            if not profile:
                if not create_missing:
                    return None
                profile = ArenaProfile(
                    player_id=player_id,
                    display_name=DEFAULT_DISPLAY_NAME,
                    xp=0,
                    matches_played=0,
                    wins=0,
                    skill_rating=1000,
                    adaptive_level=2,
                )
                session.add(profile)
                session.commit()
                session.refresh(profile)
            records = session.scalars(
                select(ArenaMatchRecord)
                .where(ArenaMatchRecord.player_id == player_id)
                .order_by(ArenaMatchRecord.created_at.desc(), ArenaMatchRecord.id.desc())
            ).all()
        recent_form = "".join(
            "W" if record.result == "win" else "T" if record.result == "draw" else "L"
            for record in records[:5]
        ) or "No matches yet"
        return ArenaProfileRead(
            public_handle=_public_handles([player_id])[player_id],
            display_name=_public_display_name(profile),
            xp=profile.xp,
            matches_played=profile.matches_played,
            wins=profile.wins,
            skill_rating=profile.skill_rating,
            adaptive_level=profile.adaptive_level,
            win_rate_percent=round((profile.wins / profile.matches_played) * 100, 1) if profile.matches_played else 0.0,
            rank_label=_rank_label_from_xp(profile.xp),
            recent_form=recent_form,
        )

    def status(self) -> dict[str, int]:
        return {
            "queue_size": len(self._queued_player_ids()),
            "active_matches": len(self._matches),
            "connected_players": len(self._connections),
        }

    async def connect(self, websocket: WebSocket, player_id: str, display_name: str, mode: str) -> None:
        # The route has accepted the socket and validated the principal; player_id is that principal's id.
        display_name = sanitize_user_text(display_name, preserve_newlines=False) or DEFAULT_DISPLAY_NAME
        await self._ensure_profile(player_id, display_name, _socket_writer(websocket))
        handle = _public_handles([player_id])[player_id]
        match_start_id: str | None = None
        payload: dict[str, Any] | None = None
        queue_updates: list[tuple[str, dict[str, Any]]] = []
        posted: list[WebSocket | None] = [websocket]
        async with self._lock:
            replaced = self._connections.get(player_id)
            self._connections[player_id] = websocket
            # The socket's first frame, posted as it is registered: every frame any task posts for it later follows.
            self._post(player_id, {"type": "connected", "public_handle": handle, "display_name": display_name})
            if replaced is not None and replaced is not websocket:
                # Closed whether or not this connect succeeds: one live socket per principal.
                self._close_in_background(replaced, REPLACED_CLOSE_CODE, "Replaced by a newer Arena connection.")
            try:
                self._remove_from_wait_queue(player_id)
                if player_id in self._player_match:
                    match = self._matches.get(self._player_match[player_id])
                    payload = self._match_found_payload(match, player_id) if match else None
                    if match is not None:
                        # Back within a held 1012 leave: the match goes on.
                        self._end_hold(match, player_id)
                elif mode == "bot":
                    match = self._build_bot_match(player_id, handle, display_name, websocket)
                    self._matches[match.match_id] = match
                    self._player_match[player_id] = match.match_id
                    payload = self._match_found_payload(match, player_id)
                    match_start_id = match.match_id
                else:
                    self._waiting_player_ids.append(player_id)
                    self._prune_wait_queue()
                    match = self._match_waiting_players()
                    if match is not None:
                        opponent_id, current_id = list(match.players)
                        posted.append(self._post(opponent_id, self._match_found_payload(match, opponent_id)))
                        if current_id == player_id:
                            payload = self._match_found_payload(match, current_id)
                        else:
                            posted.append(self._post(current_id, self._match_found_payload(match, current_id)))
                            payload = self._queue_status_payload(player_id)
                        match_start_id = match.match_id
                    else:
                        payload = self._queue_status_payload(player_id)
                    queue_updates = self._waiting_queue_updates()
                if payload:
                    self._post(player_id, payload)
                posted.extend(self._post(target, update) for target, update in queue_updates)
            except BaseException:
                # A connect that fails sends nothing, not even `connected`, and leaves its socket unregistered; the route
                # then closes it. A socket it replaced is closed as well.
                self._outboxes.pop(id(websocket), None)
                if self._connections.get(player_id) is websocket:
                    del self._connections[player_id]
                raise
        # The match starts even if a send below stalls on a slow socket; its first frame queues behind these.
        if match_start_id:
            await self._schedule_next_round(match_start_id, immediate=True)
        await self._flush(posted)
        # The closes this connect started (a replaced or a stale socket) begin before it returns. It never waits for one
        # to end: this is one pass of the event loop.
        await asyncio.sleep(0)

    async def disconnect(
        self, player_id: str, websocket: WebSocket, close_code: int | None = None, *, send_failed: bool = False
    ) -> None:
        """Take the player out of the queue and any match. `close_code` is the socket's own close code, when the client
        or the server ended it: 1012 (Service Restart) is what uvicorn reports to every socket as the server shuts down.

        A match the server interrupts is not rated, so a leave with 1012 from a rated ranked match is held for
        RESTART_HOLD_SECONDS: if every other human in the match also leaves with 1012 meanwhile, the server is shutting
        down and the match is dropped. A client can send 1012 itself, so a hold that sees no such second leave ends as a
        forfeit: when it expires, or when another player leaves otherwise. A reconnect within the hold ends it.

        `send_failed` is a leave that _flush saw: the socket took no frame. It ends a match not yet rated (void), but a
        rated match waits for the route's own report of the socket's end, which carries the close code.
        """
        should_finish = False
        interrupted = False
        forfeit_player_id = player_id
        match_id: str | None = None
        async with self._lock:
            # A socket that leaves, or was replaced, gets no further frame: what is queued for it goes now, and a send
            # already in flight is its last.
            outbox = self._outboxes.get(id(websocket))
            if outbox is not None:
                outbox.frames.clear()
                if not outbox.sending:
                    del self._outboxes[id(websocket)]
            current = self._connections.get(player_id)
            if current is not None and current is not websocket:
                # A newer connection of this principal replaced this one and keeps its queue place and match.
                return
            self._connections.pop(player_id, None)
            self._remove_from_wait_queue(player_id)
            posted = [self._post(target, update) for target, update in self._waiting_queue_updates()]
            match_id = self._player_match.get(player_id)
            if not match_id:
                pass
            else:
                match = self._matches.get(match_id)
                if not match:
                    self._player_match.pop(player_id, None)
                    match_id = None
                else:
                    humans = [candidate for candidate, player in match.players.items() if not player.is_bot]
                    remaining_humans = [candidate for candidate in humans if candidate != player_id]
                    if not remaining_humans or (send_failed and self._is_rated(match)):
                        pass
                    elif close_code == SERVICE_RESTART_CLOSE_CODE and self._is_rated(match):
                        if all(candidate in match.held_leavers for candidate in remaining_humans):
                            should_finish = interrupted = True
                        elif player_id not in match.held_leavers:
                            match.held_leavers[player_id] = self._spawn(self._forfeit_after_hold(match_id, player_id))
                    else:
                        should_finish = True
                        # A held player left before this one: theirs is the forfeit.
                        held = [candidate for candidate in remaining_humans if candidate in match.held_leavers]
                        if held:
                            forfeit_player_id = held[0]
        await self._flush(posted)
        if should_finish and match_id:
            await self._finish_match(match_id, forfeit_player_id=forfeit_player_id, interrupted=interrupted)

    async def _forfeit_after_hold(self, match_id: str, player_id: str) -> None:
        await asyncio.sleep(RESTART_HOLD_SECONDS)
        async with self._lock:
            match = self._matches.get(match_id)
            if match is None or match.held_leavers.get(player_id) is not asyncio.current_task():
                return
            del match.held_leavers[player_id]
        await self._finish_match(match_id, forfeit_player_id=player_id)

    @staticmethod
    def _end_hold(match: ArenaMatch, player_id: str) -> None:
        hold = match.held_leavers.pop(player_id, None)
        if hold is not None and hold is not asyncio.current_task():
            hold.cancel()

    @staticmethod
    def _is_rated(match: ArenaMatch) -> bool:
        # A challenge of the match has reached every human in it (normally round 1's).
        return all(player_id in match.challenged for player_id, player in match.players.items() if not player.is_bot)

    async def handle_message(self, player_id: str, payload: dict[str, Any]) -> None:
        if payload.get("type") != "answer":
            return
        match_id = self._player_match.get(player_id)
        if not match_id:
            return
        should_finalize = False
        round_number = 0
        async with self._lock:
            match = self._matches.get(match_id)
            if not match or not match.current_challenge or player_id in match.current_answers:
                return
            answer = str(payload.get("answer", "")).strip()
            match.current_answers[player_id] = answer
            match.current_answer_times[player_id] = max(time.time() - match.round_started_at, 0.0)
            if all(candidate in match.current_answers for candidate in match.players):
                should_finalize = True
                round_number = match.current_round
        if should_finalize:
            await self._finalize_round(match_id, round_number)

    def _build_ranked_match(self, opponent_id: str, player_id: str) -> ArenaMatch:
        legacy = not phase8_writes_enabled(get_settings())
        players = {identifier: self._ranked_player(identifier, create_missing=legacy)
                   for identifier in (opponent_id, player_id)}
        return ArenaMatch(
            match_id=f"match-{uuid4().hex[:10]}",
            mode="ranked",
            players=players,
            difficulty_band=max(1, min(5, round(sum(player.adaptive_level for player in players.values()) / 2))),
        )

    def _ranked_player(self, player_id: str, *, create_missing: bool) -> MatchPlayer:
        try:
            profile = self.profile(player_id, create_missing=create_missing)
        except HTTPException as exc:
            if exc.status_code not in (401, 409):
                raise
            raise _UnavailableArenaPlayer(player_id) from exc
        if profile is None:
            raise _UnavailableArenaPlayer(player_id)
        websocket = self._connections[player_id]
        return MatchPlayer(player_id, profile.public_handle, profile.display_name, profile.adaptive_level,
                           websocket=websocket, writer=_socket_writer(websocket))

    def _build_bot_match(self, player_id: str, handle: str, display_name: str, websocket: WebSocket) -> ArenaMatch:
        profile = self.profile(player_id, create_missing=not phase8_writes_enabled(get_settings()))
        if profile is None:
            raise HTTPException(409, "Arena principal is unavailable.")
        bot_level = max(1, min(5, profile.adaptive_level + random.choice([-1, 0, 1])))
        bot_player = MatchPlayer(
            player_id=f"bot-{uuid4().hex[:6]}",
            public_handle=BOT_PUBLIC_HANDLE,
            display_name="Adaptive Arena Bot",
            adaptive_level=bot_level,
            websocket=None,
            is_bot=True,
        )
        human_player = MatchPlayer(
            player_id=player_id,
            public_handle=handle,
            display_name=display_name or profile.display_name,
            adaptive_level=profile.adaptive_level,
            websocket=websocket,
            writer=_socket_writer(websocket),
        )
        return ArenaMatch(
            match_id=f"match-{uuid4().hex[:10]}",
            mode="bot",
            players={player_id: human_player, bot_player.player_id: bot_player},
            difficulty_band=max(1, min(5, round((human_player.adaptive_level + bot_level) / 2))),
        )

    def _match_found_payload(self, match: ArenaMatch | None, self_player_id: str) -> dict[str, Any] | None:
        if not match:
            return None
        return {
            "type": "match_found",
            "match_id": match.match_id,
            "mode": match.mode,
            "rounds_total": ROUND_COUNT,
            "difficulty_band": match.difficulty_band,
            "players": self._scoreboard(match, self_player_id),
        }

    def _scoreboard(self, match: ArenaMatch, self_player_id: str | None = None) -> list[dict[str, Any]]:
        return [
            {
                "public_handle": player.public_handle,
                "display_name": player.display_name,
                "score": player.score,
                "correct_answers": player.correct_answers,
                "submitted_answers": player.submitted_answers,
                "adaptive_level": player.adaptive_level,
                "is_self": player.player_id == self_player_id,
                "is_bot": player.is_bot,
            }
            for player in match.players.values()
        ]

    def _queued_player_ids(self) -> list[str]:
        return [
            player_id
            for player_id in self._waiting_player_ids
            if player_id in self._connections and player_id not in self._player_match
        ]

    def _prune_wait_queue(self) -> None:
        self._waiting_player_ids = deque(dict.fromkeys(self._queued_player_ids()))

    def _remove_from_wait_queue(self, player_id: str) -> None:
        self._waiting_player_ids = deque(candidate for candidate in self._waiting_player_ids if candidate != player_id)

    def _queue_status_payload(self, player_id: str) -> dict[str, Any]:
        queued_ids = self._queued_player_ids()
        position = queued_ids.index(player_id) + 1 if player_id in queued_ids else 0
        return {
            "type": "queue_status",
            "state": "waiting",
            "position": position,
            "queue_size": len(queued_ids),
            "message": "Waiting for another challenger to enter the ranked arena...",
        }

    def _waiting_queue_updates(self) -> list[tuple[str, dict[str, Any]]]:
        self._prune_wait_queue()
        return [(player_id, self._queue_status_payload(player_id)) for player_id in self._waiting_player_ids]

    def _match_waiting_players(self) -> ArenaMatch | None:
        # Pairs the first two waiting players into a registered ranked match. A waiting player whose principal has become
        # unavailable leaves the queue and is closed.
        while len(self._waiting_player_ids) >= 2:
            opponent_id, current_id = self._waiting_player_ids[0], self._waiting_player_ids[1]
            try:
                match = self._build_ranked_match(opponent_id, current_id)
            except _UnavailableArenaPlayer as stale:
                self._remove_from_wait_queue(stale.player_id)
                self._close_in_background(self._connections.pop(stale.player_id), 4403, "Arena principal is unavailable.")
                continue
            self._waiting_player_ids.popleft()
            self._waiting_player_ids.popleft()
            self._matches[match.match_id] = match
            self._player_match[opponent_id] = match.match_id
            self._player_match[current_id] = match.match_id
            return match
        return None

    def _pick_challenge(self, match: ArenaMatch) -> ArenaChallenge:
        eligible = [
            challenge
            for challenge in CHALLENGE_BANK
            if challenge.id not in match.used_challenge_ids and abs(challenge.difficulty - match.difficulty_band) <= 1
        ]
        if not eligible:
            eligible = [challenge for challenge in CHALLENGE_BANK if challenge.id not in match.used_challenge_ids]
        if not eligible:
            match.used_challenge_ids.clear()
            eligible = CHALLENGE_BANK[:]
        challenge = random.choice(eligible)
        match.used_challenge_ids.add(challenge.id)
        return challenge

    def _grade_answer(self, challenge: ArenaChallenge, answer: str) -> bool:
        if not answer:
            return False
        normalized = _normalize_answer(answer)
        accepted = {_normalize_answer(item) for item in challenge.accepted_answers}
        if normalized in accepted:
            return True
        return any(token in normalized for token in accepted if token and len(token) >= 4)

    async def _schedule_next_round(self, match_id: str, immediate: bool = False) -> None:
        async def delayed_start() -> None:
            if not immediate:
                await asyncio.sleep(ROUND_ADVANCE_DELAY_SECONDS)
            await self._start_round(match_id)

        self._spawn(delayed_start())

    async def _start_round(self, match_id: str) -> None:
        finalize_match = False
        posted: list[WebSocket | None] = []
        bot_targets: list[str] = []
        async with self._lock:
            match = self._matches.get(match_id)
            if not match:
                return
            match.current_round += 1
            if match.current_round > ROUND_COUNT:
                finalize_match = True
            else:
                match.current_challenge = self._pick_challenge(match)
                match.current_answers = {}
                match.current_answer_times = {}
                match.round_started_at = time.time()
                self._stop_round_timer(match)
                match.round_task = asyncio.create_task(self._round_timeout(match_id, match.current_round))
                payload = {
                    "type": "challenge",
                    "round_number": match.current_round,
                    "rounds_total": ROUND_COUNT,
                    "difficulty_band": match.difficulty_band,
                    "round_duration_seconds": ROUND_DURATION_SECONDS,
                    "round_started_at": match.round_started_at,
                    "challenge": match.current_challenge.to_client_payload(),
                    "players": self._scoreboard(match),
                }
                match.challenge_frames.append(payload)
                posted = self._post_to_match(match, payload)
                bot_targets = [player.player_id for player in match.players.values() if player.is_bot]
        if finalize_match:
            await self._finish_match(match_id)
            return
        await self._flush(posted)
        for bot_player_id in bot_targets:
            self._spawn(self._bot_submit(match_id, match.current_round, bot_player_id))

    async def _round_timeout(self, match_id: str, round_number: int) -> None:
        await asyncio.sleep(ROUND_DURATION_SECONDS)
        await self._finalize_round(match_id, round_number)

    async def _bot_submit(self, match_id: str, round_number: int, bot_player_id: str) -> None:
        async with self._lock:
            match = self._matches.get(match_id)
            if not match or not match.current_challenge or match.current_round != round_number:
                return
            challenge = match.current_challenge
            bot = match.players.get(bot_player_id)
            if not bot:
                return
            accuracy_threshold = min(0.88, 0.42 + (bot.adaptive_level * 0.1) + (challenge.difficulty * 0.04))
            delay = random.uniform(4.0, 9.0)
        await asyncio.sleep(delay)
        should_finalize = False
        async with self._lock:
            match = self._matches.get(match_id)
            if not match or not match.current_challenge or match.current_round != round_number or bot_player_id in match.current_answers:
                return
            if random.random() <= accuracy_threshold:
                answer = challenge.accepted_answers[0]
            elif challenge.options:
                wrong_choices = [choice for choice in challenge.options if choice not in challenge.accepted_answers]
                answer = random.choice(wrong_choices or challenge.options)
            else:
                answer = "pass"
            match.current_answers[bot_player_id] = answer
            match.current_answer_times[bot_player_id] = max(time.time() - match.round_started_at, 0.0)
            if all(candidate in match.current_answers for candidate in match.players):
                should_finalize = True
        if should_finalize:
            await self._finalize_round(match_id, round_number)

    async def _finalize_round(self, match_id: str, round_number: int) -> None:
        async with self._lock:
            match = self._matches.get(match_id)
            if not match or not match.current_challenge or match.current_round != round_number:
                return
            challenge = match.current_challenge
            # On a timeout this is the timer's own task, which must live on to send the result and schedule the next round.
            self._stop_round_timer(match)
            answer_state: list[dict[str, Any]] = []
            correct_count = 0
            for player in match.players.values():
                answer = match.current_answers.get(player.player_id, "")
                time_taken = match.current_answer_times.get(player.player_id, ROUND_DURATION_SECONDS)
                correct = self._grade_answer(challenge, answer)
                score_delta = 0
                if answer:
                    player.submitted_answers += 1
                if correct:
                    player.correct_answers += 1
                    correct_count += 1
                    speed_bonus = max(0, 44 - int(time_taken))
                    score_delta = 120 + (challenge.difficulty * 24) + speed_bonus
                    player.score += score_delta
                answer_state.append(
                    {
                        "public_handle": player.public_handle,
                        "display_name": player.display_name,
                        "answer": answer,
                        "correct": correct,
                        "score_delta": score_delta,
                        "time_taken_ms": int(time_taken * 1000),
                        "is_bot": player.is_bot,
                    }
                )
            if correct_count >= max(1, len(match.players) - 1):
                match.difficulty_band = min(5, match.difficulty_band + 1)
            elif correct_count == 0:
                match.difficulty_band = max(1, match.difficulty_band - 1)
            payload = {
                "type": "round_result",
                "round_number": match.current_round,
                "correct_answer": challenge.accepted_answers[0],
                "explanation": challenge.explanation,
                "players": self._scoreboard(match),
                "answer_state": answer_state,
                "next_difficulty_band": match.difficulty_band,
            }
            posted = self._post_to_match(match, payload)
            match.current_challenge = None
        # Before the sends: a slow socket must hold neither the match nor the other players (its frames queue meanwhile).
        await self._schedule_next_round(match_id)
        await self._flush(posted)

    async def _finish_match(self, match_id: str, forfeit_player_id: str | None = None, interrupted: bool = False) -> None:
        void = False
        posted: list[WebSocket | None] = []
        rematch_id: str | None = None
        async with self._lock:
            match = self._matches.pop(match_id, None)
            if not match:
                return
            self._stop_round_timer(match)
            for held_player_id in list(match.held_leavers):
                self._end_hold(match, held_player_id)
            for player_id in list(match.players):
                self._player_match.pop(player_id, None)
                self._remove_from_wait_queue(player_id)
            if interrupted:
                # The server interrupted the match (see disconnect): it is dropped, and nobody is rated.
                return
            # A ranked match rates its two players against each other, so however it ends, by a leave or after its last
            # round, it is rated only once a challenge of it has reached both.
            void = match.mode == "ranked" and not self._is_rated(match)
            if void:
                # Nothing is persisted. Each other human with a socket is queued again, with a fresh queue status: one the
                # match reached at the front, one it never reached (a socket still taking its first challenge, say) at
                # the back, so a player waiting meanwhile is matched first with one the match reached.
                survivors = [
                    player_id for player_id, player in match.players.items()
                    if not player.is_bot and player_id != forfeit_player_id and player_id in self._connections
                ]
                reached = [player_id for player_id in survivors if player_id in match.challenged]
                self._waiting_player_ids.extendleft(reversed(reached))
                self._waiting_player_ids.extend(player_id for player_id in survivors if player_id not in reached)
                self._prune_wait_queue()
                rematch = self._match_waiting_players()
                if rematch is not None:
                    posted.extend(self._post(player_id, self._match_found_payload(rematch, player_id)) for player_id in rematch.players)
                    rematch_id = rematch.match_id
                posted.extend(self._post(target, update) for target, update in self._waiting_queue_updates())
            else:
                if forfeit_player_id and forfeit_player_id in match.players:
                    match.players[forfeit_player_id].score = max(0, match.players[forfeit_player_id].score - 120)
                players = list(match.players.values())
                highest_score = max(player.score for player in players)
                winner_ids = {player.player_id for player in players if player.score == highest_score}
        if void:
            if rematch_id:
                await self._schedule_next_round(rematch_id, immediate=True)
            await self._flush(posted)
            return
        payload = {
            "type": "match_complete",
            "winner_handles": sorted(match.players[winner_id].public_handle for winner_id in winner_ids),
            "players": self._scoreboard(match),
            "xp_updates": self._persist_results(match, winner_ids),
        }
        await self._flush(self._post_to_match(match, payload))

    def _persist_results(self, match: ArenaMatch, winner_ids: set[str]) -> list[dict[str, Any]]:
        xp_updates: list[dict[str, Any]] = []
        human_players = [player for player in match.players.values() if not player.is_bot]
        with SessionLocal() as session:
            try:
                for player in sorted(human_players, key=lambda item: guard_order(item.player_id)):
                    if player.writer is not None:
                        player.writer.lock(session)
                lock_local_accounts(session, *(player.player_id for player in human_players))
            except HTTPException:
                # A result also names its opponent. Discard the whole result if either credential was erased.
                return []
            for player in human_players:
                profile = session.scalars(select(ArenaProfile).where(ArenaProfile.player_id == player.player_id)).first()
                if not profile:
                    profile = ArenaProfile(
                        player_id=player.player_id,
                        display_name=player.display_name,
                        xp=0,
                        matches_played=0,
                        wins=0,
                        skill_rating=1000,
                        adaptive_level=2,
                    )
                    session.add(profile)
                    session.flush()
                profile.display_name = player.display_name
                profile.matches_played += 1
                accuracy = player.correct_answers / ROUND_COUNT if ROUND_COUNT else 0.0
                if len(winner_ids) > 1 and player.player_id in winner_ids:
                    result = "draw"
                    xp_delta = 150 + int(accuracy * 80)
                    skill_delta = 8
                elif player.player_id in winner_ids:
                    result = "win"
                    xp_delta = 220 + int(accuracy * 110)
                    skill_delta = 24
                    profile.wins += 1
                else:
                    result = "loss"
                    xp_delta = 95 + int(accuracy * 50)
                    skill_delta = -12
                profile.xp += xp_delta
                profile.skill_rating = max(800, profile.skill_rating + skill_delta)
                profile.adaptive_level = max(
                    1,
                    min(5, round((profile.adaptive_level + match.difficulty_band + (2 * accuracy)) / 2)),
                )
                opponent = next((candidate for candidate in match.players.values() if candidate.player_id != player.player_id), None)
                session.add(
                    ArenaMatchRecord(
                        player_id=player.player_id,
                        opponent_id=opponent.player_id if opponent else "unknown",
                        mode=match.mode,
                        result=result,
                        score=player.score,
                        correct_answers=player.correct_answers,
                        total_rounds=ROUND_COUNT,
                        xp_delta=xp_delta,
                        difficulty_band=match.difficulty_band,
                    )
                )
                xp_updates.append(
                    {
                        "public_handle": player.public_handle,
                        "display_name": player.display_name,
                        "xp_delta": xp_delta,
                        "new_xp": profile.xp,
                        "skill_rating": profile.skill_rating,
                        "adaptive_level": profile.adaptive_level,
                        "rank_label": _rank_label_from_xp(profile.xp),
                    }
                )
            session.commit()
        return xp_updates

    async def _ensure_profile(self, player_id: str, display_name: str, writer: LearnerWriter | None = None) -> None:
        with SessionLocal() as session:
            if writer is not None:
                writer.lock(session)
            profile = session.scalars(select(ArenaProfile).where(ArenaProfile.player_id == player_id)).first()
            if profile:
                if display_name and profile.display_name != display_name:
                    profile.display_name = display_name
                    session.commit()
                return
            session.add(
                ArenaProfile(
                    player_id=player_id,
                    display_name=display_name or DEFAULT_DISPLAY_NAME,
                    xp=0,
                    matches_played=0,
                    wins=0,
                    skill_rating=1000,
                    adaptive_level=2,
                )
            )
            session.commit()

    def _post(self, player_id: str, payload: dict[str, Any]) -> WebSocket | None:
        """Queue a frame for the player's current socket, behind every frame posted for it before; no await, so call it
        where the frame is decided. Returns the socket for _flush, or None when the player has no socket."""
        websocket = self._connections.get(player_id)
        if websocket is None:
            return None
        outbox = self._outboxes.get(id(websocket))
        if outbox is None:
            outbox = self._outboxes[id(websocket)] = _Outbox(player_id, websocket)
        outbox.frames.append(payload)
        return websocket

    def _post_to_match(self, match: ArenaMatch, payload: dict[str, Any]) -> list[WebSocket | None]:
        return [self._post(player.player_id, payload) for player in match.players.values() if player.websocket]

    async def _flush(self, websockets: list[WebSocket | None]) -> None:
        # Sends each socket's queued frames in order. A socket another task is already sending for is skipped: that task
        # sends these frames too, since it stops only once the queue is empty.
        for websocket in websockets:
            outbox = self._outboxes.get(id(websocket)) if websocket is not None else None
            if outbox is None or outbox.sending:
                continue
            outbox.sending = True
            left = False
            try:
                while outbox.frames:
                    payload = outbox.frames.popleft()
                    try:
                        await websocket.send_json(payload)
                    except Exception:
                        # This socket is gone, with its remaining frames. A newer socket of the principal that replaced it
                        # meanwhile stays registered.
                        outbox.frames.clear()
                        left = self._connections.get(outbox.player_id) is websocket
                        if left:
                            del self._connections[outbox.player_id]
                    else:
                        self._note_delivery(outbox.player_id, payload)
            finally:
                # A sender cancelled mid-queue leaves the rest queued, for the next _flush of this socket to send first.
                outbox.sending = False
                if not outbox.frames:
                    del self._outboxes[id(websocket)]
            if left:
                # Its player leaves now: a match_found that never arrives voids the match (see disconnect).
                await self.disconnect(outbox.player_id, websocket, send_failed=True)

    def _note_delivery(self, player_id: str, payload: dict[str, Any]) -> None:
        # A send of a challenge of the player's match has returned: the challenge has reached the player.
        if payload.get("type") != "challenge":
            return
        match = self._matches.get(self._player_match.get(player_id, ""))
        if match is not None and any(payload is frame for frame in match.challenge_frames):
            match.challenged.add(player_id)

    @staticmethod
    def _stop_round_timer(match: ArenaMatch) -> None:
        # The timer is detached first, so no later stop can cancel a timer that is finalizing its round; and a timer never
        # cancels itself, as its task sends the round's result and schedules the next round.
        timer, match.round_task = match.round_task, None
        if timer is not None and not timer.done() and timer is not asyncio.current_task():
            timer.cancel()

    def _spawn(self, coroutine) -> asyncio.Task:
        # The service's own tasks are referenced until they end.
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def _close_in_background(self, websocket: WebSocket, code: int, reason: str) -> None:
        # A close waits for the client's closing handshake, seconds on a slow network: no caller waits on it.
        self._spawn(self._close_quietly(websocket, code, reason))

    @staticmethod
    async def _close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
        try:
            await websocket.close(code=code, reason=reason)
        except Exception as exc:
            # Usually a socket that had already closed. No identifier is logged, and of the exception only its class.
            LOGGER.warning(
                "Closing an Arena socket failed",
                extra={FIELDS: {"event": "arena.close_failed", "close_code": code, "error": type(exc).__name__}},
            )


@lru_cache
def get_arena_service() -> ArenaService:
    return ArenaService()
