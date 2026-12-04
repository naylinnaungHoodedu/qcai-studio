"""Phase 12 in-process tutor requests. Provider calls use the existing tutor test client."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.routing import APIRoute

from app.api.routes import assistant as assistant_route
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.config import Settings
from app.gateway import claude_tutor
from app.main import ROUTERS
from app.schemas import AssistantChatResponse, QAResponse, SearchResult, TutorTurnResponse
from app.services.content_assembler import CourseStore
from app.services.retrieval_engine import RetrievalEngine
from app.services.teaching_assistant import TeachingAssistantService
from app.services.tutor_orchestrator import TutorOrchestrator


QUESTION = "Why does routing depth matter?"
ANSWER_MODELS = (list[SearchResult], QAResponse, AssistantChatResponse, TutorTurnResponse)
ANSWER_ROUTES = sorted(
    (method, route.path)
    for router in ROUTERS for route in router.routes
    if isinstance(route, APIRoute) and route.response_model in ANSWER_MODELS
    for method in route.methods
)
CHAT_ROUTES = [path for _, path in ANSWER_ROUTES if path in {"/assistant/chat", "/tutor/turns"}]


def answer_request(client, method, path, question=QUESTION):
    identity = uuid4().hex
    headers = {"x-demo-user": f"phase12-{identity}", "x-demo-role": "learner", "x-forwarded-for": f"phase12-{identity}"}
    if method == "GET":
        return client.get(path, params={"query": question}, headers=headers)
    key = "question" if path == "/qa/ask" else "message"
    return client.post(path, json={key: question}, headers=headers)


class TutorClientProbe:
    """Defer construction until the gateway requests a client; retain its real fake stream-call history."""

    def __init__(self):
        self.client = None

    def factory(self, key):
        from test_claude_tutor import FakeAnthropicClient, answer_payload, final_message

        if self.client is None:
            self.client = FakeAnthropicClient(final_message(answer_payload("S1")))
        return self.client.factory(key)

    @property
    def call_count(self):
        return 0 if self.client is None else len(self.client.calls)


def install_grounded_service(monkeypatch, probe):
    manifest = Path(__file__).resolve().parents[3] / "corpus/public/manifest.json"
    settings = Settings(_env_file=None, environment="development", enforce_corpus_governance=True,
                        retrieval_gate="p1-floor", corpus_manifest_path=str(manifest), model_egress_providers=["anthropic"])
    store = CourseStore(settings)
    service = TeachingAssistantService(RetrievalEngine(store, settings), settings)
    orchestrator = TutorOrchestrator(service, settings)
    monkeypatch.setattr(assistant_route, "get_tutor_orchestrator", lambda: orchestrator)
    monkeypatch.setattr(assistant_route, "get_course_store", lambda: store)
    monkeypatch.setattr(claude_tutor, "_utc_now", lambda: datetime(2026, 12, 2, 12, tzinfo=UTC))
    service.claude_settings = ClaudeTutorSettings(_env_file=None, mode="grounded", expires_at=datetime(2026, 12, 25, tzinfo=UTC))
    service.claude_secrets = {claude_tutor.SECRET_REF: "test-fixture"}
    service.claude_client_factory = probe.factory
    return service
