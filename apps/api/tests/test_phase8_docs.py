"""Phase 8 authoring, ownership, and test traceability guards."""

import ast
import hashlib
import json
from pathlib import Path
import re

import pytest

from app import db_models
from app.core.authorization import ROUTE_POLICIES
from app.core.config import Settings
from app.core.config_package import FIRST_RETAINED_SCHEMA, LATEST_SCHEMA_VERSION
from app.core.phase8_settings import PHASE8_FLAGS
from app.services.erasure import RETENTION_EXEMPT_TABLES, guest_retention_age_columns, user_keyed_tables
from app.services.learner_record_planner import ADVANCED_THRESHOLD, FOUNDATION_THRESHOLD
from app.services.learner_record_privacy import CONSENT_CLASSES, CONSENT_VERSION
from app.services.learner_record_shadow import COMPLETION_THRESHOLD, PLANNER_BUDGET_MS
from app.services.learner_record_sync import ASSESSMENT_LIMIT, ASSESSMENT_WINDOW, MAX_ISSUED_REPLICAS
from app.services.ledger import SCHEMA_REVISION
from app.services.retention import retention_classes
from scripts.run_invariance_harness import LEVELS
from scripts.run_v1_fixtures import text_sha256
from test_phase3_docs import NARRATIVE


TESTS = Path(__file__).resolve().parent
APP = TESTS.parent / "app"
ROOT = TESTS.parents[2]
SPEC = ROOT / "docs" / "architecture" / "phase8-implementation-spec.md"
STRATEGY = ROOT / "docs" / "testing" / "test-strategy.md"
PHASE8_MODELS = (
    "LearnerIssuedReplica", "LearnerWriteGuard", "LearnerSubject", "LearnerGuestRevocation", "LearnerClaimAudit",
    "LearnerConsent", "LearnerConsentChange", "LearnerErasureAudit", "LearnerAdaptationStop", "LearnerAssessmentFact",
)
BASELINE = TESTS / "data" / "phase8_shared_baseline_v1.json"
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"
INPUT_RECORDS = (
    "docs/evaluation/phase3/three_plan_replay_v1.json",
    "docs/evaluation/phase4/v1_fixture_report_v1.json",
    "docs/evaluation/phase5/v2_fixture_report_v1.json",
    "docs/evaluation/phase6/v3_residual_report_v1.json",
    "docs/evaluation/phase7/golden_run_v1.json",
    "docs/evaluation/phase8/invariance_harness_report_v1.json",
    "docs/evaluation/phase9/ranking_replay_v1.json",
)
ERASURE_PROOF = "docs/evaluation/phase8/erasure_proof_v1.json"
# The Phase 8 evidence as Phase 8 merged it (spec 17.1): the clean source commit the input records named and each
# record's inputs.sha256 at that commit. Frozen history: a package bump regenerates the records (bump rule (v)) but
# never edits this Phase 8 module, so section 17.1 is always compared with these literals (Phase 11 verifier fix).
PHASE8_EVIDENCE_COMMIT = "c8f1c7034df6130c0ce4909beffffb8638f048e9"
PHASE8_EVIDENCE_DIGESTS = {
    "docs/evaluation/phase3/three_plan_replay_v1.json": "078610a9b1982069c80fdd86dee28f0831aa521b33be76923ef40fb6686e77c1",
    "docs/evaluation/phase4/v1_fixture_report_v1.json": "697d623903b4af77c3bc67fbe4a92c4753fb2d6c29d9c415a43af3b7d43ffd66",
    "docs/evaluation/phase5/v2_fixture_report_v1.json": "967526a70709480b0398983ef6c752da6f5ce1668dd0c2931e58e5c8fa21a11d",
    "docs/evaluation/phase6/v3_residual_report_v1.json": "0c6457125a26ab2f496b3343510919b9933443dd73dd7276ebd22ad84924dd1c",
    "docs/evaluation/phase7/golden_run_v1.json": "8c38703f8473beca9b03b851a07ad4347dcafe122ee2f574dbccb60b96e2d5b4",
    "docs/evaluation/phase8/invariance_harness_report_v1.json": "9499a999f08aaed31b49cfb7f07d8b187efa9015bf16ecd7431406db43593401",
    "docs/evaluation/phase9/ranking_replay_v1.json": "fc8451abb76fbcce90a120bb7e86ee6152436e32204dd1b8ebc1d9302ca6f224",
}
HAND_BACK_FIELDS = (
    "Rules that no longer fit", "Dated revision sections appended", "Proposed package pins", "Stopped items",
)
PLAN_QUOTE_LINES = {
    "L1573": "2) Server-issued replica clocks, monotonic counters, compare-and-set on record_version [Decision D-26].",
    "L1574": "3) Mastery from server-scored assessments [Risk R-42]; planner (Loop 2) [Evidence E-74].",
    "L1577": "5) Consent record, scheduled retention, export, erasure across all providers with receipt [Risk R-08].",
    "L1606": "Flags for planner and sync. Stop: any harness violation blocks adaptation (never evidence).",
    "L1924": "| H13  | Consent [Decision D-27]       | P8 start                       | Consent classes        |",
    "L3017": "- D-27 OPEN DECISION: consent classes before Phase 8 [Risk R-09]. PO, PI.",
    "L2987": "D-08 |IRB and OSF timing (PI)             |(a) before research use; (b) fixtures     |No Phase 10 [Assumption A-10]",
    "L2988": "     |                                    |first                                     |",
}
RETIRED_PHASE8_TEST_NAMES = {
    "test_plan_j_a_forged_or_revoked_guest_token_cannot_claim",
    "test_phase8_assessment_quota_and_server_clock_are_subject_scoped",
    "test_a_non_finite_preference_is_refused_on_postgres_and_never_a_500",
    "test_phase8_legacy_delete_account_erases_the_bound_subject",
    "test_phase8_shared_demo_fallback_cannot_erase",
    "test_phase8_an_explicit_demo_principal_can_resume_after_erasure",
}
API_EXPORTS_AT_PHASE5 = """
    getApiBaseUrl getClientApiBaseUrl fetchCourseOverview fetchCourseProgress fetchModule
    fetchLesson fetchLessonNotes createLessonNote askQuestion chatWithTeachingAssistant
    fetchTutorThreads fetchTutorThread createTutorThread fetchLearnerRecord postLearnerRecordOperations
    fetchQAHistory searchContent fetchMe registerAccount loginAccount
    logoutAccount deleteAccount postAnalyticsEvent postPublicWebVital fetchPublicWebVitalsSummary
    fetchServiceHealth submitSupportRequest recordQuizAttempt fetchArenaLeaderboard fetchOwnArenaProfile
    requestArenaTicket fetchArenaStatus fetchBuilderScenarios fetchBuilderProfile fetchBuilderFeed
    submitBuilderScenario shareBuilderScenario fetchLearningDashboard fetchAdaptivePath fetchSkillGapReport
    updateLearnerProfile createLearningCheckIn requestRealtimeFeedback fetchProjectCatalog fetchMyProjectSubmissions
    fetchProjectReviewQueue createProjectSubmission submitPeerReview retractProjectSubmission
""".split()


def _section(number):
    return SPEC.read_text(encoding="utf-8").split(f"\n## {number}. ", 1)[1].split("\n## ", 1)[0]


def _row(identifier):
    return next(line for line in _section(16).splitlines() if line.startswith(f"| {identifier} |"))


def _api_ci_runs():
    import yaml

    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    steps = yaml.safe_load(workflow)["jobs"]["api-and-evaluation"]["steps"]
    runs = [step["run"] for step in steps if "run" in step]
    marked = re.findall(r"(?m)^      # Phase 8\b[^\n]*\n(?:      #[^\n]*\n)*      - run: ([^\n]+)$", workflow)
    return runs, marked


def _names():
    return {
        node.name for path in TESTS.glob("test_*.py")
        for node in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(node, ast.FunctionDef)
    }


def _test_source_symbols(path, source):
    """Fingerprint Python declarations and TypeScript integration check bodies."""
    if path.endswith(".ts"):
        # The integration files use node:test with one call per check. Pin its body as well as its name.
        tests = list(re.finditer(r"^[ \t]*(?:it|test)(?:\.(?:skip|only|todo))?\(\s*(['\"])(.*?)\1\s*,", source, re.M))
        declarations = {"module setup": source[:tests[0].start()] if tests else source}
        boundaries = [test.start() for test in tests] + [len(source)]
        for match, end in zip(tests, boundaries[1:]):
            assert match[2] not in declarations, (path, match[2])
            declarations[match[2]] = source[match.start():end]
        return {name: hashlib.sha256(body.rstrip().encode()).hexdigest() for name, body in declarations.items()}
    declarations = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = (node.name,)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            names = tuple(child.id for target in targets for child in ast.walk(target)
                          if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store))
        else:
            continue
        for name in names:
            declarations.setdefault(name, []).append(ast.dump(node))
    return {name: hashlib.sha256("\n".join(nodes).encode()).hexdigest() for name, nodes in declarations.items()}


def _main_test_symbols(baseline):
    pinned = {**baseline["test_symbols"], **baseline["main_test_symbols"]}
    return {module: symbols for module, symbols in pinned.items() if module not in baseline["removed_on_main"]}


def _current_test_modules():
    paths = [*TESTS.rglob("*.py"), *(ROOT / "evaluation/tests").rglob("*.py"),
             *(ROOT / "apps/frontend/tests").rglob("*.test.ts")]
    return {path.name if path.parent == TESTS else path.relative_to(ROOT).as_posix() for path in paths}


def _phase8_test_module(module):
    name = Path(module).name
    return (name.startswith("test_phase8_") and name.endswith(".py")) or (
        name.startswith("phase8-") and name.endswith(".test.ts")
    )


def _test_changes(baseline):
    changed, removed = set(), set()
    for module, previous in baseline.items():
        path = (ROOT if "/" in module else TESTS) / module
        current = _test_source_symbols(module, path.read_text(encoding="utf-8"))
        changed.update((module, name) for name, digest in current.items() if previous.get(name) != digest)
        removed.update((module, name) for name in previous.keys() - current.keys())
    return changed, removed


def _without_renamed_test_references(text):
    return re.sub(r"(?i)renamed and replaced `[^`]+`", "", text)


def test_phase8_route_policies_form_one_block_after_the_learner_record_rows():
    keys = list(ROUTE_POLICIES)
    index = keys.index(("POST", "/learner-record/operations")) + 1
    phase8 = [key for key in keys if "Phase 8" in ROUTE_POLICIES[key].note]
    assert set(phase8) == {
        ("POST", "/learner-record/replicas"), ("POST", "/auth/guest-claim"), ("GET", "/auth/learner-consent"),
        ("PUT", "/auth/learner-consent"), ("GET", "/auth/learner-export"), ("POST", "/auth/learner-erasure"),
    }
    assert keys[index:index + len(phase8)] == phase8
    lib = ROOT / "apps" / "frontend" / "src" / "lib"
    assert re.findall(r"^export (?:async )?(?:function|const|type|class) (\w+)",
                      (lib / "api.ts").read_text(encoding="utf-8"), re.M) == API_EXPORTS_AT_PHASE5
    assert "export async function issueLearnerRecordReplica" in (lib / "learner-record-api.ts").read_text(encoding="utf-8")



def test_phase8_keeps_protected_acceptance_tests_at_the_phase7_baseline():
    # The Phase 9 merge updates the main baseline. Exclude only the permitted Phase 3 migration function.
    phase3 = (TESTS / "test_phase3_acceptance.py").read_text(encoding="utf-8")
    phase3 = re.sub(r"(?ms)^def test_plan_g_the_alembic_revision_is_reversible_and_refuses_to_drop_a_non_empty_ledger\(.*?(?=^def )", "", phase3)
    phase5 = (TESTS / "test_phase5_acceptance.py").read_text(encoding="utf-8")
    assert hashlib.sha256(phase3.encode()).hexdigest() == "e6f34990290d48b604b18314bcbcbd5f258a1b447870760229aaff98a22b162f"
    # Slice 12-7, P2-12-D-64. The Phase 5 table check ends before the Phase 12 section.
    assert hashlib.sha256(phase5.encode()).hexdigest() == "eac0ffe33f427346ba1b565a6f0f4efb07e2d1866378f1068ed93d05a2612dbf"


def test_phase8_docs_pd_204_states_the_engineering_constants_in_code():
    row = _row("PD-204")
    for value in (
        ASSESSMENT_LIMIT, MAX_ISSUED_REPLICAS, int(ASSESSMENT_WINDOW.total_seconds() / 60),
        int(ASSESSMENT_WINDOW.total_seconds()), FOUNDATION_THRESHOLD, ADVANCED_THRESHOLD,
        COMPLETION_THRESHOLD, PLANNER_BUDGET_MS, *LEVELS,
    ):
        assert str(value) in row
    assert all(value in row for value in ("409", "429", "once", "no server retry", "NDJSON", "zero counts", "retire"))
    assert f"{int(ASSESSMENT_WINDOW.total_seconds() / 60)} minutes" in row
    for index in range(200, 206):
        decision = _row(f"PD-{index}")
        assert re.search(r'L\d+: "', decision) and "future" not in decision
    quota = next(line for line in _section(4).splitlines() if "quota counts" in line)
    assert "authenticated principal's attempts" in quota and "subject's attempts" not in _section(4)


def test_phase8_docs_pd_quotes_match_the_plan_lines_verbatim():
    seen = {}
    for index in range(200, 206):
        for label, quote in re.findall(r'(L\d+): "([^"]+)"', _row(f"PD-{index}")):
            assert quote.replace(r"\|", "|") == PLAN_QUOTE_LINES[label], (index, label)
            seen[label] = quote
    assert set(seen) == set(PLAN_QUOTE_LINES)


def test_phase8_docs_section_1_records_the_h13_deviation():
    section = _section(1)
    assert all(value in section for value in ("H13", "L1566", "L1907", "P1-D-18", "P2-12-D-04", "DI-300", "DI-301"))
    assert all(value in section for value in ("tombstone", "synthetic mastery", "Notes, threads", "Stage-9", "R-03", "L938", "P2-12-D-05"))


def test_phase8_docs_di_300_names_its_open_items_and_blockers():
    row = _row("DI-300")
    assert all(value in row for value in (
        "DI-01", "DI-02", "DI-58", "DI-301", "DI-302", "DI-303", "DI-305",
        "network access", "production deploy", "No owner acceptance is recorded",
    ))
    assert "P2-12-D-05" in _row("DI-316") and "| Closed |" in _row("DI-316")


def test_phase8_docs_stopped_rows_record_an_open_owner_question():
    for line in _section(16).splitlines():
        if line.startswith("| DI-") and line.rstrip().endswith("| Stopped |"):
            assert "Owner question (open)" in line and "?" in line
    handback = _row("DI-318")
    assert all(term in handback for term in ("owner answered", "main track", "| Handed over |", "rule 12"))


def test_phase8_docs_the_di_rows_form_one_contiguous_table():
    from datetime import date

    spec = SPEC.read_text(encoding="utf-8")
    deferred = _section(16).split("\n### 16.2 Deferred items", 1)[1].strip()
    header, delimiter, *rows = deferred.split("\n\n", 1)[0].splitlines()
    assert header == "| # | Item | Who | State |"
    assert re.fullmatch(r"\|(?:\s*-{3,}\s*\|){4}", delimiter)
    citations = {int(value) for value in re.findall(r"\bDI-(3\d\d)\b", spec)}
    headings = set(re.findall(r"(?m)^#{2,6} (\d+(?:\.\d+)*)(?=[. ])", spec))
    ids = []
    for row in rows:
        match = re.fullmatch(r"\| DI-(3\d\d) \| (.+) \| ([^|]+) \| ([^|]+) \|", row)
        assert match is not None, row
        number, item, _, state = match.groups()
        ids.append(int(number))
        assert set(re.findall(r"§(\d+(?:\.\d+)*)", item)) <= headings, row
        if state not in {"Closed", "Handed over"}:
            assert "Blocked by:" in item, row
        if state == "Closed":
            closure = re.match(r"Closed (\d{4}-\d{2}-\d{2}) (.+)", item)
            assert closure is not None, row
            assert date.fromisoformat(closure[1]).isoformat() == closure[1], row
            if re.match(r"by (?:the )?owner\b", closure[2]):
                assert re.match(r"by owner decision P2-12-D-\d{2}\b", closure[2]), row
            else:
                assert re.match(r"(?:by|because|after|with) \S", closure[2]), row
        if state == "Stopped":
            assert "rule 12" in item and "Owner question (open)" in item, row
    assert ids == list(range(300, max(citations) + 1))
    assert set(ids) == citations
    scope = _row("DI-320")
    assert "§0.1" in scope and "| Closed |" in scope and "section-8.1" not in scope
    assert "Closed 2026-11-24 by owner decision P2-12-D-06" in scope
    ownership = _section(0).split("### 0.1", 1)[1]
    contracts_rule = next(line for line in ownership.splitlines() if line.startswith("| `tutor_pipeline/contracts.py` |"))
    assert "2026-11-24 by owner decision P2-12-D-06" in contracts_rule
    review = next(line for line in _section(18).splitlines() if line.startswith("| Review 6 |"))
    assert "`dbb53e7`" in review and "P2-12-D-06" in review


def test_phase8_docs_spec_headings_shapes_and_plan_quotes():
    spec = SPEC.read_text(encoding="utf-8")
    assert [int(name) for name in re.findall(r"^## (\d+)\.", spec, re.M)] == list(range(19))
    assert _section(18).count("| Round |") == 1 and not re.search(r"^#+ ", _section(18), re.M)
    assert _section(18).count("| Review 1 |") == 1
    assert _section(18).count("| Review 2 |") == 1
    assert _section(18).count("| Review 3 |") == 1
    assert _section(18).count("| Review 4 |") == 1
    assert _section(18).count("| Review 5 |") == 1
    assert _section(18).count("| Review 6 |") == 1
    assert _section(18).count("| Review 7 |") == 1
    for model in PHASE8_MODELS:
        line = next(line for line in _section(3).splitlines() if line.startswith(f"| `{model}` |"))
        listed = set(re.findall(r"`([a-z][a-z_]+)`", line.split("|")[2]))
        assert listed == set(getattr(db_models, model).__table__.c.keys()), model
    assert "Flags for planner and sync. Stop: any harness violation blocks adaptation (never evidence)." in _section(6)
    assert "residual: backups keep erased rows for a window." in _section(16)
    assert "AC-8-1 to AC-8-7 green; harness in CI." in _section(17)
    retention = (ROOT / "infra" / "cloudrun" / "retention-job.md").read_text(encoding="utf-8").split("\n## Phase 8\n")[1]
    assert all(name in retention for name in (
        "learner_claim_audits", "learner_erasure_audits", "learner_write_guards", "last_used_at", "updated_at", "tombstone",
    ))
    deployment = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    rollout = deployment.split("\n## Phase 8: ", 1)[1]
    assert "**Before the release.**" in rollout and "**After the deploy.**" in rollout
    assert "Settings refuse non-off values before the verified Phase 8 exit" in rollout
    assert "`phase8_exit_passed: false`" in rollout and "`learner_slis: {}`" in rollout
    for command in (
        "python scripts/config_package.py --check",
        "python scripts/run_invariance_harness.py --check docs/evaluation/phase8/invariance_harness_report_v1.json",
        "python scripts/prove_erasure.py --check docs/evaluation/phase8/erasure_proof_v1.json",
    ):
        assert command in rollout and command in _section(17)
    stamps = deployment.split("3. **Check the stamp:** `alembic current`.", 1)[1].split("\n4. ", 1)[0]
    revision_lines = re.findall(r"(?m)^   - `(20\d{6}_[a-z0-9_]+)( \(head\))?`:", stamps)
    create_all = next(line for line in stamps.splitlines() if "the tables came from `create_all`" in line)
    older_revisions = {revision for revision, head in revision_lines if not head}
    assert {revision for revision, head in revision_lines if head} == {SCHEMA_REVISION}
    assert set(re.findall(r"`alembic stamp (20\d{6}_[a-z0-9_]+)`", create_all)) == older_revisions | {"20261119_phase2_corpus_spans"}
    assert "`alembic stamp head`" in create_all and "Phase 8 image" in create_all and "Phase 8 tables" in create_all
    release_checks = rollout.split("**Before the release.**", 1)[1].split("**After the deploy.**", 1)[0]
    runs, _ = _api_ci_runs()
    package_checks = [cmd for cmd in runs if cmd.startswith("python scripts/config_package.py --check")]
    assert len(package_checks) == 1 + LATEST_SCHEMA_VERSION - FIRST_RETAINED_SCHEMA
    for phase in (5, 6, 7, 9):
        assert f"section 17 of the Phase {phase} spec except its retired v1 to v{FIRST_RETAINED_SCHEMA - 1} package checks" in deployment
    for text in (release_checks, _section(17)):
        assert re.findall(r"(?m)^(?:- `)?(python scripts/config_package.py --check[^`\n]*)", text) == package_checks
    proof_readme = (ROOT / "docs/evaluation/phase8/README.md").read_text(encoding="utf-8").split("`prove_erasure.py`", 1)[1]
    for document in (proof_readme, _section(12)):
        for code, reason in ((1, "drift"), (3, "failed proof"), (4, "dirty-tree write")):
            assert re.search(rf"\b{code}\b[^,.]*\b{reason}\b", document)
    for flag in PHASE8_FLAGS:
        assert flag.upper() in retention and flag.upper() in _section(6)
        assert flag.upper() in rollout


def test_phase8_docs_the_test_strategy_maps_every_test_module_the_phase_added():
    phase = STRATEGY.read_text(encoding="utf-8").split("\n## Phase 8 acceptance map", 1)[1].split("\n## ", 1)[0]
    added, changed = phase.split("### Phase 8 changes to existing test modules", 1)
    def rows(text):
        return dict(re.findall(r"^\| `([^\x60]+)\x60 \| (.+) \|$", text, re.M))
    declared = rows(added)
    authored = {module for module in _current_test_modules() if _phase8_test_module(module)}
    coverage = _section(13).split("### 13.2 Module coverage", 1)[1].split("### 13.3", 1)[0]
    assert set(declared) == set(rows(coverage)) == authored
    assert all(len(description) > 100 for description in declared.values())
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    changed_symbols, _ = _test_changes(_main_test_symbols(baseline))
    assert set(rows(changed)) == {module for module, _ in changed_symbols}
    assert "**Exit gate.**" in changed and "phase8_exit_passed" in changed
    names = _names()
    for text in (phase, _section(13), _section(18)):
        assert set(re.findall(r"`(test_\w+)`", _without_renamed_test_references(text))) <= names
    ac_lines = [line for line in phase.splitlines() if line.startswith("| AC-8-")]
    assert len(ac_lines) == 7 and all(re.search(r"`test_\w+`", line) for line in ac_lines)
    def mapped(text):
        return {match[1]: set(re.findall(r"`(test_\w+)`", match[2]))
                for match in re.finditer(r"^\| (AC-8-[1-7]) \| (.+) \|$", text, re.M)}
    coverage = mapped(_section(13).split("### 13.2 ", 1)[0])
    assert coverage == mapped(phase)
    assert "test_learner_record_merges_divergent_replicas_without_losing_completion" in coverage["AC-8-1"]
    current = _without_renamed_test_references(SPEC.read_text(encoding="utf-8"))
    assert not any(name in current for name in RETIRED_PHASE8_TEST_NAMES)


def test_phase8_docs_plan_j_map_names_real_regressions():
    def plan_j_rows(text):
        return {item: set(re.findall(r"`(test_\w+)`", tests))
                for item, tests in re.findall(r"(?m)^\| Plan J ([^|]+) \| ([^|]+) \|$", text)}

    spec = _section(13).split("### 13.2 ", 1)[0]
    strategy = STRATEGY.read_text(encoding="utf-8").split("\n## Phase 8 acceptance map", 1)[1].split("\n## ", 1)[0]
    mapping = plan_j_rows(spec)
    assert mapping == plan_j_rows(strategy)
    assert set(mapping) == {"parallel-batch merge", "ID-enumeration", "erasure over every user-keyed table",
                            "planner down gives static order"}
    tests = _names()
    assert all(names and names <= tests for names in mapping.values())
    assert "test_plan_j_subject_replica_receipt_and_export_ids_are_random_and_another_learner_s_read_as_missing" in mapping["ID-enumeration"]


def test_phase8_docs_section_14_names_the_ci_steps_phase8_adds():
    runs, marked = _api_ci_runs()
    section = _section(14)
    assert re.findall(r"(?m)^- `([^`]+)`", section) == marked
    (invariance,) = marked
    check = "python scripts/config_package.py --check"
    predecessors = [f"{check} --path apps/api/app/config_package/v{n}.json"
                    for n in range(FIRST_RETAINED_SCHEMA, LATEST_SCHEMA_VERSION)]
    assert predecessors
    index = runs.index(check)
    assert runs[index + 1:index + 1 + len(predecessors)] == predecessors
    assert [cmd for cmd in runs if cmd.startswith(check)] == [check, *predecessors]
    assert "run_invariance_harness.py --check" in invariance
    assert "capture_public_payloads.py --check" in runs[runs.index(invariance) - 1]
    assert "DI-317" in section
    # Retention notices cover older release instructions that still list the historical commands.
    floor = FIRST_RETAINED_SCHEMA
    for phase in (2, 3, 4, 5, 6, 7, 8, 9, 11):
        text = (SPEC.parent / f"phase{phase}-implementation-spec.md").read_text(encoding="utf-8")
        assert f"accepts v{floor} (`FIRST_RETAINED_SCHEMA`) through the shipped default" in text
        assert f"Versions 1 to {floor - 1} and their hash files" in text
        if phase in (3, 4, 5, 6, 7, 9):
            section_17 = text.split("\n## 17. ", 1)[1].split("\n## ", 1)[0]
            assert f"v1 to v{floor - 1} configuration packages are retired" in section_17.split("`--path`", 1)[0]
    _check_section_14_names_the_shipped_golden_record(_bump_texts(), _package_files(), LATEST_SCHEMA_VERSION)
    assert not re.search(r"checks v6 readability|v7 golden-set record", section, re.I)
    assert "--base-ref FETCH_HEAD" in section
    assert any("run_golden_set.py --check" in run and "--base-ref FETCH_HEAD" in run for run in runs)
    proof_test = "test_plan_f_the_committed_erasure_proof_matches_a_fresh_run"
    assert proof_test in _names() and f"`{proof_test}`" in section
    assert any("-m pytest" in run and "apps/api/tests" in run for run in runs)


def test_phase8_docs_the_bump_docstrings_name_v8_as_shipped():
    # Since Phase 11 (design E4 QC-03) the four bump docstrings and the Phase 5 budget row name no package version as the
    # shipped one (_check_bump_docstrings_name_no_version); the "v8" of the DI-320 rows below is kept: it records that the
    # contracts assertion was restored at v8 (P2-12-D-06 of 2026-11-24), a historical fact, not the shipped version.
    texts = _bump_texts()
    _check_bump_docstrings_name_no_version(texts, _package_files(), LATEST_SCHEMA_VERSION)
    _check_di_320_rows_name_the_historical_v8(texts, _package_files(), LATEST_SCHEMA_VERSION)


def _check_di_320_rows_name_the_historical_v8(texts, packages, latest):
    """The DI-320 rows (Phase 8 spec 13.3 and the two strategy rows) record that the contracts.py assertion was restored
    at v8 under P2-12-D-06 of 2026-11-24: their "v8" is that historical version, kept as a literal (Phase 11, design E4
    QC-03, reviewed and kept), not the shipped one, so the Phase 11 dry run at a later version still passes. Pure."""
    spec = texts["phase8 spec"]
    section_13 = spec.split("\n## 13. ", 1)[1].split("\n## ", 1)[0]
    inherited = next(line for line in section_13.splitlines()
                     if line.startswith("| `test_phase4_acceptance.py` | `test_phase4_docs_the_code_texts_name_the_shipped_package` |"))
    rows = [line for line in texts["test strategy"].splitlines() if line.startswith("| `test_phase4_acceptance.py` |") and "DI-320" in line]
    assert len(rows) == 2
    for row in (*rows, inherited):
        assert "DI-320" in row and "contracts.py" in row and "restored" in row and "v8" in row
        assert not re.search(r"preserv\w+[^.]*code-text checks", row, re.I)
    section_0 = spec.split("\n## 0. ", 1)[1].split("\n## ", 1)[0]
    section_16 = spec.split("\n## 16. ", 1)[1].split("\n## ", 1)[0]
    row = next(line for line in section_16.splitlines() if line.startswith("| DI-320 |"))
    assert "docstring-only" in section_0 and "| Closed |" in row


def test_phase8_docs_the_strategy_has_one_exit_gate_per_phase_section():
    sections = re.split(r"^## Phase (\d+) acceptance map[^\n]*\n", STRATEGY.read_text(encoding="utf-8"), flags=re.M)
    for number, body in zip(sections[1::2], sections[2::2]):
        exits = [line for line in body.splitlines() if line.startswith("**Exit gate.**")]
        assert len(exits) == 1, number
        assert f"Phase {number}" in exits[0] or f"phase{number}_exit_passed" in exits[0], number


def test_phase8_docs_the_authoritative_text_describes_current_behavior():
    spec = SPEC.read_text(encoding="utf-8").split("\n## 18. ", 1)[0]
    paths = [
        *APP.rglob("*.py"), *(APP.parent / "alembic").rglob("*.py"), *(ROOT / "scripts").glob("*.py"),
        ROOT / ".github" / "workflows" / "ci.yml",
        ROOT / "docs" / "adr" / "ADR-001-grounding-separation.md",
        ROOT / "docs" / "adr" / "ADR-003-learner-record-synchronization.md",
        ROOT / "docs" / "evaluation" / "phase8" / "README.md",
        ROOT / "docs" / "security" / "consent-schema.md",
        ROOT / "docs" / "security" / "identity-linking.md",
    ]
    phase3 = (ROOT / "docs" / "architecture" / "phase3-implementation-spec.md").read_text(encoding="utf-8")
    texts = {
        "Phase 8 spec": spec,
        "Phase 3 spec": phase3.split("### 18.4 Review history", 1)[0],
        "test strategy": STRATEGY.read_text(encoding="utf-8").split("## Phase 3 acceptance map", 1)[1],
    }
    for name in ("deployment.md", "observability.md", "retention-job.md"):
        value = (ROOT / "infra" / "cloudrun" / name).read_text(encoding="utf-8")
        heading = "## Phase 8" if name == "retention-job.md" else "## Phase 3"
        texts[name] = value.split(heading, 1)[1]
        assert "## Phase 8" in value
    for name in ("ADR-001-grounding-separation.md", "ADR-005-abstention-gate.md"):
        texts[name] = (ROOT / "docs" / "adr" / name).read_text(encoding="utf-8").split("## Revision 2026-11-19", 1)[1]
    paths.append(ROOT / "docs" / "evaluation" / "phase3" / "README.md")
    texts.update({str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in paths})
    for name, value in texts.items():
        assert not NARRATIVE.search(value), name
    assert not any(term in spec.lower() for term in ("when it lands", "as each feature lands", "before wiring"))


def test_phase8_docs_spec_section_10_names_every_learner_event_in_code():
    paths = [*APP.glob("api/routes/*.py"), *APP.glob("services/learner_record*.py"),
             APP / "services" / "tutor_orchestrator.py", ROOT / "scripts" / "run_invariance_harness.py"]
    events = set()
    for path in paths:
        events.update(re.findall(r'"((?:learner|subject)\.[a-z_.]+|analytics\.consent_withheld)"',
                                path.read_text(encoding="utf-8")))
    assert events and all(f"`{name}`" in _section(10) for name in events), events
    observability = (ROOT / "infra/cloudrun/observability.md").read_text(encoding="utf-8")
    assert observability.count("\n## Phase 12 ") == 1
    observability = observability.split("\n## Phase 8 ", 1)[1].split("\n## Phase 12 ", 1)[0]
    assert {len(re.findall(r"(?<!\\)\|", line)) for line in observability.splitlines() if line.startswith("|")} == {3}
    erasure_time = next(line for line in observability.splitlines() if line.startswith("| Erasure time |"))
    assert all(value in erasure_time for value in ('"account.delete"', '"learner.erasure"', "details.duration_ms"))


def test_phase8_docs_each_new_route_names_its_actual_rate_limit():
    new_routes = {route for route, policy in ROUTE_POLICIES.items() if "Phase 8" in policy.note}
    described = {
        ("POST", "/auth/guest-claim"): "Claim",
        ("POST", "/auth/learner-erasure"): "Self-service erasure",
        ("POST", "/learner-record/replicas"): "Replica issuance",
    }
    seen = set()
    limits = {}
    for name in ("auth", "learner_record"):
        tree = ast.parse((APP / "api/routes" / f"{name}.py").read_text(encoding="utf-8"))
        router = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "router" for target in node.targets))
        prefix = next(ast.literal_eval(arg.value) for arg in router.keywords if arg.arg == "prefix")
        for definition in (node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
            decorators = [decorator for decorator in definition.decorator_list if isinstance(decorator, ast.Call)
                          and isinstance(decorator.func, ast.Attribute) and isinstance(decorator.func.value, ast.Name)]
            for decorator in (call for call in decorators if call.func.value.id == "router"):
                route = (decorator.func.attr.upper(), prefix + ast.literal_eval(decorator.args[0]))
                if route not in new_routes:
                    continue
                seen.add(route)
                for limit in (call for call in decorators if call.func.value.id == "limiter"):
                    assert limit.func.attr == "limit" and len(limit.args) == 1
                    factory = limit.args[0]
                    assert isinstance(factory, ast.Lambda) and isinstance(factory.body, ast.Attribute)
                    assert isinstance(factory.body.value, ast.Call) and ast.unparse(factory.body.value.func) == "get_settings"
                    limits[route] = factory.body.attr
    assert seen == new_routes and set(limits) == set(described)
    identity = (ROOT / "docs/security/identity-linking.md").read_text(encoding="utf-8")
    for route, label in described.items():
        key = limits[route]
        default = Settings.model_fields[key].default
        for doc, display in ((_section(9), f"default {default}"), (identity, f"{default} by default")):
            assert re.search(rf"{re.escape(f'{label} uses `{key}` ({display})')}[^.]*\b429\b", doc), route


def test_phase8_docs_the_consent_schema_lists_the_retention_classes_in_code():
    doc = (ROOT / "docs" / "security" / "consent-schema.md").read_text(encoding="utf-8")
    names = {table.name for table in user_keyed_tables()}
    assert dict(re.findall(r"^\| `(\w+)` \| `([^\x60]+)\x60 \|$", doc, re.M)) == retention_classes()
    assert names | {"tutor_provider_attempts", "tutor_provider_accounting_movements",
                    "tutor_provider_invoice_months"} == retention_classes().keys()
    assert retention_classes()["user_accounts"] == "until-erasure"
    assert all(cls in doc for cls in (*CONSENT_CLASSES, CONSENT_VERSION, "LEARNER_PRIVACY=on"))


def test_phase8_docs_each_device_copy_disclosure_has_a_matching_proposal():
    frontend = ROOT / "apps/frontend/src/lib"
    disclosures = (frontend / "privacy-disclosures.ts").read_text(encoding="utf-8")
    current = {
        (key, field): text
        for key, block in re.findall(r'\{\s*key: "([^"]+)",(.*?)\n\s*\}', disclosures, re.S)
        for field, text in re.findall(r'(\w+):\s*"([^"]+)"', block)
        if "device copy" in text.lower()
    }
    assert current
    rows = re.findall(r"(?m)^\| `(qcai-[^`]+)` / `(\w+)` \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", _section(15))
    assert len(rows) == len(current)
    assert {(key, field): text.strip() for key, field, text, _, _ in rows} == current
    storage = (frontend / "learner-record-sync.ts").read_text(encoding="utf-8")
    constants = {key: variable for variable, key in re.findall(r'const (\w+) = "(qcai-[^"]+)";', storage)}
    for key, _, _, proposed, source in rows:
        assert proposed.strip() and "device copy" not in proposed.lower()
        assert "`apps/frontend/src/lib/learner-record-sync.ts`" in source and f"`{constants[key]}`" in source


def _unexplained_retention_skips(privacy_on):
    timestamped = {table.name for table in user_keyed_tables() if {"created_at", "updated_at"} & set(table.c.keys())}
    classified = set(guest_retention_age_columns(privacy_on))
    reasons = {name for name, reason in RETENTION_EXEMPT_TABLES.items() if reason.strip()}
    # The frozen path has no updated-at rule. This table's update age activates with privacy.
    separate = set() if privacy_on else {"learner_consents"}
    return timestamped - classified - reasons - separate


def test_retention_exempt_tables_each_have_a_reason(monkeypatch):
    from app.services import retention

    assert {"learner_subjects", "user_accounts", "user_sessions"} <= RETENTION_EXEMPT_TABLES.keys()
    assert all(reason.strip() for reason in RETENTION_EXEMPT_TABLES.values())
    assert all(not _unexplained_retention_skips(enabled) for enabled in (False, True))
    monkeypatch.setitem(retention._RETENTION_CLASSES, "notes", "until-erasure")
    assert _unexplained_retention_skips(True) == {"notes"}


def test_phase8_docs_adr_003_has_a_phase8_revision():
    adr = (ROOT / "docs" / "adr" / "ADR-003-learner-record-synchronization.md").read_text(encoding="utf-8")
    tail = adr.split("(Phase 8: server-issued replicas and compare-and-set)", 1)[1]
    assert all(text in tail for text in ("PD-201", "expected_record_version", "/learner-record/replicas"))


def test_phase8_docs_names_the_shared_files_and_changes_to_existing_tests():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert baseline["commit"] == "512b8a668f6bc95358183c4f173efb0daa44868c"
    assert baseline["main_commit"] == "d366e20980f1e26111ba9f45e95503715ec8564c"
    assert all(baseline[name] in _section(0) for name in ("commit", "main_commit"))
    main_symbols = _main_test_symbols(baseline)
    assert set(main_symbols) == {module for module in _current_test_modules() if not _phase8_test_module(module)}
    listed = set(re.findall(r"`([^ `]+)`", _section(7)))
    missing = set(baseline["shared_paths"]) - listed
    assert not missing, sorted(missing)

    table = _section(13).split("### 13.3 Changes to existing tests", 1)[1].split("### 13.4", 1)[0]
    rows = re.findall(r"^\| `([^`]+)` \| `([^`]+)` \| ([^|]+) \| ([^|]+) \|$", table, re.M)
    trace = {(module, name): (exception.strip(), reason.strip()) for module, name, exception, reason in rows}
    assert len(trace) == len(rows)
    changed, removed = _test_changes(main_symbols)
    assert set(trace) == changed, (sorted(changed - set(trace)), sorted(set(trace) - changed))
    assert all(exception and reason for exception, reason in trace.values())
    replaced = {
        (module, old_name)
        for (module, _), (_, reason) in trace.items()
        for old_name in re.findall(r"Renamed and replaced `([^`]+)`", reason)
    }
    assert replaced == removed, (sorted(removed - replaced), sorted(replaced - removed))
    for module, name in removed:
        if module.endswith(".py"):
            assert name in RETIRED_PHASE8_TEST_NAMES
    assert "test_a_non_finite_preference_is_refused_on_postgres_and_never_a_500" in STRATEGY.read_text(encoding="utf-8")


def test_phase8_docs_the_integration_base_is_the_latest_merged_main():
    intro = SPEC.read_text(encoding="utf-8").split("\n## 0. ", 1)[0]
    merges = re.findall(
        r"reached main as `([0-9a-f]{40})`[^.]*entered this branch in merge `([0-9a-f]{7,40})`", _section(0),
    )
    latest_base, merge = merges[-1]
    assert "The branch was cut at `98f7cc4`" in intro
    assert f"current integration base is Phase 9 main at `{latest_base[:7]}`, integrated in merge `{merge}`" in intro
    assert json.loads(BASELINE.read_text(encoding="utf-8"))["main_commit"] == latest_base


def _erasure_proof_digest_from_spec():
    match = re.search(
        rf"`{re.escape(ERASURE_PROOF)}` has record file SHA-256 after LF normalization `([0-9a-f]{{64}})`",
        _section(17),
    )
    assert match is not None
    return match[1]


def test_phase8_docs_the_erasure_proof_digest_ignores_crlf_checkouts(tmp_path, monkeypatch):
    proof = ROOT / ERASURE_PROOF
    crlf = tmp_path / proof.name
    crlf.write_bytes(proof.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
    assert b"\r\n" in crlf.read_bytes()
    read_bytes = Path.read_bytes

    def with_crlf_checkout(path):
        return read_bytes(crlf if path == proof else path)

    monkeypatch.setattr(Path, "read_bytes", with_crlf_checkout)
    test_phase8_docs_section_17_states_only_the_current_verification()


def test_phase8_docs_section_17_states_only_the_current_verification():
    section = _section(17)
    assert not re.search(r"^#+ .*Round \d", section, re.M)
    assert not re.search(r"\bv5\b[^\n.]*\bas predecessors\b", section)
    # Since Phase 11 (design E4 QC-03) 17.1 states the Phase 8 evidence as history: a package bump regenerates the
    # records with their own tools (bump rule (v)), so _check_section_17_binds_the_phase8_evidence binds the digests to
    # the records while they are still Phase 8's and otherwise requires one clean regeneration commit for all of them.
    _check_section_17_binds_the_phase8_evidence(_bump_texts(), _package_files(), LATEST_SCHEMA_VERSION)
    proof = ROOT / ERASURE_PROOF
    assert "inputs" not in json.loads(proof.read_text(encoding="utf-8"))
    assert _erasure_proof_digest_from_spec() == text_sha256(proof)
    assert "the proof has no inputs block" in section.lower()


@pytest.mark.parametrize("frozen", ["digest", "commit"])
def test_phase8_docs_section_17_refuses_a_changed_phase8_evidence(frozen):
    # Phase 11 verifier fix: once the records are regenerated they no longer carry the Phase 8 digests, so 17.1 is
    # compared with the frozen literals; a well-formed but changed digest or evidence commit must still fail.
    texts = _bump_texts()
    old = PHASE8_EVIDENCE_DIGESTS[INPUT_RECORDS[0]] if frozen == "digest" else PHASE8_EVIDENCE_COMMIT
    assert old in texts["phase8 spec"]
    texts["phase8 spec"] = texts["phase8 spec"].replace(old, "0" * len(old))
    with pytest.raises(AssertionError):
        _check_section_17_binds_the_phase8_evidence(texts, _package_files(), LATEST_SCHEMA_VERSION)


def _check_section_17_binds_the_phase8_evidence(texts, packages, latest):
    """Phase 11 (design E4 QC-03): section 17.1 lists every input record with its inputs digest at the Phase 8 merge and
    names one clean source commit, the Phase 8 evidence commit. The table and the commit always equal the frozen Phase 8
    literals PHASE8_EVIDENCE_DIGESTS and PHASE8_EVIDENCE_COMMIT, so the evidence cannot drift once the records move on.
    While the records carry that commit, each digest also equals its record's `inputs.sha256` (the Phase 8 rule). Once
    a change regenerates them (a package bump, rule (v)), every record that names a commit names one and the same clean
    40-hex commit and carries its own digest, which its CI `--check` compares with a fresh run. Pure: `texts` holds the
    spec and each record's text."""
    section = texts["phase8 spec"].split("\n## 17. ", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| `([^`]+\.json)` \| `([0-9a-f]{64})` \|$", section, re.M)
    digests = dict(rows)
    assert len(digests) == len(rows) and set(digests) == set(INPUT_RECORDS) == set(PHASE8_EVIDENCE_DIGESTS)
    for path in INPUT_RECORDS:
        assert digests[path] == PHASE8_EVIDENCE_DIGESTS[path], path
    assert "| Record | Inputs SHA-256 at the Phase 8 merge (record `inputs.sha256`) |" in section
    hexes = set(re.findall(r"\b[0-9a-f]{7,40}\b", section))
    assert hexes == {PHASE8_EVIDENCE_COMMIT}, hexes
    evidence_commit = PHASE8_EVIDENCE_COMMIT
    assert f"At the Phase 8 merge the reports were generated under package v8 from clean source commit `{evidence_commit}`." in section
    eight = [number for number, raw in packages.items() if raw.get("phase") == "8"]
    assert len(eight) == 1 and packages[eight[0]]["package_version"] == "8.0.0" and latest == max(packages)
    records = {path: json.loads(texts[path]) for path in INPUT_RECORDS}
    source_commits = {record["commit"] for record in records.values() if "commit" in record}
    assert len(source_commits) == 1, source_commits
    source_commit = next(iter(source_commits))
    assert re.fullmatch(r"[0-9a-f]{40}", source_commit), source_commit
    for path, record in records.items():
        assert re.fullmatch(r"[0-9a-f]{64}", record["inputs"]["sha256"]), path
        if source_commit == evidence_commit:
            assert digests[path] == record["inputs"]["sha256"], path


def _check_records_name_a_clean_source_commit(texts, packages, latest):
    """Phase 11 (design E4 QC-03): the Phase 7 spec 3.7 and the Phase 7 evidence README say the committed golden record
    names a clean source commit (the Phase 8 integration commit at the Phase 8 merge, the regeneration commit later),
    and it does. Pure, as above."""
    provenance = texts["phase7 spec"].split("\n### 3.7 ", 1)[1].split("\n### ", 1)[0]
    sentence = ("The committed record names a clean source commit without a `-dirty` suffix (at the Phase 8 merge, the Phase 8 "
                "integration source commit; after a later regeneration, the commit its code was committed in).")
    for text in (provenance, texts["docs/evaluation/phase7/README.md"]):
        assert sentence in text and "names the clean Phase 8 integration source commit" not in text
    assert re.fullmatch(r"[0-9a-f]{40}", json.loads(texts["docs/evaluation/phase7/golden_run_v1.json"])["commit"])


def _require_review_response_fields(response):
    for field in HAND_BACK_FIELDS:
        assert len(re.findall(rf"^- \*\*{re.escape(field)}\.\*\* \S.+$", response, re.M)) == 1, field


def test_phase8_docs_the_handback_check_requires_all_reconciliation_fields():
    section = _section(17).split("\n### 17.2 ", 1)[1]
    fields = tuple(re.findall(r"^- ([^\n]+)$", section, re.M))
    assert fields == HAND_BACK_FIELDS
    response = [f"- **{field}.** Evidence for this field." for field in fields]
    _require_review_response_fields("\n".join(response))
    for index, field in enumerate(fields):
        with pytest.raises(AssertionError, match=field):
            _require_review_response_fields("\n".join(response[:index] + response[index + 1:]))


def test_phase8_docs_shared_file_rules_resolve_inside_the_spec():
    spec = SPEC.read_text(encoding="utf-8").split("\n## 18. ", 1)[0]
    headings = set(re.findall(r"^#{2,6} (\d+(?:\.\d+)*)(?=[. ])", spec, re.M))
    references = set(re.findall(r"§(\d+(?:\.\d+)*)", spec))
    assert not references - headings, sorted(references - headings)
    assert not re.search(r"\b(?:hand-?off|brief)\b", spec, re.I)
    ownership = _section(0).split("### 0.1", 1)[1]
    assert all(term in ownership for term in (
        "ci.yml", "test-strategy.md", "bump-docstring", "test_phase3_acceptance.py", "test_phase5_acceptance.py",
        "package bump exception", "migration-head exception",
        "docs/architecture/ehmf-change-control.md", "docs/architecture/phase7-implementation-spec.md",
        "docs/evaluation/phase7/README.md",
    ))


PACKAGE_CHAIN_SOURCES = "`apps/api/app/config_package/` and `docs/evaluation/phase7/package_versions.json`"


def _package_files(directory=APP / "config_package"):
    """All generations for historical checks, with only the retained suffix coming from the runtime folder."""
    from package_history import with_history

    return with_history(directory)


def _phase_package(packages, phase):
    """The number of the one package file whose top-level `phase` is `phase` (a historical anchor names that package)."""
    numbers = [number for number, raw in packages.items() if raw.get("phase") == phase]
    assert len(numbers) == 1, (phase, numbers)
    return numbers[0]


def _plain(text):
    """`text` without backticks and comment markers, its whitespace collapsed (a sentence may wrap across lines)."""
    return " ".join(" ".join(line.strip().lstrip("#") for line in text.replace("`", "").splitlines()).split())


def _bump_texts():
    """Every text the bump guards of this module read, by name (Phase 11, design E4 QC-03)."""
    def docstring(path):
        return ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))

    texts = {f"services/{file}": docstring(APP / "services" / file) for file in (
        "tutor_followups.py", "tutor_pipeline/package_check.py", "tutor_pipeline/__init__.py", "tutor_pipeline/contracts.py")}
    texts["core/config_package.py"] = docstring(APP / "core/config_package.py")
    texts["scripts/config_package.py"] = docstring(ROOT / "scripts/config_package.py")
    texts["core/config_package.py source"] = (APP / "core/config_package.py").read_text(encoding="utf-8")
    texts["services/ranking/vocabulary.py source"] = (APP / "services/ranking/vocabulary.py").read_text(encoding="utf-8")
    for phase in (4, 5, 6, 7, 8, 9):
        texts[f"phase{phase} spec"] = (ROOT / f"docs/architecture/phase{phase}-implementation-spec.md").read_text(encoding="utf-8")
    texts["test strategy"] = STRATEGY.read_text(encoding="utf-8")
    texts["package_versions.json"] = (ROOT / "docs/evaluation/phase7/package_versions.json").read_text(encoding="utf-8")
    texts["docs/evaluation/phase7/README.md"] = (ROOT / "docs/evaluation/phase7/README.md").read_text(encoding="utf-8")
    for path in INPUT_RECORDS:
        texts[path] = (ROOT / path).read_text(encoding="utf-8")
    return texts


def _check_section_14_names_the_shipped_golden_record(texts, packages, latest):
    """Phase 11 (design E4 QC-03): section 14 names the golden-set record of the shipped package, with its historical
    `8.0.0` (the version of the package whose `phase` is "8"), and package_versions.json lists both that version and the
    shipped one. Pure: the test passes the tree's texts and package files, the Phase 11 dry run a package set one on."""
    section = texts["phase8 spec"].split("\n## 14. ", 1)[1].split("\n## ", 1)[0]
    version = packages[_phase_package(packages, "8")]["package_version"]
    history = [entry["version"] for entry in json.loads(texts["package_versions.json"])["entries"]]
    assert latest == max(packages) and version in history and packages[latest]["package_version"] in history, history
    assert f"checks the golden-set record of the shipped package (`{version}` at the Phase 8 merge)" in section
    assert not re.search(r"checks the `\d+\.\d+\.\d+` record", section)


def _check_bump_docstrings_name_no_version(texts, packages, latest):
    """Phase 11 (design E4 QC-03): the four bump docstrings and the Phase 5 tutor_followups row point to the shipped
    package and name no package version as current and no "vN since Phase M" chain; every package from v2 on keeps v2's
    budgets, as the docstring and the row say. Pure, as above."""
    budget = "the same values in every package file from v2 on"
    phrases = {
        "services/tutor_followups.py": f"the shipped configuration package's tutor_pipeline.budgets, {budget}",
        "services/tutor_pipeline/package_check.py": "every package file from v2 on; the shipped one is DEFAULT_PACKAGE_PATH",
        "services/tutor_pipeline/__init__.py": "every package file from v2 on; the shipped one is DEFAULT_PACKAGE_PATH",
        "services/tutor_pipeline/contracts.py":
            "pinned by sha256 in the shipped configuration package (`app.core.config_package.DEFAULT_PACKAGE_PATH`;",
    }
    assert latest == max(packages), (latest, sorted(packages))
    for name, phrase in phrases.items():
        doc = " ".join(texts[name].split())
        assert phrase in doc, name
        assert not re.search(r"\bv\d+ since Phase \d+|shipped (?:configuration )?package (?:is )?v\d+", doc), name
    row = next(line for line in texts["phase5 spec"].splitlines() if line.startswith("| `services/tutor_followups.py` |"))
    assert f"The docstring names the shipped package's budgets: {budget} (see {PACKAGE_CHAIN_SOURCES})." in row
    assert not re.search(r"\bv\d+ since Phase \d+", row)
    budgets = packages[2]["tutor_pipeline"]["budgets"]
    assert all(packages[number]["tutor_pipeline"]["budgets"] == budgets for number in packages if number >= 2)


def _check_shipped_package_texts(texts, packages, latest):
    """Phase 11 (design E4 QC-03): both config_package docstrings, the Phase 4 loader section, the Phase 6 refusal and
    default-path lines, the Phase 7 5.2, 5.3, 13.1 and 13.3 texts with the strategy's Phase 7 section, and the ranking
    vocabulary sentence (code and Phase 9 spec 3.1) name the shipped package without a version; their historical facts
    name the package whose `phase` is "8". DI-317 stays in both docstrings. LATEST_SCHEMA_VERSION is assigned from the
    newest named schema constant. Pure, as above."""
    sources = PACKAGE_CHAIN_SOURCES
    eight = _phase_package(packages, "8")
    assert eight <= latest == max(packages), (eight, latest)
    core = " ".join(texts["core/config_package.py"].split())
    cli = " ".join(texts["scripts/config_package.py"].split())
    assert f"Version {eight} (Phase 8) adds the learner policy" in core
    assert ("The shipped package is the file DEFAULT_PACKAGE_PATH names; each later version is described in its phase's spec "
            "and listed in docs/evaluation/phase7/package_versions.json.") in core
    assert ("Each earlier package that stays readable has a V<n>_PACKAGE_PATH constant with its retention record "
            "and its own ci.yml --check step.") in core
    assert "The default path is the shipped package (DEFAULT_PACKAGE_PATH)." in cli and "FIRST_RETAINED_SCHEMA" in cli
    assert "Each later package that stays readable has its own ci.yml --check --path step." in cli
    for doc in (core, cli):
        assert "DI-317" in doc and not re.search(r"shipped package (?:is )?v\d+|default path is v\d+", doc)
    loader4 = texts["phase4 spec"].split("### 5.2 Loader", 1)[1].split("\n### ", 1)[0]
    assert f"`DEFAULT_PACKAGE_PATH` names the shipped package (see {sources}): historically `v3.json` with Phase 4," in loader4
    assert f"`v{eight}.json` with Phase 8 (its spec 5, which adds `V{eight - 1}_PACKAGE_PATH`), and each later package with its own phase" in loader4
    phase6 = texts["phase6 spec"].splitlines()
    refusals = next(line for line in phase6 if "`test_v4_structural_errors_always_stop_the_load` applies its refusals" in line)
    assert f"to every package file from `v4.json` through the shipped package (`v4.json` to `v{eight}.json` with Phase 8)." in refusals
    assert "`LATEST_SCHEMA_VERSION + 1`, one past the shipped schema" in refusals
    assert not re.search(r"`schema_version=(?!5`)\d+`", refusals) and "and the shipped v" not in refusals
    assert any(line.startswith(f"- The default path is the shipped package (see {sources}; v{eight} with Phase 8).") for line in phase6)
    phase7 = texts["phase7 spec"]
    loader7, cli7 = (phase7.split(f"\n### {section} ", 1)[1].split("\n### ", 1)[0] for section in ("5.2", "5.3"))
    assert f"`DEFAULT_PACKAGE_PATH` names the shipped package (see {sources}; v{eight} with Phase 8)." in loader7
    assert f"The runtime accepts schemas {FIRST_RETAINED_SCHEMA} to `LATEST_SCHEMA_VERSION`." in loader7
    assert f"The default path is the shipped package (`DEFAULT_PACKAGE_PATH`; v{eight} with Phase 8)." in cli7
    acceptance = phase7.split("\n### 13.1 ", 1)[1].split("\n### 13.3 ", 1)[0]
    inherited = phase7.split("\n### 13.3 ", 1)[1].split("\n## ", 1)[0]
    strategy = texts["test strategy"].split("\n## Phase 7 ", 1)[1].split("\n## ", 1)[0]
    assert "the EHMF block carried into every later package" in acceptance
    for text in (inherited, strategy):
        assert f"the shipped package is the newest package file (see {sources}; v{eight} with phase 8)" in text.lower()
        for version in (4, 5):
            assert f"v{version} through the shipped package" in text
        assert not re.search(r"\bv[45] through v\d+", text)
    vocabulary = texts["phase9 spec"].split("\n### 3.1 Vocabulary", 1)[1].split("\n### ", 1)[0]
    sentence = "LATEST_SCHEMA_VERSION is the newest schema constant in core/config_package.py (LEARNER_SCHEMA_VERSION at Phase 8)."
    for text in (vocabulary, texts["services/ranking/vocabulary.py source"]):
        plain = _plain(text)
        assert sentence in plain and "LATEST_SCHEMA_VERSION follows" not in plain
    constants = {target.id: node.value for node in ast.parse(texts["core/config_package.py source"]).body
                 if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)}
    latest_value = constants["LATEST_SCHEMA_VERSION"]
    schema_numbers = {name: value.value for name, value in constants.items()
                      if name.endswith("_SCHEMA_VERSION") and isinstance(value, ast.Constant) and isinstance(value.value, int)}
    assert isinstance(latest_value, ast.Name) and latest_value.id in schema_numbers, ast.dump(latest_value)
    assert schema_numbers[latest_value.id] == max(schema_numbers.values()), schema_numbers


def test_phase8_docs_describe_the_shipped_package_and_inherited_version_guards():
    from io import StringIO
    from tokenize import COMMENT, generate_tokens

    # Since Phase 11 (design E4 QC-03) the config_package docstrings and the Phase 4, 6, 7 and 9 texts name the shipped
    # package without a version and keep their history as historical statements: _check_shipped_package_texts reads
    # every version from the package files. The test_config_package.py pattern (V5_RAW ... RAW) and the golden record are
    # files a bump edits (rule (vi) and (v)), so they stay here and follow LATEST_SCHEMA_VERSION.
    _check_shipped_package_texts(_bump_texts(), _package_files(), LATEST_SCHEMA_VERSION)
    phase6 = (ROOT / "docs/architecture/phase6-implementation-spec.md").read_text(encoding="utf-8")
    inherited = (TESTS / "test_phase6_acceptance.py").read_text(encoding="utf-8")
    assert "test_plan_i_ready_reports_package_v5_and_the_v3_fields_and_no_count" in phase6
    assert "makes no statement beyond the shared gateway stop's" in phase6
    assert "statement.startswith(\"SELECT gateway_stops.reason FROM gateway_stops\")" in inherited
    assert "SELECT learner_adaptation_stops.reason" not in inherited
    structural = (TESTS / "test_config_package.py").read_text(encoding="utf-8").split("def test_v4_structural_errors", 1)[1].split("\ndef ", 1)[0]
    assert 'payload["schema_version"] = LATEST_SCHEMA_VERSION + 1' in structural
    assert ", ".join([*(f"V{number}_RAW" for number in range(5, LATEST_SCHEMA_VERSION)), "RAW"]) in structural
    phase7 = (ROOT / "docs/architecture/phase7-implementation-spec.md").read_text(encoding="utf-8")
    provenance, loader, cli = (
        phase7.split(f"\n### {section} ", 1)[1].split("\n### ", 1)[0]
        for section in ("3.7", "5.2", "5.3")
    )
    evidence = ROOT / "docs/evaluation/phase7"
    readme = (evidence / "README.md").read_text(encoding="utf-8")
    record = json.loads((evidence / "golden_run_v1.json").read_text(encoding="utf-8"))
    assert record["pins"]["config_package"]["version"] == f"{LATEST_SCHEMA_VERSION}.0.0"
    assert re.fullmatch(r"[0-9a-f]{40}", record["commit"])
    for text in (provenance, loader, cli, readme):
        assert not any(stale in text.lower() for stale in (
            "default path is v6", "`default_package_path` is v6", "schema_version` 1-6", "51f4ba0",
        ))
    assert all(value in loader for value in ("`EHMF_SCHEMA_VERSION` (6)", "test data", "`FIRST_RETAINED_SCHEMA`", "DI-317"))
    acceptance = phase7.split("\n### 13.1 ", 1)[1].split("\n### 13.3 ", 1)[0]
    inherited_tests = phase7.split("\n### 13.3 ", 1)[1].split("\n## ", 1)[0]
    strategy = (ROOT / "docs/testing/test-strategy.md").read_text(encoding="utf-8")
    phase7_strategy = strategy.split("\n## Phase 7 ", 1)[1].split("\n## ", 1)[0]
    for text in (acceptance, inherited_tests, phase7_strategy):
        assert not re.search(r"shipped (?:package (?:is )?)?v[67]\b|v[67] is the default", text, re.I)
    assert "reads v6 explicitly" in acceptance
    assert "first EHMF package" in acceptance and "independent loader ceiling" in acceptance
    for text in (inherited_tests, phase7_strategy):
        assert "test data" in text and "DI-317" in text
    revision = r"(20\d{6}_phase\w+)"
    head_claim = re.compile(
        rf"\bhead(?: of `?\w+(?:\.py)?`?)?\s+(?:(?:is|at)\s+)?`?{revision}`?|"
        rf"`{revision}`\s+as (?:the )?head\b|`{revision} \(head\)`", re.I,
    )
    phase7_units = acceptance.split("\n### 13.2 ", 1)[1]
    strategy_rows = [line for line in strategy.splitlines() if line.startswith("|")]

    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    phase9_runbook = runbook.split("\n## Phase 9", 1)[1].split("\n## ", 1)[0]
    assert "`alembic current` shows `20261123_phase9_ranking`" in phase9_runbook

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    changed, _ = _test_changes(_main_test_symbols(baseline))
    comments = []
    for module in sorted({module for module, _ in changed if module.endswith(".py")}):
        source = ((ROOT if "/" in module else TESTS) / module).read_text(encoding="utf-8")
        spans = [node for node in ast.parse(source).body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (module, node.name) in changed]
        comments.extend(token.string for token in generate_tokens(StringIO(source).readline) if token.type == COMMENT
                        and any(node.lineno <= token.start[0] <= node.end_lineno for node in spans))

    for line in [*phase7_units.splitlines(), *inherited_tests.splitlines(), *strategy_rows,
                 *phase9_runbook.splitlines(), *comments]:
        for clause in re.split(r"(?<=[.!?])\s+|;", line):
            if re.search(r"\b(?:until Phase 8|before Phase 8|at the Phase [5679] release)\b", clause, re.I):
                continue
            for claim in head_claim.finditer(clause):
                assert next(value for value in claim.groups() if value) == SCHEMA_REVISION, line
    phase9_strategy = strategy.split("\n## Phase 9 ", 1)[1].split("\n## ", 1)[0]
    migration_rows = [
        row for text in (inherited_tests, phase7_strategy, phase9_strategy) for row in text.splitlines()
        if row.startswith(("- `test_response_ledger_migrations.py`", "| `test_phase3_acceptance.py`,",
                           "- `test_phase6_acceptance.py`", "| `test_phase6_acceptance.py` |"))
        and "head" in row
    ]
    assert len(migration_rows) == 6
    assert all(f"`{SCHEMA_REVISION}`" in row and "Phase 8, Phase 9, and Phase 7" in row for row in migration_rows)
    _check_records_name_a_clean_source_commit(_bump_texts(), _package_files(), LATEST_SCHEMA_VERSION)


def test_phase8_docs_phase6_m7_names_both_guest_retention_modes():
    phase6 = (ROOT / "docs/architecture/phase6-implementation-spec.md").read_text(encoding="utf-8")
    erasure = phase6.split("**M7. Erasure.**", 1)[1].split("\n**M8.", 1)[0]
    assert all(term in erasure for term in ("`LEARNER_PRIVACY=off`", "`LEARNER_PRIVACY=on`", "bound guests", "PD-205"))
    assert "legacy" in erasure or "Phase 6 guest-prefix rule" in erasure
    assert all(age == "created_at" for age in guest_retention_age_columns(False).values())
    assert "`created_at`" in erasure and "applies only to tables with" not in erasure
    for table, age in guest_retention_age_columns(True).items():
        if age != "created_at":
            assert f"`{table}`" in erasure and f"`{age}`" in erasure


def test_phase8_docs_distinguish_the_operator_stop_from_the_runtime_trigger():
    section = _section(1)
    for term in ("explicit operator harness run", "`--stop-sqlite`", "runtime stop-the-line trigger",
                 "learner state in an evidential prompt (plan 13.6)", "DI-319"):
        assert term in section
    row = _row("DI-319")
    assert all(term in row for term in (
        "runtime stop-the-line trigger", "Blocked", "tutor_pipeline/contracts.py", "gateway/tools.py", "Handed over",
    ))
    book = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("\n## Phase 8:", 1)[1]
    assert all(term in _section(6) for term in ("explicit operator", "runtime", "DI-319"))
    assert "runtime stop trigger to the main track" in book and "DI-319" in book
    for action in ("status", "stop --reason invariance", "clear --confirm"):
        command = f"`python -m app.workers.learner_planner {action}`"
        assert command in book and command in _section(10)
    assert "configured API database session" in book and "same transaction" in book
    for text in (book, _section(10)):
        for token in ("`already-stopped`", "`unchanged`", "Only inserts and deletes append success events",
                      "`actor_role=operator`", "`session_user`", "keyed digest"):
            assert token in text


def test_phase8_docs_explain_why_policy_fallbacks_are_not_degraded_logs():
    section = _section(1)
    row = next(line for line in section.splitlines() if line.startswith("- **Planner fallback signals.**"))
    assert all(term in row.lower() for term in (
        "flag-off", "no-consent", "held-stop", "static ordering", "do not generate fault alerts",
    ))
    slis = _section(10)
    assert all(term in slis for term in ("learner.planner.degraded", "No-consent", "held-stop", "budget overrun"))
