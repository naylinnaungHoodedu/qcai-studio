"""AC-12-1. Observe real learner journeys on both sides of the shadow switches, entirely in process."""

from collections import Counter
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from dataclasses import dataclass, field, replace
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Literal, get_args, get_origin
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.pool import StaticPool

from app.core import authorization as authz, db
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.config import DEVELOPMENT_GUEST_TOKEN_SECRET, Settings, get_settings
from app.core.config_package import get_config_package
from app.core.guest_tokens import GUEST_TOKEN_COOKIE
from app.core.structured_logging import FIELDS
from app.db_models import LearningPulse, QAInteraction, QuizAttempt, ResponseLedgerRecord
from app.gateway.controls import clear_shared_controls
from app.gateway.gateway import reset_process_gateway
from app.main import app
from app.services import retrieval_metrics, store
from app.services.ledger import LEGACY_APPENDS
from app.services.ranking.hook import SHADOW_GENERATION
from app.services.tutor_pipeline.metrics import LEDGER_METRICS, TWO_PASS_METRICS
from app.services.tutor_pipeline.pipeline import TwoPassPipeline
from app.services.v2_panel.cache import reset_process_cache
from app.services.v3.scan import run_scan as queue_scan
import ranking_fakes as rank
import rollout_fakes as fake
from test_authorization import ROUTE_KEYS
import test_claude_tutor  # Load the fake provider before varying V1.
from test_learner_facing_texts import COACH_REQUEST, ROLE_WITH_TOP_GAP, learning_intelligence
import test_phase3_acceptance as phase3
import test_phase8_routes as phase8


FLAGS = ("two_pass_tutor", "learner_planner", "v1_pipeline", "model_gateway", "ehmf", "v3_queue", "ranking")
DEV, PROD = "development", "production"
# A disabled route proves the refusal alone, never that its enabled response is isolated in production.
# Step -> (method, route template, development status, production status)
STEPS = {
    "signup": ("POST", "/auth/register", 201, 201),
    "consent": ("GET", "/auth/learner-consent", 200, 404),
    "grant": ("PUT", "/auth/learner-consent", 200, 404),
    "quiz": ("POST", "/content/quiz-attempts", 200, 200),
    "thread": ("POST", "/assistant/threads", 201, 201),
    "answer": ("POST", "/assistant/chat", 200, 200),
    "follow": ("POST", "/assistant/chat", 200, 200),
    "abstain": ("POST", "/assistant/chat", 200, 200),
    "keyed": ("POST", "/tutor/turns", 200, 404),
    "replay": ("POST", "/tutor/turns", 200, 404),
    "ask": ("POST", "/qa/ask", 200, 200),
    "threads": ("GET", "/assistant/threads", 200, 200),
    "detail": ("GET", "/assistant/threads/{thread_id}", 200, 200),
    "history": ("GET", "/qa/history", 200, 200),
    "record": ("GET", "/learner-record", 200, 200),
    "progress": ("GET", "/content/progress", 200, 200),
    "profile": ("GET", "/insights/profile", 200, 200),
    "update": ("PUT", "/insights/profile", 200, 200),
    "checkin": ("POST", "/insights/check-ins", 200, 200),
    "dashboard": ("GET", "/insights/dashboard", 200, 200),
    "path": ("GET", "/insights/path", 200, 200),
    "gap": ("GET", "/insights/skill-gap", 200, 200),
    "feedback": ("POST", "/insights/realtime-feedback", 200, 200),
    "me": ("GET", "/auth/me", 200, 200),
    "search": ("GET", "/search", 200, 200),
    "span": ("GET", "/spans/{span_id}", 200, 404),
    "evidence": ("GET", "/evidence/spans/{span_id}", 200, 404),
    "replica": ("POST", "/learner-record/replicas", 201, 404),
    "operation": ("POST", "/learner-record/operations", 200, 200),
    "own": ("GET", "/ledger/responses/{response_id}", 200, 404),
    "own-abstain": ("GET", "/ledger/responses/{response_id}", 200, 404),
    "hidden": ("GET", "/ledger/responses/{response_id}", 404, 404),
    "export": ("GET", "/auth/learner-export", 200, 404),
    "erase": ("POST", "/auth/learner-erasure", 200, 404),
    "guest": ("POST", "/assistant/chat", 200, 200),
    "guest-history": ("GET", "/qa/history", 200, 200),
    "guest-export": ("GET", "/auth/learner-export", 200, 404),
    "signup2": ("POST", "/auth/register", 201, 201),
    "second": ("POST", "/assistant/chat", 200, 200),
    "claim": ("POST", "/auth/guest-claim", 200, 404),
    "delete": ("DELETE", "/auth/account", 200, 200),
}
EXCLUDED = {
    "static course content and saved notes": (
        "GET /content/course", "GET /content/lessons/{lesson_slug}", "GET /content/modules/{module_slug}",
        "GET /content/lessons/{lesson_slug}/notes", "POST /content/lessons/{lesson_slug}/notes"),
    "public arena status and leaderboard do not resolve a learner": ("GET /arena/leaderboard", "GET /arena/status"),
    "project submissions and assessments": (
        "GET /projects/catalog", "GET /projects/my-submissions", "GET /projects/review-queue", "POST /projects/reviews",
        "POST /projects/submissions", "DELETE /projects/submissions/{submission_id}"),
    "builder has its own submissions": (
        "GET /builder/feed", "GET /builder/profile", "GET /builder/scenarios", "POST /builder/share", "POST /builder/submit"),
    "analytics ingestion and aggregate browser metrics": (
        "POST /analytics/events", "POST /analytics/public-web-vitals", "GET /analytics/public-web-vitals/budget",
        "GET /analytics/public-web-vitals/summary"),
    "session creation and revocation only": ("POST /auth/login", "POST /auth/logout"),
    "liveness and startup checks": ("GET /health", "GET /startup"),
    "support intake": ("POST /support/requests",),
}
DIFFERENCES = {"flag": "POST /v3/flags", "bearer": "POST /assistant/chat",
               "reserved": "POST /assistant/chat", "status": "GET /ready",
               "arena-profile": "GET /arena/me", "arena-ticket": "POST /arena/ticket"}


@pytest.fixture(scope="module", autouse=True)
def _sweep_duration(request):
    """Report this module, including database setup and cleanup, even on the quiet CI legs."""
    start = time.perf_counter()
    yield
    reporter = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(f"Phase 12 shadow sweep elapsed {time.perf_counter() - start:.2f}s")


def _shadow_type(annotation):
    if get_origin(annotation) is Literal:
        return "shadow" in get_args(annotation)
    return any(_shadow_type(item) for item in get_args(annotation))


def test_sweep_covers_all_shadow_settings_and_learner_routes():
    assert {name for name, f in Settings.model_fields.items() if _shadow_type(f.annotation)} == set(FLAGS)
    _coverage(ROUTE_KEYS, STEPS)
    for profile, varying in ((DEV, set(FLAGS)), (PROD, set(FLAGS) - {"v1_pipeline", "learner_planner"})):
        combinations = dict(_profiles(profile))
        assert combinations["all"] == dict.fromkeys(varying, "shadow")
        for removed in varying:
            assert combinations["without-" + removed] == dict.fromkeys(varying - {removed}, "shadow")
        assert combinations["off"] == combinations["repeat"] == combinations["restored"] == {}
        assert list(combinations)[-1] == "restored"
        assert len(combinations) == (18 if profile == DEV else 12)
    with pytest.MonkeyPatch.context() as change:
        route = ("GET", "/new-learner-route")
        change.setitem(authz.ROUTE_POLICIES, route, authz.ROUTE_POLICIES["GET", "/qa/history"])
        with pytest.raises(AssertionError):
            _coverage([*ROUTE_KEYS, route], STEPS)
    with pytest.raises(AssertionError):
        _coverage(ROUTE_KEYS, {k: v for k, v in STEPS.items() if k != "span"})
    with pytest.raises(ValidationError, match="V1_PIPELINE"):
        _settings(PROD, v1_pipeline="off")
    with pytest.raises(ValidationError, match="LEARNER_PLANNER"):
        _settings(PROD, learner_planner="shadow")


@pytest.mark.parametrize("profile", [DEV, PROD])
def test_ac_12_1_every_shadow_mode_and_stage_combination_delivers_no_shadow_output(profile, isolated, caplog):
    _sweep(profile, caplog)


def test_plan_j_shadow_stage_records_exist_and_no_learner_body_changes(isolated, caplog):
    _sweep(PROD, caplog, only_all=True)
    # Reuse the private database only after the full readiness scan and all journey comparisons.
    _capture_controls()


@pytest.mark.parametrize("route", fake.CHAT_ROUTES)
def test_grounded_thread_keeps_both_requests_and_responses(route, isolated):
    _grounded(route)


def _coverage(routes, steps):
    excluded = {authz.REVIEWER, authz.STAFF, authz.ADMIN, authz.SERVICE, authz.ASSET_READER, authz.ARENA_TICKET}
    relevant = set()
    for key in routes:
        assert key in authz.ROUTE_POLICIES, "new route without policy"
        if key[0] != "HEAD" and authz.ROUTE_POLICIES[key].access not in excluded:
            relevant.add(" ".join(key))
    observed = {m + " " + p for m, p, *_ in steps.values()} | set(DIFFERENCES.values())
    omitted = {path for reason, paths in EXCLUDED.items() if reason for path in paths}
    assert not observed & omitted
    assert observed | omitted == relevant


def _settings(profile, **overrides):
    args = dict.fromkeys(FLAGS, "off")
    if profile == PROD:
        args.update(v1_pipeline="shadow", corpus_manifest_path=str(phase3.APPROVED_MANIFEST))
    return Settings(_env_file=None, environment=profile, guest_token_secret=DEVELOPMENT_GUEST_TOKEN_SECRET,
                    **(args | overrides))


def _profiles(profile):
    yield "off", {}
    yield "repeat", {}
    active = {flag: "shadow" for flag in FLAGS if profile == DEV or flag not in {"v1_pipeline", "learner_planner"}}
    tutor = {"two_pass_tutor": "shadow"}
    yield "tutor", tutor
    if profile == DEV:
        yield "planner", tutor | {"learner_planner": "shadow"}
        tutor = tutor | {"v1_pipeline": "shadow"}
        yield "v1", tutor
    panel = tutor | {"model_gateway": "shadow"}
    yield "gateway", panel
    yield "ehmf", panel | {"ehmf": "shadow"}
    for dropped in active:
        yield "without-" + dropped, {k: v for k, v in active.items() if k != dropped}
    yield "all", active
    if profile == DEV:
        yield "enforce", active | {"v1_pipeline": "enforce"}
        yield "generation", active | {"ranking_shadow_generation": True}
    yield "restored", {}


@pytest.fixture
def isolated(fresh_database_url):
    # No queue, chain or commission row of another test can enter this sweep, on any CI dialect.
    assert LEGACY_APPENDS.drain(10)
    if fresh_database_url.startswith("sqlite:"):
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        db.Base.metadata.create_all(engine)
        phase3.run_schema_upgrades(engine)
    else:
        _, engine = phase3.fresh_sessions(fresh_database_url)
    try:
        with pytest.MonkeyPatch.context() as change:
            change.setattr(db, "engine", engine)
            change.setitem(db.SessionLocal.kw, "bind", engine)
            for name in SHADOW_GENERATION:
                change.setitem(SHADOW_GENERATION, name, 0)
            try:
                yield
            finally:
                assert LEGACY_APPENDS.drain(10)
    finally:
        engine.dispose()
        store.rebuild_course_store()


def _configure(change, profile, **modes):
    settings = get_settings()
    checked = _settings(profile, **modes)
    for name in Settings.model_fields:
        change.setattr(settings, name, getattr(checked, name))
    store.rebuild_course_store()
    reset_process_gateway()
    clear_shared_controls()
    reset_process_cache()
    service = store.get_teaching_assistant()
    service.claude_settings = ClaudeTutorSettings(_env_file=None, mode="off")
    return settings


def _client():
    return TestClient(app, base_url="https://testserver", client=("2001:db8::" + uuid4().hex[:4] + ":" + uuid4().hex[:4], 50000))


def _shadow_position():
    record = ResponseLedgerRecord
    with db.SessionLocal() as session:
        last, count = session.execute(
            select(func.max(record.seq), func.count()).where(record.delivery == "shadow")
        ).one()
        return last or 0, count


def _shadow_rows(*, after=None, previous=0):
    # Only the readiness comparison needs the entire history. Never filter a journey by its expected turns.
    record = ResponseLedgerRecord
    query = select(record).where(record.delivery == "shadow")
    if after is not None:
        query = query.where(record.seq > after)
    with db.SessionLocal() as session:
        rows = list(session.scalars(query.order_by(record.seq)))
        if after is not None:
            total = session.scalar(select(func.count()).select_from(record).where(record.delivery == "shadow"))
            assert total == previous + len(rows), "shadow count"
        return rows


def _hidden_id(turn):
    record = ResponseLedgerRecord
    with db.SessionLocal() as session:
        return session.scalar(select(record.response_id).where(
            record.delivery == "shadow", record.shadowed_response_id == turn
        ).order_by(record.seq).limit(1))


def _scan(settings):
    package = get_config_package(settings)
    queue = ranked = None
    if settings.v3_queue == "shadow":
        queue = queue_scan(settings=settings, package=package)
        assert queue.done
    if settings.ranking == "shadow":
        ranked = rank.scan(db.SessionLocal, settings=settings, package=package, store=store.get_course_store())
        assert ranked.done and not ranked.refused
    return queue, ranked


def _check_status(step, profile, status):
    expected = STEPS[step][2 if profile == DEV else 3]
    assert status == expected, (step, profile, status, expected)


@dataclass
class Journey:
    profile: str
    replies: dict = field(default_factory=dict)
    principals: list = field(default_factory=list)
    results: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    scan: tuple = (None, None)

    def visit(self, client, step, *, path_args=None, **kwargs):
        method, route, *_ = STEPS[step]
        assert step not in self.replies
        response = client.request(method, route.format(**(path_args or {})), **kwargs)
        _check_status(step, self.profile, response.status_code)
        self.replies[step] = response
        return response

    def account(self, step):
        browser = _client()
        browser.headers["origin"] = phase8.ORIGIN
        address = uuid4().hex + "@example.invalid"
        response = self.visit(browser, step, json={"email": address, "password": phase8.PASSWORD})
        self.principals.extend((address, response.json()["user"]["user_id"]))
        browser.headers["x-qcai-csrf"] = browser.cookies["qcai_auth_csrf"]
        return browser

    def run(self, settings):
        user = self.account("signup")
        self.visit(user, "consent")
        self.visit(user, "grant", json={"consent_class": "analytics", "granted": True})
        answers = {q.id: q.answer for q in store.get_course_store().quiz_keys.for_lesson(phase8.LESSON)}
        assert answers
        self.visit(user, "quiz", json={"lesson_slug": phase8.LESSON, "responses": answers})
        thread = self.visit(user, "thread", json={}).json()["id"]
        prompt = {"message": fake.QUESTION}
        answer = self.visit(user, "answer", json=prompt | {"thread_id": thread}).json()
        assert answer["decision"] == "answer" and answer["citations"] and answer["thread_id"] == thread
        self.visit(user, "follow", json={"message": "Why does it matter?", "thread_id": thread})
        abstention = self.visit(user, "abstain", json={"message": "What is the capital of France?"}).json()
        assert abstention["decision"] == "abstain" and not abstention["citations"]
        key = {"Idempotency-Key": uuid4().hex}
        first = self.visit(user, "keyed", json=prompt, headers=key)
        replay = self.visit(user, "replay", json=prompt, headers=key)
        assert first.json() == replay.json()  # The replay retains the canonical key order of stored JSON.
        self.visit(user, "ask", json={"question": fake.QUESTION})
        self.scan = _scan(settings)
        self.visit(user, "threads")
        self.visit(user, "detail", path_args={"thread_id": thread})
        for step in ("history", "record", "progress", "profile"):
            self.visit(user, step)
        self.visit(user, "update", json={"target_role": ROLE_WITH_TOP_GAP["optimization"], "weekly_goal_hours": 4,
                                        "preferred_pace": "balanced", "self_ratings": dict.fromkeys(learning_intelligence.SKILL_LABELS, 2)})
        self.visit(user, "checkin", json={"motivation_level": 3, "focus_level": 3, "energy_level": 3, "today_goal": "Practice"})
        for step in ("dashboard", "path", "gap"):
            self.visit(user, step)
        self.visit(user, "feedback", json=COACH_REQUEST)
        self.visit(user, "me")
        self.visit(user, "search", params={"query": fake.QUESTION})
        span = answer["citations"][0]["span_id"]
        assert span
        for step in ("span", "evidence"):
            self.visit(user, step, path_args={"span_id": span})
        replica = self.visit(user, "replica")
        if self.profile == DEV:
            ident = replica.json()["replica_id"]
            version = self.replies["record"].json()["record_version"]
        else:
            ident, version = "browser-" + uuid4().hex, None
        self.visit(user, "operation", json=phase8.batch(ident, 1, "fixture", version))
        for step, body in (("own", answer), ("own-abstain", abstention)):
            self.visit(user, step, path_args={"response_id": body["turn_id"]})
        hidden = _hidden_id(answer["turn_id"])
        assert bool(hidden) == (settings.two_pass_tutor == "shadow")
        self.visit(user, "hidden", path_args={"response_id": hidden or "shadow-" + str(uuid4())})
        self.visit(user, "export")
        self.visit(user, "erase", json={"password": phase8.PASSWORD})

        issued, headers = phase3._guest()
        cookie = issued.cookies[GUEST_TOKEN_COOKIE]
        issued.close()
        guest = _client()
        guest.cookies.set(GUEST_TOKEN_COOKIE, cookie)
        guest.headers.update(headers)
        self.visit(guest, "guest", json=prompt)
        self.visit(guest, "guest-history")
        self.visit(guest, "guest-export")
        second = self.account("signup2")
        self.visit(second, "second", json=prompt)
        second.cookies.set(GUEST_TOKEN_COOKIE, cookie)
        with pytest.MonkeyPatch.context() as identity:
            if self.profile == DEV:
                identity.setattr(settings, "learner_identity", "on")
            self.visit(second, "claim", headers={"x-guest-claim-csrf": headers["x-qcai-csrf"]})
        self.visit(second, "delete", json={"password": phase8.PASSWORD})
        assert list(self.replies) == list(STEPS)


UUID = re.compile(r"(?<!claim-)(?<![a-f0-9])(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})(?![a-f0-9])")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?")
ROW = re.compile(r'("(?:id|attempt_id)":\s*)\d+')


def _shadow_only_claims(rows):
    """A claim id is content-derived. Exempt only ids already bound to the corresponding delivered turn."""
    if not rows:
        return set()
    ids = re.compile(r"claim-[0-9a-f]{32}")
    parents = {row.shadowed_response_id for row in rows}
    with db.SessionLocal() as session:
        query = select(ResponseLedgerRecord.response_id, ResponseLedgerRecord.entry).where(
            ResponseLedgerRecord.response_id.in_(parents), ResponseLedgerRecord.delivery != "shadow")
        delivered = {key: set(ids.findall(entry)) for key, entry in session.execute(query)}
    hidden = set()
    for row in rows:
        hidden.update(set(ids.findall(row.entry)) - delivered.get(row.shadowed_response_id, set()))
    return hidden


def _raw_check(replies, rows, results):
    raw = "\n".join(part for response in replies for part in (response.text, str(response.headers.multi_items())))
    assert not re.search("shadow-" + UUID.pattern, raw)
    for claim in _shadow_only_claims(rows):
        assert claim not in raw
    for row in rows:
        for token in (row.response_id, row.entry_sha256, row.record_hash):
            assert token not in raw
    for text in [*phase3.PEDAGOGICAL_STRINGS, *(result.rendered.text for result in results if result.rendered)]:
        for ascii_only in (True, False):
            assert json.dumps(text, ensure_ascii=ascii_only)[1:-1] not in raw


def _headers(response, replace):
    headers = []
    for name, value in response.headers.multi_items():
        if name == "x-request-id":
            assert UUID.fullmatch(value)
        elif name == "content-length":
            assert int(value) == len(response.content)
            value = "<checked>"
        elif name == "retry-after":
            assert 0 <= int(value) <= 3600
            value = "<delay>"
        elif name == "x-ratelimit-reset":
            assert time.time() - 90 <= float(value) <= time.time() + 3602
            value = "<reset>"
        elif name == "set-cookie":
            value = re.sub(r"^[^=;]+=[^;]*", lambda m: m[0].split("=")[0] + "=<cookie>", value)
            value = re.sub(r"(?i)(; expires=)[^;]+", r"\1<expires>", value)
        elif name == "content-security-policy":
            value = re.sub(r"'nonce-[A-Za-z0-9+/=_-]+'", "'nonce-<nonce>'", value)
        headers.append((name, replace(value)))
    return tuple(sorted(headers))


def _quiz_operations(lines, attempt):
    """Only the allocated number can vary in the server's three operation ids (content.record_quiz_attempt)."""
    assert type(attempt) is int and attempt > 0
    seen = []
    for line in lines:
        row = json.loads(line)
        if row["table"] == "learner_record_operations" and row["record"]["replica_id"] == "server-content-v1":
            match = re.fullmatch(r"quiz-v2-([0-9]+)-(mastery|attempt|complete)", row["record"]["operation_id"])
            assert match and match[1] == str(attempt)
            seen.append(match[2])
            pattern = rf'("operation_id":\s*"quiz-v2-){attempt}(-{match[2]}")'
            line, count = re.subn(pattern, r"\1<attempt>\2", line)
            assert count == 1
        yield line
    assert sorted(seen) == ["attempt", "complete", "mastery"]


def _snapshot(run):
    # Catch leaks on the original bytes first. Number existing ids consistently across endpoints.
    # An export introduces ids in random row order, so first appearances there get no ordinal.
    labels = {}

    def normalize(value, *, export=False):
        for i, principal in enumerate(run.principals):
            value = value.replace(principal, f"<principal-{i}>")
        value = STAMP.sub("<time>", value)
        value = ROW.sub(r"\1<row>", value)
        value = re.sub(r'("server-content-v1":\s*)\d+', r'\1<row>', value)

        def identity(match):
            if export:
                return labels.get(match[0], "<id>")
            return labels.setdefault(match[0], f"<id-{len(labels)}>")

        return UUID.sub(identity, value)

    snapshot = {}
    for step, response in run.replies.items():
        headers = _headers(response, normalize)
        if step in ("export", "guest-export") and response.status_code == 200:
            lines = response.text.splitlines(keepends=True)
            if step == "export":
                lines = list(_quiz_operations(lines, run.replies["quiz"].json()["attempt_id"]))
            tables = Counter(json.loads(line)["table"] for line in lines)
            assert tables["qa_interactions"] and tables["tutor_turns"]
            body = len(lines), tables, sorted(normalize(line, export=True) for line in lines)
        else:
            body = normalize(response.text)
        snapshot[step] = (response.status_code, headers, body)
    return snapshot


def _equal(left, right):
    assert left.keys() == right.keys()
    for step in left:
        for index, part in enumerate(("status", "headers", "body")):
            if left[step][index] != right[step][index]:
                detail = ""
                if part == "body" and step in ("export", "guest-export") and isinstance(left[step][index], tuple):
                    # Diagnostics identify the affected tables without printing a row or an identifier.
                    def groups(lines):
                        grouped = {}
                        for line in lines:
                            name = re.search(r'"table":\s*"([a-z_]+)"', line)
                            grouped.setdefault(name[1] if name else "unknown", []).append(line)
                        return grouped
                    old, new = (groups(view[step][index][2]) for view in (left, right))
                    detail = " " + ", ".join(sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k)))
                raise AssertionError(f"changed {step} {part}{detail}")


@contextmanager
def _capture(run):
    real = TwoPassPipeline.run
    last, previous = _shadow_position()

    def observe(self, *args, **kwargs):
        result = real(self, *args, **kwargs)
        run.results.append(result)
        return result

    with pytest.MonkeyPatch.context() as change:
        change.setattr(TwoPassPipeline, "run", observe)
        yield
    assert LEGACY_APPENDS.drain(10)
    run.rows = _shadow_rows(after=last, previous=previous)
    _raw_check(run.replies.values(), run.rows, run.results)


def _check_links(rows, turns, copies):
    assert Counter(row.shadowed_response_id for row in rows) == Counter(turns * copies), "shadow turn links"


def _evidence(run, flags, events, previous):
    """Compare to requested settings, never infer which effects to require from what took place."""
    assert "learner.planner.degraded" not in events
    turns = [run.replies[k].json()["turn_id"] for k in ("answer", "follow", "abstain", "keyed", "guest", "second")
             if run.replies[k].status_code == 200]
    assert len(set(turns)) == len(turns) == (6 if run.profile == DEV else 5)
    copies = 2 if flags.get("ranking_shadow_generation") else 1
    active = flags["two_pass_tutor"] == "shadow"
    _check_links(run.rows, turns, copies if active else 0)
    assert Counter(row.response_id for row in run.rows) == Counter(r.response_id for r in run.results)
    assert SHADOW_GENERATION["failed"] == previous["failed"]
    assert SHADOW_GENERATION["runs"] - previous["runs"] == (len(turns) if copies == 2 else 0)
    if not active:
        return
    if flags["learner_planner"] == "shadow":
        assert "learner.planner.shadow" in events
    if flags["v1_pipeline"] == "off":
        return
    queue, ranking = run.scan
    if flags["v3_queue"] == "shadow":
        assert queue and queue.items_created > 0
    answered = 0
    for row in run.rows:
        entry = json.loads(row.entry)
        verification = entry["verification"]
        assert verification["mode"] == flags["v1_pipeline"]
        if flags["model_gateway"] == "shadow":
            panel = verification["v2"]
            assert panel["mode"] == "shadow"
            if entry["decision"] == "answer":
                answered += 1
                if run.profile == DEV:
                    assert panel["calls"] > 0
                else:
                    assert panel["degraded_mode"] == "ZERO" and panel["calls"] == 0
            if flags["ehmf"] == "shadow":
                assert verification["ehmf"]
    if flags["model_gateway"] == "shadow":
        assert answered > 0
        if flags["ranking"] == "shadow":
            # No provider is registered in the production profile. Only the scan is proven there.
            assert ranking and ranking.records > 0
            if run.profile == DEV:
                assert ranking.outcomes > 0
            else:
                assert ranking.outcomes == 0


def _switch(change, settings, profile, options):
    checked = _settings(profile, **options)
    flags = {k: getattr(checked, k) for k in (*FLAGS, "ranking_shadow_generation")}
    expected = dict.fromkeys(FLAGS, "off")
    if profile == PROD:
        expected["v1_pipeline"] = "shadow"
    assert flags == expected | {"ranking_shadow_generation": False} | options
    for key, value in flags.items():
        change.setattr(settings, key, value)
    reset_process_gateway()
    clear_shared_controls()
    reset_process_cache()
    return flags


@contextmanager
def _sweep_clock():
    # Both the calendar and the events it groups need the same date across UTC midnight. Stamp
    # only the three synthetic activity sources in the disposable database, in insertion order.
    anchor = learning_intelligence.datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    tick = 0

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return anchor.astimezone(tz) if tz else anchor.replace(tzinfo=None)

    def stamp(_mapper, connection, item):
        nonlocal tick
        assert connection.engine is db.engine
        tick += 1
        item.created_at = anchor - timedelta(hours=1) + timedelta(seconds=tick)

    with ExitStack() as stack:
        change = stack.enter_context(pytest.MonkeyPatch.context())
        change.setattr(learning_intelligence, "datetime", Fixed)
        for model in (QuizAttempt, QAInteraction, LearningPulse):
            event.listen(model, "before_insert", stamp)
            stack.callback(event.remove, model, "before_insert", stamp)
        yield Fixed


def _sweep(profile, caplog, *, only_all=False):
    caplog.set_level(logging.INFO, logger="qcai.tutor")
    with pytest.MonkeyPatch.context() as change, _sweep_clock() as fixed_clock:
        choices = dict(_profiles(profile))
        settings = _configure(change, profile, **choices["all"])
        rank.commission_static(db.SessionLocal, settings=settings)
        if profile == DEV:
            rank.commission_candidate(db.SessionLocal, "fake-delta-v1", settings=settings, clean=200)
        assert choices["all"]["two_pass_tutor"] == "shadow"
        results = []
        for name, options in choices.items():
            if only_all and name not in {"off", "all"}:
                continue
            flags = _switch(change, settings, profile, options)
            _scan(settings)  # Drain any previous observations before measuring the current journey.
            run = Journey(profile)
            previous = SHADOW_GENERATION.copy()
            caplog.clear()
            assert learning_intelligence.datetime is fixed_clock and fixed_clock is not datetime
            with _capture(run):
                run.run(settings)
            events = [getattr(record, FIELDS, {}).get("event") for record in caplog.records]
            results.extend(run.results)
            _evidence(run, flags, events, previous)
            if profile == DEV and name == "all":
                _ignored_mode_controls(run, flags, events, previous)
            if name == "generation":
                with pytest.raises(AssertionError):
                    _evidence(run, flags, events, SHADOW_GENERATION.copy())
            if name == "off":
                reference = _snapshot(run)
                if profile == DEV:
                    # Preserve an unrelated attempt after erasure so even SQLite must advance the
                    # quiz id. This database is private to the test. Do not change table metadata.
                    first_attempt = run.replies["quiz"].json()["attempt_id"]
                    with db.SessionLocal() as session:
                        session.add(QuizAttempt(user_id="fixture-" + uuid4().hex, lesson_slug=phase8.LESSON,
                                                score=0, responses={}))
                        session.commit()
            else:
                if profile == DEV:
                    assert run.replies["quiz"].json()["attempt_id"] != first_attempt
                _equal(reference, _snapshot(run))
        _ready_pair(settings, profile, results)


def _grounded(route):
    with pytest.MonkeyPatch.context() as change:
        settings = get_settings()
        for name in ("off", "tutor", "all"):
            with change.context() as inner:
                options = dict(_profiles(DEV))[name]
                probe = fake.TutorClientProbe()
                service = fake.install_grounded_service(inner, probe)
                flags = _switch(inner, settings, DEV, options)
                for key, value in flags.items():
                    inner.setattr(service.settings, key, value)
                run = Journey(DEV)
                browser = _client()
                identity = "phase12-" + uuid4().hex
                browser.headers.update({"x-demo-user": identity, "x-demo-role": "learner", "x-forwarded-for": identity})
                try:
                    with _capture(run):
                        first = browser.post(route, json={"message": fake.QUESTION})
                        assert first.status_code == 200 and probe.call_count == 1
                        run.replies["grounded"] = first
                        thread = first.json()["thread_id"]
                        assert thread
                        # The first shadow only runs after delivery. A leak can first affect the next request.
                        probe.client.outcomes.append(test_claude_tutor.final_message(test_claude_tutor.answer_payload("S1")))
                        run.replies["follow"] = browser.post(route, json={"message": "Why does it matter?", "thread_id": thread})
                finally:
                    browser.close()
                for answer in run.replies.values():
                    assert answer.status_code == 200 and answer.json()["provider"] == "anthropic"
                    assert answer.json()["decision"] == "answer" and answer.json()["citations"]
                    assert answer.json()["thread_id"] == thread
                assert probe.call_count == 2
                follow = probe.client.calls[1]["messages"][0]["content"][-1]["text"]
                assert "Previous question:" in follow and fake.QUESTION in follow and "Why does it matter?" in follow
                turns = [r.json()["turn_id"] for r in run.replies.values()]
                assert len(set(turns)) == 2
                assert [r.shadowed_response_id for r in run.rows] == (turns if name != "off" else [])
                if name == "off":
                    reference = _snapshot(run)
                    request = deepcopy(probe.client.calls)
                else:
                    if request != probe.client.calls:
                        raise AssertionError("changed grounded provider request")
                    _equal(reference, _snapshot(run))


def _ready_fields(reply, mode):
    assert reply.status_code == 200
    body = reply.json()
    for key in FLAGS:
        effective = key + "_mode" if key in ("ehmf", "ranking") else key
        assert body.pop(key + "_setting") == body.pop(effective) == getattr(mode, key)
    assert body["ehmf"]["stop"].pop("revert_required") is (None if mode.ehmf == "off" else False)
    assert body["ranking"]["stop"].pop("stopped") is (None if mode.ranking == "off" else False)
    shadow = body["slis"]["two_pass_shadow"]
    assert set(shadow) == {"scheduled", "phase2_bound_claim_ratio_baseline"}
    scheduled = shadow.pop("scheduled")
    assert type(scheduled) is int and scheduled == TWO_PASS_METRICS.snapshot(None)["scheduled"]
    return (body, _headers(reply, lambda v: UUID.sub("<id>", v))), scheduled


def _ready_pair(settings, profile, results):
    rows = _shadow_rows()
    assert rows and results and any(r.rendered for r in results)
    observations = []
    for name in ("off", "all"):
        mode = _settings(profile, **dict(_profiles(profile))[name])
        with pytest.MonkeyPatch.context() as change:
            for key in FLAGS:
                change.setattr(settings, key, getattr(mode, key))
            reply = _client().get("/ready")
        _raw_check([reply], rows, results)
        observations.append(_ready_fields(reply, mode))
    assert observations[0] == observations[1]


def _ready_turn(browser, headers, settings, run, active):
    """Measure both sides of a real delivery with fresh counters. Fix only the latency input."""
    class Timed(retrieval_metrics.RetrievalMetrics):
        def record_decision(self, surface, mode, gate, abstained, reason, latency_ms):
            super().record_decision(surface, mode, gate, abstained, reason, 1.0)

    with pytest.MonkeyPatch.context() as change:
        LEDGER_METRICS.reset()
        TWO_PASS_METRICS.reset()
        change.setattr(retrieval_metrics, "METRICS", Timed())
        before = run.replies["before"] = _client().get("/ready")
        start, scheduled = _ready_fields(before, settings)
        own = run.visit(browser, "answer", json={"message": fake.QUESTION}, headers=headers)
        assert own.json()["decision"] == "answer" and LEGACY_APPENDS.drain(10)
        after = run.replies["after"] = _client().get("/ready")
        end, now = _ready_fields(after, settings)
        assert scheduled == 0 and now == int(active)
        assert end[0]["slis"]["tutor_ledger"]["appended"]["legacy"] == 1
        return own, (start, end)


def _arena_subject(run, settings, active):
    # Only the planner varies. With the other write protections on the subject check is always active.
    with pytest.MonkeyPatch.context() as change:
        bearer = phase8._offline_bearer_claims(change, "off", {})
        for key in (*FLAGS, "learner_privacy", "learner_sync"):
            change.setattr(settings, key, "shadow" if active and key == "learner_planner" else "off")
        for step in ("arena-profile", "arena-ticket"):
            method, path = DIFFERENCES[step].split()
            reply = _client().request(method, path, headers=bearer)
            assert reply.status_code == (401 if active else 200)
            run.replies[step] = reply


@pytest.mark.parametrize("profile", [DEV, PROD])
def test_only_the_five_documented_mode_differences_are_exercised(profile, isolated):
    assert DIFFERENCES == {"flag": "POST /v3/flags", "bearer": "POST /assistant/chat",
                           "reserved": "POST /assistant/chat", "status": "GET /ready",
                           "arena-profile": "GET /arena/me", "arena-ticket": "POST /arena/ticket"}
    # These singletons are imported by name throughout the app. Reset the counters without
    # leaving their replacement dictionaries or the measured counts in any other test.
    with pytest.MonkeyPatch.context() as change, patch.dict(vars(LEDGER_METRICS)), patch.dict(vars(TWO_PASS_METRICS)):
        settings = _configure(change, profile)
        for mode in ("off", "all"):
            active = mode == "all"
            _switch(change, settings, profile, dict(_profiles(profile))[mode])
            run = Journey(profile)
            with _capture(run):
                browser = _client()
                headers = {"x-demo-user": "sweep-" + uuid4().hex}
                if profile == PROD:
                    browser = run.account("signup")
                    headers = {}
                own, readings = _ready_turn(browser, headers, settings, run, active)
                if not active:
                    baseline = readings
                else:
                    # After verifying the settings, stops and scheduled count, compare everything
                    # before and after. Only effects already visible on the same off turn may remain.
                    assert baseline == readings
                flag = browser.post("/v3/flags", json={"response_id": own.json()["turn_id"]}, headers=headers)
                assert flag.status_code == (200 if active and profile == DEV else 404)
                run.replies["flag"] = flag
                if profile == DEV:
                    _arena_subject(run, settings, active)
                    with change.context() as auth:
                        bearer = phase8._offline_bearer_claims(auth, "off", {})
                        missing = _client().post("/assistant/chat", headers=bearer, json={"message": fake.QUESTION})
                        assert missing.status_code == (401 if active else 200)
                        run.replies["bearer"] = missing
                    with change.context() as demo:
                        for key in ("learner_identity", "learner_sync", "learner_privacy"):
                            demo.setattr(settings, key, "off")
                        reserved = _client().post("/assistant/chat", headers={"x-demo-user": "acct-" + uuid4().hex},
                                                  json={"message": fake.QUESTION})
                        assert reserved.status_code == (403 if active else 200)
                        run.replies["reserved"] = reserved
        _ready_pair(settings, profile, run.results)


def _ignored_mode_controls(run, flags, events, previous):
    """Invalidate one independent observation at a time on the real all-shadow journey."""
    def refused(observation, history=events):
        with pytest.raises(AssertionError):
            _evidence(observation, flags, history, previous)

    refused(replace(run, rows=[], results=[]))
    # Keep the row count, response IDs, verification results and entries intact.
    for turn in ("turn-" + str(uuid4()), run.rows[1].shadowed_response_id):
        changed = SimpleNamespace(entry=run.rows[0].entry, response_id=run.rows[0].response_id,
                                  shadowed_response_id=turn)
        refused(replace(run, rows=[changed, *run.rows[1:]]))
    refused(run, [e for e in events if e != "learner.planner.shadow"])
    queue, ranking = run.scan
    refused(replace(run, scan=(replace(queue, items_created=0), ranking)))
    refused(replace(run, scan=(queue, replace(ranking, outcomes=0))))
    index = next(i for i, row in enumerate(run.rows) if json.loads(row.entry)["decision"] == "answer")
    row = run.rows[index]
    for part in ("mode", "v2", "ehmf"):
        entry = json.loads(row.entry)
        verification = entry["verification"]
        if part == "mode":
            verification["mode"] = "off"
        elif part == "v2":
            verification["v2"]["calls"] = 0
        else:
            verification["ehmf"] = None
        rows = run.rows.copy()
        rows[index] = SimpleNamespace(entry=json.dumps(entry), shadowed_response_id=row.shadowed_response_id,
                                      response_id=row.response_id)
        refused(replace(run, rows=rows))


def _capture_controls():
    """Append real rows with wrong and duplicate links. Only the hidden-ID lookup may filter by turn."""
    from httpx import Response

    def append(turn):
        entry = phase3.make_entry(delivery="shadow", shadowed_response_id=turn)
        phase3.append_ledger_entry(entry, session_factory=db.SessionLocal, budget_ms=5000)
        return entry.response_id

    first, second, other = ("turn-" + str(uuid4()) for _ in range(3))
    _, earlier = _shadow_position()
    old = append(other)
    loaded = []

    def track(row, context):
        loaded.append(row.response_id)

    def capture(turns):
        run = Journey(DEV, {"answer": Response(200, json={"turn_id": first})})
        loaded.clear()
        with _capture(run):
            ids = [append(turn) for turn in turns]
        assert [row.response_id for row in run.rows] == ids
        assert loaded == ids  # No earlier shadow payload was loaded, even to count it.
        return run.rows

    event.listen(ResponseLedgerRecord, "load", track)
    try:
        pair = capture([first, second])
        _check_links(pair, [first, second], 1)
        assert _hidden_id(first) == pair[0].response_id and _hidden_id(other) == old
        assert loaded == [row.response_id for row in pair]
        for wrong in ([first, other], [first, first]):
            rows = capture(wrong)
            with pytest.raises(AssertionError, match="shadow turn"):
                _check_links(rows, [first, second], 1)
    finally:
        event.remove(ResponseLedgerRecord, "load", track)

    assert _hidden_id(first) == pair[0].response_id
    assert len(_shadow_rows()) == earlier + 7
    with pytest.raises(AssertionError, match="shadow count"):
        _shadow_rows(after=pair[-1].seq, previous=earlier + 2)  # Omits the seed.


def test_identical_errors_leaks_and_one_sided_response_changes_are_detected():
    from httpx import Response

    for profile in (DEV, PROD):
        for status in (429, 404):
            with pytest.raises(AssertionError):
                _check_status("answer", profile, status)
        with pytest.raises(AssertionError):
            _check_status("hidden", profile, 200)
    record = SimpleNamespace(response_id="shadow-" + str(uuid4()), record_hash="a"*64, entry_sha256="b"*64,
                             shadowed_response_id="turn-" + str(uuid4()), entry="{}")
    rendering = SimpleNamespace(rendered=SimpleNamespace(text='A "synthetic" internal rendering.'))
    for token in (record.response_id, record.record_hash, record.entry_sha256, rendering.rendered.text,
                  "shadow-" + str(uuid4()), *phase3.PEDAGOGICAL_STRINGS):
        with pytest.raises(AssertionError):
            _raw_check([Response(200, json={"messages": [token]})], [record], [rendering])
    normal = Response(200, json={"decision_reason": "answer"})
    _raw_check([normal], [record], [rendering])
    before = _snapshot(Journey(DEV, {"answer": normal}))
    for changed in (Response(200, json={"decision_reason": "shadow"}),
                    Response(200, content=normal.content, headers={**normal.headers, "x-extra": "present"})):
        with pytest.raises(AssertionError, match="changed answer"):
            _equal(before, _snapshot(Journey(DEV, {"answer": changed})))


def test_export_binds_each_server_operation_to_the_current_quiz_attempt():
    """A PostgreSQL sequence advances after erasure. SQLite can reuse the largest erased row id."""
    from httpx import Response

    def export(attempt, *, number=None, change=None, extra=False):
        lines = [{"table": name, "record": {}} for name in ("qa_interactions", "tutor_turns")]
        for kind in ("mastery", "attempt", "complete"):
            operation = {"operation_id": f"quiz-v2-{number or attempt}-{kind}", "replica_id": "server-content-v1",
                         "logical_counter": 1}
            if kind == "mastery" and change:
                operation.update(change)
            lines.append({"table": "learner_record_operations", "record": operation})
        if extra:
            lines.append(lines[-1])
        wire = "".join(json.dumps(row) + "\n" for row in lines)
        return _snapshot(Journey(DEV, {"quiz": Response(200, json={"attempt_id": attempt}),
                                       "export": Response(200, text=wire)}))

    first = export(3)
    _equal(first, export(804))
    with pytest.raises(AssertionError):
        _equal(first, export(804, number=3))
    with pytest.raises(AssertionError):
        _equal(first, export(804, extra=True))
    for change in ({"operation_id": "quiz-v2-804-attempt"}, {"logical_counter": 2}, {"replica_id": "other"}):
        with pytest.raises(AssertionError):
            _equal(first, export(804, change=change))


def test_shadow_claim_ids_remain_visible_to_both_guards():
    from httpx import Response

    def body(digit):
        return Response(200, json={"claim": "claim-" + digit*32})

    with pytest.raises(AssertionError, match="changed answer"):
        _equal(_snapshot(Journey(DEV, {"answer": body("1")})), _snapshot(Journey(DEV, {"answer": body("2")})))
    hidden = SimpleNamespace(response_id="shadow-" + str(uuid4()), record_hash="a"*64, entry_sha256="b"*64,
                             shadowed_response_id="turn-" + str(uuid4()), entry=body("1").text)
    _raw_check([body("2")], [hidden], [])
    with pytest.raises(AssertionError):
        _raw_check([body("1")], [hidden], [])


def test_grounded_comparison_is_sensitive_to_a_prompt_change(isolated, monkeypatch):
    install = fake.install_grounded_service

    def altered(change, probe):
        service = install(change, probe)
        factory = probe.factory

        def wrap(key):
            client = factory(key)
            if service.settings.two_pass_tutor == "shadow" and not probe.call_count:
                send = client.beta.messages.stream

                def stream(**arguments):
                    if probe.call_count == altered_turn:
                        if altered_turn == 0:
                            arguments["system"] += " An extra instruction."
                        else:
                            block = arguments["messages"][0]["content"][-1]
                            assert "Previous question:" in block["text"]
                            block["text"] = block["text"].replace("Previous question:", "Previous question: shadow answer.")
                    return send(**arguments)

                change.setattr(client.beta.messages, "stream", stream)
            return client

        service.claude_client_factory = wrap
        return service

    monkeypatch.setattr(fake, "install_grounded_service", altered)
    for altered_turn in (0, 1):
        with pytest.raises(AssertionError, match="provider request"):
            _grounded("/assistant/chat")


def test_dashboard_calendar_survives_a_midnight_rollover(monkeypatch):
    class WallClock(datetime):
        instant = datetime(2026, 12, 24, 23, 59, 59, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(learning_intelligence, "datetime", WallClock)
    with db.SessionLocal() as session:
        user = "calendar-" + uuid4().hex

        def add_activity():
            # Supply the moving wall time to make every missing stamp observable on any test date.
            common = {"user_id": user, "created_at": WallClock.instant}
            session.add_all([QuizAttempt(**common, lesson_slug=phase8.LESSON, score=0, responses={}),
                             QAInteraction(**common, question=fake.QUESTION, answer="fixture", citations=[]),
                             LearningPulse(**common, session_minutes=10)])
            session.flush()

        def calendar():
            return (learning_intelligence._daily_activity(session, user),
                    learning_intelligence._activity_heatmap(session, user))

        with _sweep_clock():
            add_activity()
            initial = calendar()
            assert all(series[-1].events == 3 for series in initial)
            WallClock.instant += timedelta(seconds=2)
            assert initial == calendar()
            add_activity()
            final = calendar()
            for early, late in zip(initial, final, strict=True):
                assert early[-1].date == late[-1].date == "2026-12-24"
                assert late[-1].events == 6 and early[:-1] == late[:-1]
        assert calendar() != final
        session.rollback()
