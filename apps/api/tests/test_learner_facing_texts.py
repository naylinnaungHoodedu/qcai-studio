"""Learner-facing API texts follow the switches in force (findings TXT-04 and TXT-07 of the public-text review).

- While the Arena is offline (ARENA_ENABLED off, which every environment but development requires: Decision D-03), the
  adaptive path, the skill-gap report, the dashboard and the coach feedback name and link open surfaces only, and a gap
  card names games as evidence only for a skill whose level a game changes. While it is open they are what they were.
- The feedback on a learner's text says that fixed rules check that text, because no model and no learner evidence is used.
- The notice shown in place of an answer withdrawn by R1.2 stays true whether Claude answers are on or off, in a tutor
  thread and in the Q&A history, which lists tutor turns too. The stored answer never changes.
"""

from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.db_models import ArenaProfile, BuilderRun, QAInteraction, TutorMessage, TutorThread
from app.main import app
from app.services import learning_intelligence
from app.services.answer_history import WITHDRAWN_ANSWER
from app.services.project_studio import PROJECT_CATALOG
from app.services.store import get_course_store

ARENA_TITLE = "AI & Quantum Challenge Arena"
BUILDER_TITLE = "Microlearning Drag-and-Drop Builder"
ROUTING_LESSON = "/lessons/ai4qc-routing-and-optimization"
# A new learner of each role, every skill self-rated 2, has this skill as the largest gap.
ROLE_WITH_TOP_GAP = {
    "optimization": "Quantum Optimization Analyst",
    "quantum_hardware": "Applied Quantum Systems Engineer",
}
COACH_REQUEST = {
    "context_type": "project_submission",
    "project_slug": "routing-rescue-playbook",
    "content": "Routing depth raises the SWAP count of this QUBO, so the graph has to shrink first.",
}
OLD_ANSWER = "Routing depth is fully explained by the sources (grounded)."
OLD_CITATION = {"chunk_id": "doc-old-0001", "source_title": "Old source", "source_kind": "document",
                "section_title": "Old section", "excerpt": "An old excerpt."}


def _set_arena(monkeypatch, client: TestClient, enabled: bool) -> None:
    """The one switch the Arena's routes read; the public status confirms it."""
    monkeypatch.setattr(get_settings(), "arena_enabled", enabled)
    assert client.get("/arena/status").json()["enabled"] is enabled


def _new_learner(client: TestClient, top_gap: str) -> dict[str, str]:
    """A learner with the given largest gap and no Arena match."""
    user_id = f"texts-{uuid4().hex[:10]}"
    headers = {"x-demo-user": user_id, "x-demo-role": "learner", "x-forwarded-for": f"203.0.113.{uuid4().int % 250 + 1}"}
    profile = {"target_role": ROLE_WITH_TOP_GAP[top_gap], "weekly_goal_hours": 4, "preferred_pace": "balanced",
               "self_ratings": {skill: 2 for skill in learning_intelligence.SKILL_LABELS}}
    assert client.put("/insights/profile", headers=headers, json=profile).status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ArenaProfile).where(ArenaProfile.player_id == user_id)) == 0
    return headers


def _insights(client: TestClient, headers: dict[str, str]) -> dict[str, dict]:
    responses = {
        "path": client.get("/insights/path", headers=headers),
        "gaps": client.get("/insights/skill-gap", headers=headers),
        "dashboard": client.get("/insights/dashboard", headers=headers),
        "feedback": client.post("/insights/realtime-feedback", headers=headers, json=COACH_REQUEST),
    }
    assert {name: response.status_code for name, response in responses.items()} == dict.fromkeys(responses, 200)
    return {name: response.json() for name, response in responses.items()}


def _links(value) -> list[str]:
    if isinstance(value, dict):
        return [item for key, child in value.items() for item in ([child] if key == "href" else _links(child))]
    return [item for child in value for item in _links(child)] if isinstance(value, list) else []


def _names_the_arena(value) -> bool:
    return "arena" in json.dumps(value).lower()


def _opens(href: str) -> bool:
    store = get_course_store()
    kind, _, slug = href.lstrip("/").partition("/")
    return href in {"/builder", "/projects"} or slug in {"lessons": store.lessons, "modules": store.modules}.get(kind, {})


@pytest.mark.parametrize("top_gap", sorted(ROLE_WITH_TOP_GAP))
def test_nothing_sends_a_learner_to_the_arena_while_it_is_offline(monkeypatch, top_gap):
    client = TestClient(app)
    _set_arena(monkeypatch, client, False)
    insights = _insights(client, _new_learner(client, top_gap))

    assert [name for name, body in insights.items() if _names_the_arena(body)] == []
    links = _links(insights)
    assert len(links) > 10 and [href for href in links if not _opens(href)] == []
    path, gaps, coach = insights["path"], insights["gaps"], insights["dashboard"]["coach_feedback"]
    assert gaps["gaps"][0]["skill_id"] == top_gap
    assert [step["step_number"] for step in path["steps"]] == [1, 2, 3, 4]
    assert (path["steps"][3]["title"], path["steps"][3]["href"]) == (BUILDER_TITLE, "/builder")
    assert coach["recommended_actions"][2] == (
        "Finish with one retrieval activity in the builder to lock in the concept boundary.")
    # No card is lost or shown twice: the page keys each card on its link and title.
    cards = [(card["href"], card["title"]) for card in gaps["recommendations"]]
    assert len(cards) == len(set(cards)) == sum(
        len(learning_intelligence.RESOURCE_MAP[gap["skill_id"]][:2]) for gap in gaps["gaps"][:3])


@pytest.mark.parametrize("top_gap", sorted(ROLE_WITH_TOP_GAP))
def test_the_open_arena_is_recommended_as_before(monkeypatch, top_gap):
    client = TestClient(app)
    _set_arena(monkeypatch, client, True)
    insights = _insights(client, _new_learner(client, top_gap))

    step = insights["path"]["steps"][3]
    assert (step["title"], step["href"], step["recommendation_type"]) == (ARENA_TITLE, "/arena", "game")
    assert insights["dashboard"]["coach_feedback"]["recommended_actions"][2] == (
        "Finish with one retrieval activity in the arena or builder to lock in the concept boundary.")
    optimization = next(gap for gap in insights["gaps"]["gaps"] if gap["skill_id"] == "optimization")
    assert optimization["recommended_actions"][1] == ARENA_TITLE
    if top_gap == "optimization":
        card = insights["gaps"]["recommendations"][1]
        assert (card["title"], card["href"], card["recommendation_type"]) == (ARENA_TITLE, "/arena", "game")
        assert card["summary"] == "Use timed challenge rounds to stress-test optimization and hardware reasoning."
        assert card in insights["dashboard"]["recommendations"]


@pytest.mark.parametrize("top_gap", sorted(ROLE_WITH_TOP_GAP))
def test_the_switch_changes_the_arena_items_only(monkeypatch, top_gap):
    client = TestClient(app)
    headers = _new_learner(client, top_gap)
    _set_arena(monkeypatch, client, True)
    is_open = _insights(client, headers)
    _set_arena(monkeypatch, client, False)
    offline = _insights(client, headers)

    is_open["path"]["steps"][3].update(title=BUILDER_TITLE, href="/builder")
    assert offline["path"] == is_open["path"]
    substitute = learning_intelligence.ARENA_OFFLINE_RESOURCE
    for card in is_open["gaps"]["recommendations"]:
        if card["href"] == "/arena":
            card.update(substitute)
    for gap in is_open["gaps"]["gaps"]:
        gap["recommended_actions"] = [substitute["title"] if title == ARENA_TITLE else title for title in gap["recommended_actions"]]
        if gap["skill_id"] != "hybrid_architecture":  # the builder is the one game open to this learner
            gap["evidence"] = gap["evidence"].replace("games, ", "")
    assert offline["gaps"] == is_open["gaps"]
    # The path already puts that project on the dashboard, so the dashboard drops the Arena card and repeats nothing.
    others = [card for card in is_open["dashboard"]["recommendations"] if card["href"] != "/arena"]
    assert offline["dashboard"]["recommendations"] == others and len(others) >= 3
    coach = is_open["dashboard"]["coach_feedback"]
    coach["recommended_actions"][2] = coach["recommended_actions"][2].replace("the arena or builder", "the builder")
    assert offline["dashboard"]["coach_feedback"] == coach


def test_the_gap_evidence_names_games_only_where_a_game_counts_while_the_arena_is_offline(monkeypatch):
    """A gap card says what its level is made of. The skills named are compared with the levels a game really changes."""
    client = TestClient(app)
    _set_arena(monkeypatch, client, False)
    headers = _new_learner(client, "optimization")
    user_id = headers["x-demo-user"]
    labels = learning_intelligence.SKILL_LABELS

    def report() -> tuple[dict[str, float], dict[str, str]]:
        gaps = client.get("/insights/skill-gap", headers=headers).json()["gaps"]
        return {gap["skill_id"]: gap["current_level"] for gap in gaps}, {gap["skill_id"]: gap["evidence"] for gap in gaps}

    def sentences(with_games: set[str]) -> dict[str, str]:
        return {skill: "Current evidence blends your self-rating, tracked module mastery, "
                       f"{'games, ' if skill in with_games else ''}and submitted project work for {label.lower()}."
                for skill, label in labels.items()}

    levels, evidence = report()
    assert evidence == sentences({"hybrid_architecture"})

    with SessionLocal() as db:  # builder runs count toward one skill, another player's Arena profile toward none
        db.add_all([BuilderRun(user_id=user_id, scenario_slug="texts", placements={}, status="completed") for _ in range(5)])
        db.add(ArenaProfile(player_id=f"other-{user_id}", display_name="Fixture"))
        db.commit()
    built, evidence = report()
    assert {skill for skill in labels if built[skill] != levels[skill]} == {"hybrid_architecture"}
    assert evidence == sentences({"hybrid_architecture"})

    with SessionLocal() as db:  # Arena results from before it went offline still count toward two others
        db.add(ArenaProfile(player_id=user_id, display_name="Fixture", matches_played=3, skill_rating=1100, adaptive_level=3))
        db.commit()
    played, evidence = report()
    assert {skill for skill in labels if played[skill] != built[skill]} == {"optimization", "quantum_hardware"}
    assert evidence == sentences({"hybrid_architecture", "optimization", "quantum_hardware"})

    _set_arena(monkeypatch, client, True)
    assert report() == (played, sentences(set(labels)))  # as before while it is open


@pytest.mark.parametrize("enabled", [False, True], ids=["offline", "open"])
def test_the_coach_follows_the_switch_wherever_the_arena_stands_in_a_skills_resources(monkeypatch, enabled):
    """The feedback route shows the first resource of a skill. The Arena is second today, so put it first."""
    resources = learning_intelligence.RESOURCE_MAP["optimization"]
    monkeypatch.setitem(learning_intelligence.RESOURCE_MAP, "optimization", sorted(resources, key=lambda item: item["href"] != "/arena"))
    client = TestClient(app)
    _set_arena(monkeypatch, client, enabled)
    feedback = _insights(client, _new_learner(client, "optimization"))["feedback"]

    assert [card["href"] for card in feedback["suggested_resources"]] == ["/arena" if enabled else "/projects"]
    assert _names_the_arena(feedback) is enabled


@pytest.mark.parametrize("context_type, name", [("study_blocker", "study blocker"), ("project_submission", "project submission")])
def test_the_feedback_says_that_fixed_rules_check_the_text(context_type, name):
    """The two contexts the website sends. The feedback claims no live analysis and no use of the learner's evidence."""
    client = TestClient(app)
    learners = [_new_learner(client, top_gap) for top_gap in sorted(ROLE_WITH_TOP_GAP)]

    def feedback(headers: dict[str, str], content: str) -> dict:
        response = client.post("/insights/realtime-feedback", headers=headers, json={"context_type": context_type, "content": content})
        assert response.status_code == 200
        return response.json()

    for content, card_reason in [("How does a kernel work?", "Related skill: Applied QC+AI architecture."),
                                 ("Where do I start?", "Related skill: Hybrid workflow design.")]:
        first, second = (feedback(headers, content) for headers in learners)
        assert first == second  # two target roles, one answer: only the text counts
        assert first["summary"].startswith(
            f"Feedback on your {name}: fixed rules checked the length of your text and the topic words in it."
        )
        assert [card["reason"] for card in first["suggested_resources"]] == [card_reason]
        assert not any(claim in json.dumps(first).lower() for claim in ("live", "evidence", "detected", "analysis"))


@pytest.mark.parametrize("enabled", [False, True], ids=["offline", "open"])
def test_the_practice_step_of_a_finished_course_follows_the_switch(monkeypatch, enabled):
    """With every module complete the practice step is among the first three, so the dashboard and the coach show it."""
    progress = learning_intelligence.build_course_progress

    def finished(db, user_id):
        real = progress(db, user_id)
        return real.model_copy(update={"modules": [module.model_copy(update={"status": "completed"}) for module in real.modules]})

    monkeypatch.setattr(learning_intelligence, "build_course_progress", finished)
    client = TestClient(app)
    _set_arena(monkeypatch, client, enabled)
    dashboard = client.get("/insights/dashboard", headers=_new_learner(client, "optimization")).json()

    expected = ["/projects", "/arena" if enabled else "/builder", ROUTING_LESSON]
    assert [card["href"] for card in dashboard["recommendations"]] == expected
    assert [card["href"] for card in dashboard["coach_feedback"]["suggested_resources"]] == expected
    assert _names_the_arena(dashboard) is enabled


def test_production_settings_keep_the_arena_out_of_every_skill(monkeypatch):
    production = Settings(environment="production", allowed_origins=["https://learn.example"])
    for settings, is_open in ((production, False), (Settings(environment="development"), True)):
        monkeypatch.setattr(learning_intelligence, "get_settings", lambda settings=settings: settings)
        shown = {skill: learning_intelligence._skill_resources(skill) for skill in learning_intelligence.SKILL_LABELS}
        assert _names_the_arena(shown) is is_open
        assert (shown == learning_intelligence.RESOURCE_MAP) is is_open
        assert {skill: len(items) for skill, items in shown.items()} == {
            skill: len(items) for skill, items in learning_intelligence.RESOURCE_MAP.items()}


def test_the_offline_substitute_is_a_catalogued_project_that_counts_for_optimization():
    substitute = learning_intelligence.ARENA_OFFLINE_RESOURCE
    project = next(item for item in PROJECT_CATALOG if item["title"] == substitute["title"])
    assert learning_intelligence.PROJECT_SKILL_MAP[project["slug"]]["optimization"] > 0
    assert (substitute["href"], substitute["recommendation_type"]) == ("/projects", "project")


def test_the_withdrawal_notice_says_nothing_about_how_answers_are_made_now():
    withdrawal = "This answer came from an earlier version of the assistant that generated text, so it has been withdrawn."
    assert WITHDRAWN_ANSWER.startswith(withdrawal)
    rest = WITHDRAWN_ANSWER.removeprefix(withdrawal).strip()
    assert rest == "Your question is kept, and you can ask it again."


@pytest.mark.parametrize("mode", ["off", "grounded"])
def test_old_answers_stay_withdrawn_and_the_notice_true_with_claude_answers_on_and_off(monkeypatch, mode):
    """The notice's own words, on both surfaces: the old question is still there and is asked again. The new answer is
    Claude's when the mode is grounded (a fake client; no provider is called) and a contained one when it is off, so a
    notice that described current answers could not be true in both."""
    from test_claude_tutor import QUESTION, _tutor_api, OPEN

    api = _tutor_api(monkeypatch, OPEN)
    if mode == "off":
        api.service.claude_settings = ClaudeTutorSettings(mode="off")
    user_id, thread_id, lesson = api.user.user_id, f"thread-{uuid4()}", "ai4qc-routing-and-optimization"
    before = datetime(2026, 4, 6, 9, 0, tzinfo=UTC)
    old_reply = f"message-{uuid4()}"
    with SessionLocal() as db:
        db.add(TutorThread(id=thread_id, user_id=user_id, title="Routing", created_at=before, updated_at=before))
        db.flush()  # the thread row must exist before its messages (foreign key)
        db.add_all([
            TutorMessage(id=f"message-{uuid4()}", thread_id=thread_id, role="user", content=QUESTION, created_at=before),
            TutorMessage(id=old_reply, thread_id=thread_id, role="assistant", content=OLD_ANSWER, created_at=before + timedelta(seconds=1)),
            QAInteraction(user_id=user_id, lesson_slug=lesson, question=QUESTION, answer=OLD_ANSWER, citations=[OLD_CITATION], created_at=before),
        ])
        db.commit()

    asked = api.http.post("/assistant/chat", json={"message": QUESTION, "thread_id": thread_id, "lesson_slug": lesson})
    assert asked.status_code == 200, asked.text
    generator = "anthropic" if mode == "grounded" else None
    assert (asked.json()["provider"], len(api.client.calls)) == (("anthropic", 1) if generator else ("none", 0))
    thread = api.http.get(f"/assistant/threads/{thread_id}")
    history = api.http.get("/qa/history", params={"lesson_slug": lesson})

    answer = asked.json()["answer"]
    assert [(m["role"], m["content"], m["withdrawn"], m.get("generated_by")) for m in thread.json()["messages"]] == [
        ("user", QUESTION, False, None),
        ("assistant", WITHDRAWN_ANSWER, True, None),
        ("user", QUESTION, False, None),
        ("assistant", answer, False, generator),
    ]
    # The Q&A history lists the tutor's turns too, so the same notice stands beside a Claude answer there.
    new, old = history.json()
    assert (new["question"], new["answer"], new["withdrawn"]) == (QUESTION, answer, False)
    assert (old["question"], old["answer"], old["citations"], old["withdrawn"]) == (QUESTION, WITHDRAWN_ANSWER, [], True)
    for shown in (thread.text, history.text):
        assert OLD_ANSWER not in shown and "doc-old-0001" not in shown
    with SessionLocal() as db:  # replaced on reading only
        assert db.get(TutorMessage, old_reply).content == OLD_ANSWER
        stored = db.scalars(select(QAInteraction).where(QAInteraction.user_id == user_id).order_by(QAInteraction.created_at)).first()
        assert (stored.answer, stored.citations) == (OLD_ANSWER, [OLD_CITATION])
