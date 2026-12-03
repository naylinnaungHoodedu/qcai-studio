"""The shipped non-development learner answer bodies, by sha256 (Phase 5 spec 12.2; design E12; plan D-05 freeze).

Run: python scripts/capture_public_payloads.py --write apps/api/tests/data/phase4_public_payloads_v1.json
     python scripts/capture_public_payloads.py --check apps/api/tests/data/phase4_public_payloads_v1.json

Outside development every learner-facing answer body must equal Phase 4's for the same inputs. The golden was written
on the Phase 4 application tree (main 98f7cc4), before any Phase 5 application change. One exception: R-18 (owner
decision P2-12-D-16) corrected a DOCX at source, so the inputs of the all_approved configuration changed, and on
2026-12-01 that configuration alone was re-captured, on the application tree of main 7b5e340 and the corrected DOCX: 292
of its 596 hashes changed. On 2026-12-03 the course readings (owner decision P2-12-D-36) changed the all_approved
corpus_version stamp, and that configuration alone was re-captured on the application tree of f778ad2 (PR #58): the same 292
hashes changed, and every body equals the previous capture's with corpus_version blanked. The governed (shipped, D-31)
hashes are Phase 4's, unchanged. CONFIGURATION_PROVENANCE records
each configuration's capture and the sha256 of its rows; --write refuses rows that are not the recorded capture's, so a
new capture first needs its own recorded reason. For every query of the public
score-floor fixture (apps/api/tests/data/score_floor_queries.json: 174 in-domain, 100 off-topic and 24 stopword-only
queries) and two configurations, it records the sha256 of the canonical JSON of:
  qa     QAEngine.ask(query), the legacy guard included (the POST /qa/ask body);
  tutor  TutorOrchestrator.chat(...) on an in-memory SQLite database with a fresh uuid4 demo learner, its thread_id
         and turn_id replaced by fixed placeholders (the POST /assistant/chat body, the legacy guard included).
Configurations:
  governed      ENVIRONMENT=production, governance on, the repository manifest (D-31: nothing approved, so every
                answer abstains)
  all_approved  the same settings with a temporary manifest approving every public-plane, bound item
No body is stored (bodies hold corpus text), only hashes. --check recomputes on the current tree and exits 1 on any
difference, also in the recorded provenance, the query count and path and every other declared field; it writes nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
for path in (REPO_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import os  # noqa: E402

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

QUERIES_PATH = API_ROOT / "tests" / "data" / "score_floor_queries.json"
REPO_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
DEFAULT_GOLDEN = API_ROOT / "tests" / "data" / "phase4_public_payloads_v1.json"
CAPTURED_ON_APP_TREE = "98f7cc4"  # the first capture of the file; CONFIGURATION_PROVENANCE says what each configuration holds now
CONFIGURATION_PROVENANCE = {
    "governed": {"captured_on_app_tree": "98f7cc4", "rows_sha256": "8d60245fb675596dfbd7f4fd6f39fec7edca9da18ded60040b4b9737af053481"},
    "all_approved": {
        "captured_on_app_tree": "f778ad2", "recaptured_on": "2026-12-03",
        "reason": "course readings (P2-12-D-36): the readings change only the all-approved corpus_version stamp; every "
                  "body is identical to the previous capture's with corpus_version blanked (1,192 rows)",
        "rows_changed": 292, "rows_sha256": "c9aff2722dde216e7f35aff15bb2ef70a046c8e02f98c6cd31b55c850a1d7abf",
        "previous": {
            "captured_on_app_tree": "7b5e340", "recaptured_on": "2026-12-01",
            "reason": "R-18 (P2-12-D-16): the corrected DOCX changes the all-approved corpus",
            "rows_changed": 292, "rows_sha256": "ac49b3856d736960620b5fe2c7d87310c79209d40855c2d5e0690a5ff2eb70e7",
            "previous": {"captured_on_app_tree": "98f7cc4", "rows_sha256": "cc999abbb82de280d471d494a7a6949b3578eea23011e74fb0a8d448d73477ac"}}},
}
CONFIGURATIONS = ("governed", "all_approved")
SURFACES = ("qa", "tutor")
PLACEHOLDERS = {"thread_id": "thread-placeholder", "turn_id": "turn-placeholder"}
EXIT_DIFFERENT = 1


def queries() -> list[str]:
    data = json.loads(QUERIES_PATH.read_text(encoding="utf-8"))
    return [item["query"] for item in data["in_domain"]] + list(data["off_topic"]) + list(data["stopword_only"])


def body_sha256(body: dict | list) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def rows_sha256(rows: list[dict]) -> str:
    return body_sha256(rows)


def provenance_problems(golden: dict) -> list[str]:
    """Each configuration whose rows are not the recorded capture's, and a provenance that is not the recorded one."""
    problems = [f"{name}: the rows are not the recorded capture's" for name in CONFIGURATIONS
                if rows_sha256(golden.get("configurations", {}).get(name, [])) != CONFIGURATION_PROVENANCE[name]["rows_sha256"]]
    if golden.get("configuration_provenance") != CONFIGURATION_PROVENANCE:
        problems.append("the recorded configuration provenance differs")
    return problems


def _settings(manifest: Path):
    from app.core.config import Settings

    return Settings(environment="production", enforce_corpus_governance=True, allowed_origins=["https://qantumlearn.academy"],
                    corpus_manifest_path=str(manifest))


def _capture(settings, items: list[str]) -> list[dict]:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.core.auth import AuthUser
    from app.core.db import Base
    from app.schemas import AssistantChatRequest
    from app.services.content_assembler import CourseStore
    from app.services.qa_engine import QAEngine
    from app.services.retrieval_engine import RetrievalEngine
    from app.services.teaching_assistant import TeachingAssistantService
    from app.services.tutor_orchestrator import TutorOrchestrator

    store = CourseStore(settings)
    engine = RetrievalEngine(store, settings)
    qa = QAEngine(engine, settings)
    tutor = TutorOrchestrator(TeachingAssistantService(engine, settings), settings)
    database = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    rows: list[dict] = []
    try:
        Base.metadata.create_all(bind=database)
        sessions = sessionmaker(bind=database, autoflush=False, expire_on_commit=False)
        for index, query in enumerate(items):
            rows.append({"surface": "qa", "query_index": index, "sha256": body_sha256(json.loads(qa.ask(query).model_dump_json()))})
            learner = AuthUser(user_id=f"guest-{uuid4()}", email=None, role="learner")
            with sessions() as db:
                response = tutor.chat(db, learner, AssistantChatRequest(message=query))
                db.rollback()
            body = json.loads(response.model_dump_json())
            for key, placeholder in PLACEHOLDERS.items():
                if key in body:
                    body[key] = placeholder
            rows.append({"surface": "tutor", "query_index": index, "sha256": body_sha256(body)})
    finally:
        database.dispose()
    return rows


def compute(items: list[str] | None = None) -> dict:
    from app.core.manifest_v2 import with_all_public_approved

    items = queries() if items is None else items
    configurations: dict[str, list[dict]] = {}
    with tempfile.TemporaryDirectory(prefix="qcai-public-payloads-") as temp:
        approved = Path(temp) / "manifest.json"
        approved.write_text(json.dumps(with_all_public_approved(json.loads(REPO_MANIFEST.read_text(encoding="utf-8")))), encoding="utf-8")
        for name, manifest in (("governed", REPO_MANIFEST), ("all_approved", approved)):
            configurations[name] = _capture(_settings(manifest), items)
    return {"golden": "qcai-public-payloads", "format_version": 1, "captured_on_app_tree": CAPTURED_ON_APP_TREE,
            "configuration_provenance": CONFIGURATION_PROVENANCE,
            "queries": {"path": QUERIES_PATH.relative_to(REPO_ROOT).as_posix(), "count": len(items)},
            "configurations": configurations}


def _same_json(left, right) -> bool:
    # Python equates True, 1 and 1.0. The captured record also pins their serialized types.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def differences(committed: dict, fresh: dict) -> list[str]:
    """Compare the declared metadata and each configuration's ordered response rows."""
    if not isinstance(committed, dict):
        return ["the golden must be a JSON object"]
    problems = [f"{key}: the declared value differs from the fresh capture's"
                for key in sorted((committed.keys() | fresh.keys()) - {"configurations"})
                if key not in committed or key not in fresh or not _same_json(committed[key], fresh[key])]
    configurations = committed.get("configurations")
    if not isinstance(configurations, dict) or configurations.keys() != fresh["configurations"].keys():
        return problems + ["the captured configurations differ"]
    for name, expected in fresh["configurations"].items():
        rows = configurations[name]
        if not isinstance(rows, list) or len(rows) != len(expected):
            problems.append(f"{name}: the captured rows differ")
            continue
        for row, original in zip(rows, expected, strict=True):
            if not _same_json(row, original):
                problems.append(f"{name}: {original['surface']} row for query {original['query_index']} differs from the golden's")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", type=Path)
    mode.add_argument("--check", type=Path)
    args = parser.parse_args(argv)
    fresh = compute()
    if args.write:
        problems = provenance_problems(fresh)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            print("not written: record the new capture and its reason in CONFIGURATION_PROVENANCE first", file=sys.stderr)
            return EXIT_DIFFERENT
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(json.dumps(fresh, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {args.write}: {sum(len(rows) for rows in fresh['configurations'].values())} body hashes")
        return 0
    committed = json.loads(args.check.read_text(encoding="utf-8"))
    problems = differences(committed, fresh) or provenance_problems(committed)
    if problems:
        for problem in problems[:20]:
            print(problem, file=sys.stderr)
        print(f"public payload check failed: {len(problems)} difference(s) from the golden", file=sys.stderr)
        return EXIT_DIFFERENT
    print(f"public payloads equal the golden: {sum(len(rows) for rows in fresh['configurations'].values())} bodies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
