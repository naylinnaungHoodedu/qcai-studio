"""Phase 11 operations documents (design E19; build plan C11; exit P "SLOs, runbooks, RACI filed", provisional until D-06
and D-18).

docs/operations/incident-process.md quotes plan 13.8's severities verbatim (L2412-2413) and the 24-hour SEV-1 record of
infra/cloudrun/FREEZE.md; docs/operations/raci.md is plan 13.8's table with roles only, under the A-9 banner (L2423);
no operations document, monitoring definition or runbook says an acceptance criterion passed (design E1: records say
"mechanism proven in CI" and name the deferred item). The Phase 11 spec never says an AC passed, and every file of
slice 11-A's dated changed-file record (docs/architecture/phase11a_changed_files.json) is in the design's 11-A list or names
the spec's SC-11A row that admits it (build plan C16; no git call). The test strategy's Phase 11 map names every API and
evaluation test module Phase 11 has added, and its slice 11-A new-tests table names every test of each new module.
"""

from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[3]
OPERATIONS = REPO_ROOT / "docs" / "operations"
# Plan 13.8, L2412-2413 (the line break of the plan joined by one space).
SEVERITIES_13_8 = ("SEV-1 unverified or licensed content delivered, data exposure, outage; SEV-2 SLO breach; SEV-3 single-learner "
                   "defect; SEV-1/2 post-mortems go in the tracked log [Decision D-13].")
# Plan 13.8, L2423.
A9_BANNER = "ASSUMPTION [A-9]: one person holds every R and A; the RACI binds once OPEN DECISION D-18 is taken."
# Plan 13.8, L2417-2421: activity, R, A, C, I.
RACI_ROWS = (
    ("merge", "Release Engineer", "Product Owner", "Security Lead", "PI"),
    ("deploy, rollback, incident", "Platform Owner", "Product Owner", "Security Lead", "PI"),
    ("schema or corpus migration", "Platform, Content", "Product Owner", "PI", "PI"),
    ("model, prompt, threshold", "ML Engineer", "PI", "Security Lead", "PI"),
    ("V3 adjudication", "Reviewer pool", "PI", "Content Owner", "PI"),
)
# The plan's exit P, quoted where a record cites it.
PLAN_EXIT = "AC-11-1 to AC-11-8 passed; SLOs, runbooks, RACI filed."


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _table(text: str, header: str) -> list[tuple[str, ...]]:
    lines = text.split(header + "\n", 1)[1].splitlines()[1:]
    rows = []
    for line in lines:
        if not line.startswith("|"):
            break
        rows.append(tuple(cell.strip() for cell in line.strip().strip("|").split("|")))
    return rows


def test_incident_process_quotes_the_13_8_severities():
    process = _read(OPERATIONS / "incident-process.md")
    assert f"> {SEVERITIES_13_8}" in process
    freeze = _read(REPO_ROOT / "infra" / "cloudrun" / "FREEZE.md")
    # FREEZE.md's emergency-change rule and the process agree on the 24-hour SEV-1 record.
    assert "with a SEV-1 incident record, within 24 hours" in freeze
    assert "A SEV-1 incident record is filed within 24 hours of the start, matching FREEZE.md." in process
    assert "`infra/cloudrun/FREEZE.md`" in process
    # Routing for one maintainer: SEV-1 pages, SEV-2 is one daily digest, SEV-3 a ticket.
    routing = dict((row[0], row[1]) for row in _table(process, "| Severity | Notification | Response |"))
    assert set(routing) == {"SEV-1", "SEV-2", "SEV-3"}
    assert routing["SEV-1"].startswith("`sev1-page`") and routing["SEV-2"].startswith("`sev2-daily-digest`") and routing["SEV-3"].startswith("`sev3-ticket`")
    # The tracked log exists and is where post-mortems go.
    index = _read(OPERATIONS / "incidents" / "INDEX.md")
    assert "`docs/operations/incidents/INDEX.md`" in process
    header = "| Id | Started (UTC) | Severity | Kind | Summary | Status | Post-mortem |"
    assert all(re.match(r"^INC-\d{4}-\d{2}-\d{2}", row[0]) and row[2] in ("SEV-1", "SEV-2", "SEV-3") for row in _table(index, header))


def test_raci_carries_the_a9_banner_and_roles_only():
    raci = _read(OPERATIONS / "raci.md")
    assert raci.splitlines()[2] == A9_BANNER
    rows = _table(raci, "| Activity | R | A | C | I |")
    assert tuple(rows) == RACI_ROWS
    roles = {"Release Engineer", "Product Owner", "Security Lead", "PI", "Platform Owner", "Platform, Content", "ML Engineer",
             "Reviewer pool", "Content Owner"}
    assert {cell for row in RACI_ROWS for cell in row[1:]} <= roles
    # Roles only: no address, handle or account anywhere in the document.
    assert "@" not in raci and not re.search(r"https?://", raci)
    assert not (REPO_ROOT / ".github" / "CODEOWNERS").exists() and not (REPO_ROOT / "CODEOWNERS").exists()


def _operations_records() -> list[Path]:
    paths = sorted(OPERATIONS.rglob("*.md"))
    paths += sorted((REPO_ROOT / "infra" / "monitoring").rglob("*.md")) + sorted((REPO_ROOT / "infra" / "monitoring").rglob("*.json"))
    paths += sorted((REPO_ROOT / "infra" / "cloudrun" / "runbooks").glob("*.md"))
    return paths


def test_no_operations_doc_says_an_ac_passed():
    paths = _operations_records()
    assert len(paths) >= 40, len(paths)
    for path in paths:
        text = _read(path).replace(PLAN_EXIT, "")
        where = path.relative_to(REPO_ROOT).as_posix()
        assert not re.search(r"\bAC-11-\d+[^.\n|]*\b(?:is |are |was |has )?(?:passed|met)\b", text, flags=re.IGNORECASE), where
        assert not re.search(r"AC-11-\d[^|\n]*\|\s*(?:Passed|Met|Green)\b", text), where
        assert not re.search(r"\bexit (?:gate )?(?:is |was )?passed\b", text, flags=re.IGNORECASE), where


# --- Disaster recovery (design E21, E25; build plan C12; AC-11-7) ---

DR_RUNBOOK = REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md"
# A gcloud CLI command line: the CLI name followed by its first lower-case group.
GCLOUD_COMMAND = re.compile(r"\bgcloud [a-z]")
WRITE_MARK, READ_MARK = "# cloud write, D-05 approval", "# cloud read, owner approval"
READ_VERBS = {"list", "describe"}


def test_dr_runbook_names_rpo_rto_cadence_count_before_boot_erasure_gate_teardown_and_repoint():
    from app.core.config_package import get_config_package

    dr = get_config_package().operations.dr
    runbook = _read(DR_RUNBOOK)
    objectives = dict((row[0], row[1]) for row in _table(runbook, "| Objective | Value |"))
    # The objectives are the package's (PD-81), not copies that drift.
    assert objectives["RPO with point-in-time recovery on"] == f"{dr.rpo_pitr_on_minutes} minutes"
    assert objectives["RPO with point-in-time recovery off"].startswith(f"{dr.rpo_pitr_off_hours} hours")
    assert objectives["Point-in-time recovery state"].startswith(dr.pitr_state) and "Q-03" in objectives["Point-in-time recovery state"]
    assert objectives["RTO, database tier"].startswith(f"{dr.rto_database_hours} hours")
    assert "the repoint is reported separately" in objectives["RTO, database tier"]
    assert objectives["Drill cadence"].startswith(dr.drill_cadence) and dr.drill_also_before in objectives["Drill cadence"]
    assert objectives["Drill environment"].startswith(dr.drill_environment)
    assert objectives["Backups"].startswith(f"{dr.backup_retention_count} retained") and objectives["Row-count tolerance"] == str(dr.row_count_tolerance)
    assert "PD-81" in runbook and "DI-154" in runbook
    # The scenarios of E21.
    scenarios = [row[0] for row in _table(runbook, "| Scenario | Recovery |")]
    assert scenarios == ["Instance loss", "Bad migration", "Logical corruption", "Accidental delete", "Billing or project suspension"]
    # Restore to a new instance; count before boot: restore, count, verify, then and only then connect.
    order = runbook.split("## The order\n", 1)[1].split("\n## ", 1)[0]
    assert "Restore, count, verify, then and only then connect any API or job." in order
    steps = re.findall(r"^\d\. \*\*([^*]+)\*\*", order, flags=re.MULTILINE)
    assert steps == ["Pause the retention job first.", "Restore to a new instance.", "Count.", "Verify.", "Erasure gate", "Repoint",
                     "Repoint and resume the retention job"], steps
    # The pause command sits in step 1, before the restore, and nowhere after it: the retention job deletes rows.
    pause = "gcloud scheduler jobs pause qcai-retention-daily"
    assert runbook.count(pause) == 1 and order.index(pause) < order.index("2. **Restore to a new instance.**")
    assert "an in-place restore happens only on an owner decision recorded before it starts" in order
    assert "Count before anything connects" in order and "`retention-job.md`" in order
    # Retired chains, the erasure gate before any repoint, and the repoint itself.
    assert "## Retired chains" in runbook and "--expect-ledger-head" in runbook and "retired" in runbook
    gate = runbook.split("## Erasure gate (R-08, DI-309)\n", 1)[1].split("\n## ", 1)[0]
    assert "The repoint is blocked until" in gate and "SEV-1 privacy incident" in gate and "DI-309" in gate
    repoint = runbook.split("## Repoint\n", 1)[1].split("\n## ", 1)[0]
    assert "--update-env CLOUD_SQL_CONNECTION_NAME=" in repoint and "accepts only `CLOUD_SQL_CONNECTION_NAME`" in repoint
    assert "c-<commit[:12]>-r<6 hex>" in repoint and "INFERRED" in repoint
    assert pause not in repoint and "paused since order step 1" in repoint and "gcloud run jobs update qcai-retention" in repoint
    assert repoint.index("gcloud run jobs update qcai-retention") < repoint.index("gcloud scheduler jobs resume qcai-retention-daily")
    # Drill hygiene: the IAM connector and a one-time password on the drill's clone and scratch copies, no URL on argv or
    # in a file, a mandatory teardown confirmed by an instance listing, and the lifetime.
    hygiene = runbook.split("## Drill hygiene (mandatory, every drill)\n", 1)[1].split("\n## ", 1)[0]
    for needed in ("IAM connector", "one-time password set on the drill's clone and scratch copies only, never on `qcai-db`",
                   "never on a command line and never in a file",
                   "delete the scratch and clone instances and confirm with an instance listing", "the drill's lifetime"):
        assert needed in hygiene, needed
    # Tier L is a required CI step and a restore-gate stop; only Tier C evidences AC-11-7.
    tiers = runbook.split("## Tier L (CI) and Tier C (Cloud SQL)\n", 1)[1].split("\n## ", 1)[0]
    assert "restore-gate stop" in tiers and "It does not evidence AC-11-7." in tiers and "Only Tier C evidences AC-11-7" in tiers
    # The downgrade notes.
    downgrades = runbook.split("## Downgrades\n", 1)[1].split("\n## ", 1)[0]
    assert "`20261122_phase5_gateway_controls` and `20260827_cs595_increment`" in downgrades and "never run them" in downgrades
    assert "`20261123_phase8_learner` refuses while any Phase 8 table holds a row, and it has no `allow_` flag" in downgrades
    # The table set is read from the schema, never a number in the runbook.
    assert not re.search(r"\b(5[0-9]|6[0-9]) tables\b", runbook)
    # deployment.md: the image ships the migrations now, and the stale banner is gone.
    deployment = _read(REPO_ROOT / "infra" / "cloudrun" / "deployment.md")
    assert "the image does not ship them" not in deployment and "**Not run yet.**" not in deployment
    assert "The API image ships the migrations (`/app/alembic` and `/app/alembic.ini`, Phase 11, PD-83)" in deployment
    assert "## Phase 11: disaster recovery and the migrations in the image (slice 11-A)" in deployment
    assert "Four rollouts ran this way on 2026-11-17 and 2026-11-18" in deployment
    assert len(list((REPO_ROOT / "deploy" / "records").glob("*.json"))) >= 4


def test_every_gcloud_line_in_the_dr_runbook_is_marked_cloud_write_d05():
    runbook = _read(DR_RUNBOOK)
    lines = [line for line in runbook.splitlines() if GCLOUD_COMMAND.search(line)]
    assert len(lines) >= 11, len(lines)
    for line in lines:
        command = line.split("#", 1)[0].split()
        verb = command[3] if command[1] in {"sql", "run", "scheduler"} and len(command) > 3 else command[2]
        if line.rstrip().endswith(READ_MARK):
            assert verb in READ_VERBS, line
        else:
            assert line.rstrip().endswith(WRITE_MARK), line
    # Every write the recovery needs is among them, each marked.
    for write in ("gcloud sql instances clone", "gcloud sql backups restore", "gcloud sql instances delete", "gcloud sql users set-password",
                  "gcloud run jobs update", "gcloud scheduler jobs pause"):
        assert any(line.startswith(write) and line.rstrip().endswith(WRITE_MARK) for line in lines), write


# Build plan C12 (p11A_build_plan.md section 3): "Every gcloud line marked "cloud write, D-05 approval"." The read mark is
# a deviation from it, so the runbook records it wherever a read mark is used, for C16's spec-conflict record.
MARKS_RECORD = "**The two marks (a deviation from build plan C12, recorded for C16's spec-conflict and deviation record).**"


def test_the_cloud_read_mark_is_a_recorded_deviation_from_the_build_plan():
    runbook = _read(DR_RUNBOOK)
    drill = _read(REPO_ROOT / "scripts" / "restore_drill.py")
    gcloud_lines = [line.rstrip() for line in runbook.splitlines() if GCLOUD_COMMAND.search(line)]
    # Only the plan's mark and the read mark exist; nothing else stands in for an approval.
    assert gcloud_lines and all(line.endswith((WRITE_MARK, READ_MARK)) for line in gcloud_lines)
    plan_body = drill.split("def tier_c_plan", 1)[1].split("\ndef ", 1)[0]
    read_mark_used = any(line.endswith(READ_MARK) for line in gcloud_lines) or "{READ_MARK}" in plan_body
    records = [paragraph for paragraph in runbook.split("\n\n") if paragraph.startswith(MARKS_RECORD)]
    # The record exists exactly when a read mark is used: an unrecorded deviation, or a stale record, fails.
    assert len(records) == (1 if read_mark_used else 0), records
    if read_mark_used:
        record = records[0]
        for needed in ("Build plan C12 marks every `gcloud` line `cloud write, D-05 approval`.", "A `list` or `describe` writes nothing",
                       "a cloud read of the real project", "Every other `gcloud` line keeps the plan's mark.",
                       "no cloud call of either kind (build plan scope fence 3)"):
            assert needed in record, needed
        assert "deviation from build plan C12" in drill.split('"""', 2)[1]


# --- Records (build plan C16): the Phase 11 spec and the slice 11-A changed-file record ---

PHASE11_SPEC = REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md"
CHANGED_FILES = REPO_ROOT / "docs" / "architecture" / "phase11a_changed_files.json"
# The design's slice 11-A file list (p11_design.txt, the 11-A block, as build plan section 1 corrects it). An entry ending
# "/" covers every file under that directory. A changed file outside it must name an SC-11A row of the spec.
DESIGN_LIST = (
    ".github/workflows/ci.yml", ".github/workflows/domain-monitor.yml", ".github/workflows/synthetic-probe.yml",
    "apps/api/Dockerfile", "apps/api/alembic/versions/20261128_phase11_operations.py",
    "apps/api/app/api/routes/analytics.py", "apps/api/app/config_package/v9.json", "apps/api/app/config_package/v9.json.sha256",
    "apps/api/app/core/authorization.py", "apps/api/app/core/config.py", "apps/api/app/core/config_package.py",
    "apps/api/app/core/db.py", "apps/api/app/core/log_events.py", "apps/api/app/core/schema_upgrades.py",
    "apps/api/app/core/structured_logging.py", "apps/api/app/db_models.py", "apps/api/app/gateway/budget.py",
    "apps/api/app/gateway/controls.py", "apps/api/app/gateway/embeddings.py", "apps/api/app/gateway/gateway.py",
    "apps/api/app/main.py", "apps/api/app/schemas.py", "apps/api/app/services/guest_sessions.py",
    "apps/api/app/services/retrieval_engine.py", "apps/api/tests/test_boundary_scan.py", "apps/api/tests/test_cloud_write_gate.py",
    "apps/api/tests/test_phase4_acceptance.py", "apps/api/tests/test_phase8_docs.py", "docs/operations/",
    "infra/cloudrun/deployment.md", "infra/cloudrun/disaster-recovery.md", "infra/cloudrun/observability.md",
    "infra/cloudrun/runbooks/", "infra/monitoring/", "scripts/check_web_vitals_budget.py", "scripts/config_package.py",
    "scripts/deploy_by_digest.py", "scripts/deployment_record.py", "scripts/domain_monitor.py", "scripts/monitoring_config.py",
    "scripts/refresh_test_baseline.py", "scripts/restore_drill.py", "scripts/rollback_by_digest.py", "scripts/slo_report.py",
    "scripts/synthetic_probe.py",
)
SC_ROW = re.compile(r"^\| (SC-11A-(\d+)) \| (.+?) \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)


def _in_design_list(path: str) -> bool:
    return any(path == entry or (entry.endswith("/") and path.startswith(entry)) for entry in DESIGN_LIST)


def _sc_rows(spec: str) -> dict[str, str]:
    return {match.group(1): match.group(3) for match in SC_ROW.finditer(spec)}


def _changed_file_problems(record: dict, spec: str) -> list[str]:
    """Each listed file is in the design list, or names an SC-11A row of the spec whose conflict cell names the file in
    backticks (its path, or a directory that holds it). No git call: the record is the dated list of this slice."""
    rows = _sc_rows(spec)
    problems = []
    paths = [entry["path"] for entry in record["files"]]
    if paths != sorted(set(paths)):
        problems.append("the paths are not sorted and unique")
    if CHANGED_FILES.relative_to(REPO_ROOT).as_posix() not in paths or PHASE11_SPEC.relative_to(REPO_ROOT).as_posix() not in paths:
        problems.append("the record must list itself and the spec")
    for entry in record["files"]:
        path, source = entry["path"], entry["source"]
        if source == "design list":
            if not _in_design_list(path):
                problems.append(f"{path}: not in the design list and names no SC row")
        elif source not in rows:
            problems.append(f"{path}: {source} is not an SC-11A row of the spec")
        else:
            named = re.findall(r"`([^`]+)`", rows[source])
            if not any(path == token or (token.endswith("/") and path.startswith(token)) for token in named):
                problems.append(f"{path}: {source} does not name it")
    return problems


def test_the_phase11_spec_never_says_an_ac_passed():
    spec = _read(PHASE11_SPEC)
    text = spec.replace(PLAN_EXIT, "")
    assert not re.search(r"\bAC-11-\d+[^.\n|]*\b(?:is |are |was |has )?(?:passed|met)\b", text, flags=re.IGNORECASE)
    assert not re.search(r"AC-11-\d[^|\n]*\|\s*(?:Passed|Met|Green)\b", text)
    assert not re.search(r"\bexit (?:gate )?(?:is |was )?passed\b", text, flags=re.IGNORECASE)
    assert "**Exit.** NOT passed (DI-150)." in spec
    # Slice 11-A's acceptance table: each row either says what 11-A proves as a mechanism proven in CI or that 11-A does
    # not serve it, and each AC row names the deferred item that carries the rest.
    acs = spec.split("\n## 2. Acceptance map", 1)[1].split("\n## 3.", 1)[0]
    table = acs.split("**Slice 11-A.**", 1)[1].split("| AC or exit item | 11-A commits | In 11-A | Stays open after 11-A |", 1)[1]
    rows = [line for line in table.strip().splitlines()[1:] if line.startswith("| ")]
    assert [row.split(" | ")[0] for row in rows if row.startswith("| AC-11-")] == [f"| AC-11-{n}" for n in range(1, 9)]
    for row in rows:
        cells = [cell.strip() for cell in row.strip().strip("|").split(" | ")]
        assert len(cells) == 4, row[:60]
        assert cells[2].startswith(("Mechanism proven in CI", "Not served by 11-A")), row[:60]
        if cells[0].startswith("AC-11-"):
            assert re.search(r"\bDI-\d+\b", cells[3]), row[:60]


def test_the_spec_lists_every_sc_row_for_each_file_outside_the_design_list():
    import json

    record = json.loads(CHANGED_FILES.read_text(encoding="utf-8"))
    spec = _read(PHASE11_SPEC)
    assert record["slice"] == "11-A" and re.fullmatch(r"[0-9a-f]{7,40}", record["base"])
    assert _changed_file_problems(record, spec) == []
    rows = _sc_rows(spec)
    numbers = [int(match.group(2)) for match in SC_ROW.finditer(spec)]
    assert numbers == list(range(1, len(numbers) + 1)), numbers
    assert {entry["source"] for entry in record["files"]} - {"design list"} <= set(rows)
    # Control: a file outside the design list with no SC row, a deleted SC row and a row that does not name the file fail.
    planted = {**record, "files": [*record["files"], {"path": "zz/outside.py", "source": "design list"}]}
    planted["files"] = sorted(planted["files"], key=lambda entry: entry["path"])
    assert any("zz/outside.py" in problem for problem in _changed_file_problems(planted, spec))
    cited = next(entry["source"] for entry in record["files"] if entry["source"] != "design list")
    without = "\n".join(line for line in spec.splitlines() if not line.startswith(f"| {cited} |"))
    assert any(cited in problem for problem in _changed_file_problems(record, without))
    renamed = {**record, "files": [entry if entry["source"] != cited else {**entry, "source": "SC-11A-26"} for entry in record["files"]]}
    assert any("does not name it" in problem for problem in _changed_file_problems(renamed, spec))

TEST_STRATEGY = REPO_ROOT / "docs" / "testing" / "test-strategy.md"
VITALS_TESTS = REPO_ROOT / "apps" / "api" / "tests" / "test_phase11_web_vitals.py"


def _strategy_module_entry(strategy: str, module: str) -> str:
    # One entry of the Phase 11 map's "Test modules Phase 11 has added" list: from the module's path to the next entry.
    added = strategy.split("Test modules Phase 11 has added: ", 1)[1].split("\n", 1)[0]
    entry = added.split(f"`{module}` (", 1)[1]
    return entry.split("); `apps/", 1)[0]


def test_the_strategy_vitals_entry_names_the_budget_route_s_address_limit_and_bounded_reads():
    # Build plan C16 carry-forward item 8: the test strategy's entry for test_phase11_web_vitals.py says the anonymous
    # budget route is rate limited per client address, by the setting and default config.py declares, and that its reads
    # are bounded, each with the test that proves it (the verifier's C15-C16 finding).
    from app.core.config import Settings

    entry = _strategy_module_entry(_read(TEST_STRATEGY), "apps/api/tests/test_phase11_web_vitals.py")
    default = Settings.model_fields["public_web_vitals_budget_rate_limit"].default
    assert "the anonymous budget route is rate limited per client address" in entry
    assert f"(`PUBLIC_WEB_VITALS_BUDGET_RATE_LIMIT`, default `{default}`" in entry
    assert "its reads are bounded: one grouped count over every cell and day, then one ranked read per cell and per day" in entry
    tests = _read(VITALS_TESTS)
    for name in ("test_budget_route_is_rate_limited_per_client_address",
                 "test_budget_reads_are_bounded_by_the_cells_and_days_that_hold_samples"):
        assert f"`{name}`" in entry and f"\ndef {name}(" in tests, name


BASELINE = REPO_ROOT / "apps" / "api" / "tests" / "data" / "phase8_shared_baseline_v1.json"
# The API test modules on main when Phase 11 entered that the Phase 8 base (the baseline's test_symbols) did not hold and
# that do not carry Phase 8's test_phase8_ prefix: Phase 9's and Phase 10's additions.
API_MODULES_BEFORE_PHASE11_OUTSIDE_THE_BASELINE = frozenset({"test_phase9_acceptance.py", "test_phase10_acceptance.py",
                                                             "test_ranking_units.py"})
# The evaluation test modules on main when Phase 11 entered (25a8f89; slice 11-0 added none).
EVALUATION_MODULES_BEFORE_PHASE11 = frozenset({
    "test_ablation_arms.py", "test_analysis_plans.py", "test_contamination_scan.py", "test_evaluation_runner.py",
    "test_evaluators.py", "test_governance_records.py", "test_payload_log.py", "test_rater_agreement.py",
    "test_research_statistics.py", "test_seeded_fault_fixtures.py", "test_ulqs_pointers.py", "test_ulqs_schema.py"})


def _phase11_python_test_modules(strategy: str) -> set[str]:
    """Every API or evaluation test module Phase 11 has added, read from the tree with no git call: a module that existed
    on main when Phase 11 entered is in the baseline's Phase 8 base, carries the test_phase8_ prefix or is named above; a
    module in the Test module column of a later phase's "Test module | Coverage" table, under its test-files heading, is
    that phase's. Any other mention in a later map (prose, a prerequisite, a coverage description, the table of inherited
    test changes) claims nothing: a later phase may cite or edit a Phase 11 module, but it did not add it."""
    import json

    at_phase8_base = set(json.loads(BASELINE.read_text(encoding="utf-8"))["test_symbols"])
    later = set()
    for part in re.split(r"(?=^## Phase \d+ acceptance map)", strategy, flags=re.MULTILINE):
        if (match := re.match(r"## Phase (\d+) acceptance map", part)) and int(match.group(1)) > 11:
            table = re.search(rf"^### Phase {match.group(1)} test files\n(?:(?![#|]).*\n)*"
                              r"\| Test module \| Coverage \|\n((?:\|.*\n?)*)", part, flags=re.MULTILINE)
            if table:
                # Each row's first cell, stripped of spaces and backticks as the Phase 12 docs test reads its own table.
                cells = (re.split(r"(?<!\\)\|", line)[1].strip().strip("`") for line in table.group(1).splitlines())
                later |= {cell for cell in cells if not re.fullmatch(r"[-:]+", cell)}
    found = {f"apps/api/tests/{path.name}" for path in (REPO_ROOT / "apps" / "api" / "tests").glob("test_*.py")
             if path.name not in at_phase8_base and not path.name.startswith("test_phase8_")
             and path.name not in API_MODULES_BEFORE_PHASE11_OUTSIDE_THE_BASELINE}
    found |= {f"evaluation/tests/{path.name}" for path in (REPO_ROOT / "evaluation" / "tests").glob("test_*.py")
              if path.name not in EVALUATION_MODULES_BEFORE_PHASE11}
    return found - later


def _phase11_map_problems(strategy: str, modules: set[str]) -> list[str]:
    """The test strategy's Phase 11 map: each module has its own entry in the "Test modules Phase 11 has added" list,
    naming its slice and saying what it proves."""
    section = strategy.split("## Phase 11 acceptance map (plan Phase 11 K)", 1)[1].split("\n## ", 1)[0]
    added = section.split("Test modules Phase 11 has added: ", 1)[1].split("\n", 1)[0]
    problems = []
    for module in sorted(modules):
        if f"`{module}` (" not in added:
            problems.append(f"{module}: no entry in the Phase 11 map")
            continue
        entry = added.split(f"`{module}` (", 1)[1].split("); `apps/", 1)[0].split("); `evaluation/", 1)[0]
        # A module that no slice adds but an owner decision of the Phase 11 window does (the Claude tutor, P2-12-D-18)
        # names that decision instead of a slice.
        if not re.match(r"(?:slice 11-[0A-F]|owner decision P2-12-D-\d+)\b", entry) or len(entry) < 120:
            problems.append(f"{module}: its entry names no slice or does not say what it proves")
    return problems


def _later_slice_additions(strategy: str) -> dict[str, list[str]]:
    """The tests a later slice added to a module slice 11-A added, by module: the rows of each later slice's "Tests slice
    11-x added to slice 11-A modules" table (slice 11-C, plan C5: `test_phase11_web_vitals.py`). Each slice lists its own."""
    added: dict[str, list[str]] = {}
    for block in re.findall(r"(?ms)^\*\*Tests slice 11-[B-F] added to slice 11-A modules\*\*.*?(?=\n\n\*\*|\n#{2,3} |\Z)", strategy):
        for line in block.splitlines():
            cells = [cell.strip() for cell in line.strip().strip("|").split(" | ")]
            if len(cells) == 3 and cells[0].isdigit():
                added.setdefault(cells[1].split("`")[1], []).extend(re.findall(r"`(test_\w+)`", cells[2]))
    return added


def _slice_11a_module_problems(module: str, found: set[str], table: dict[str, tuple[int, list[str]]],
                               later: dict[str, list[str]]) -> list[str]:
    """One 11-A module against the 11-A "New tests" row: the row names, with its count, every test the module declares but
    those a later slice's own table lists, and each of those is a test the module declares."""
    problems = []
    ghosts = sorted(set(later.get(module, [])) - found)
    if ghosts:
        problems.append(f"{module}: a later slice lists {ghosts}, which the module does not declare")
    declared = sorted(found - set(later.get(module, [])))
    count, named = table.get(module, (0, []))
    if sorted(named) != declared or count != len(named):
        problems.append(f"{module}: the 11-A row differs by {sorted(set(declared) ^ set(named))} (count {count})")
    return problems


def _new_tests_table(strategy: str) -> dict[str, tuple[int, list[str]]]:
    body = strategy.split("**New tests** (", 1)[1].split("\n\n", 2)[1]
    rows = {}
    for line in body.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split(" | ")]
        if len(cells) == 3 and cells[0].isdigit():
            rows[cells[1].split("`")[1]] = (int(cells[0]), re.findall(r"`(test_\w+)`", cells[2]))
    return rows


def test_the_strategy_maps_every_test_module_phase11_added_with_every_new_test():
    # The test strategy's Phase 11 map lists every test module Phase 11 has added, each with what it proves, and the
    # slice 11-A "New tests" table names every test function of each module slice 11-A added (all of them are new) with
    # its count; the stated total is the table's sum. Slice 11-A's new modules are the spec's SC-11A-22 row and the
    # design list's test_cloud_write_gate.py. A test a later slice added to one of them is in that slice's own table, not
    # 11-A's (slice 11-C, SC-11C-26), and every name there is a test of the module.
    strategy, spec = _read(TEST_STRATEGY), _read(PHASE11_SPEC)
    modules = _phase11_python_test_modules(strategy)
    slice_11a = set(re.findall(r"`(apps/api/tests/test_\w+\.py)`", _sc_rows(spec)["SC-11A-22"]))
    slice_11a.add("apps/api/tests/test_cloud_write_gate.py")
    assert len(slice_11a) == 17 and slice_11a <= modules, sorted(slice_11a ^ modules)
    assert _phase11_map_problems(strategy, modules) == []
    table, later = _new_tests_table(strategy), _later_slice_additions(strategy)
    assert set(later) <= slice_11a, sorted(set(later) - slice_11a)
    for module in sorted(slice_11a):
        source = (REPO_ROOT / module).read_text(encoding="utf-8")
        found = set(re.findall(r"^(?:async )?def (test_\w+)\(", source, flags=re.MULTILINE))
        assert _slice_11a_module_problems(module, found, table, later) == []
    total = re.search(r"^(\d+) new test functions in all", strategy, flags=re.MULTILINE)
    assert total and int(total.group(1)) == sum(count for count, _ in table.values()), total
    # Control: a later slice's row naming a test its module does not declare is refused.
    vitals = "apps/api/tests/test_phase11_web_vitals.py"
    found = set(re.findall(r"^(?:async )?def (test_\w+)\(", (REPO_ROOT / vitals).read_text(encoding="utf-8"), flags=re.MULTILINE))
    assert _slice_11a_module_problems(vitals, found, table, {vitals: [*later.get(vitals, []), "test_not_declared"]}) == [
        f"{vitals}: a later slice lists ['test_not_declared'], which the module does not declare"]
    # Control: a module's entry removed from the map, and a module the map does not name, both fail.
    module = "apps/api/tests/test_restore_drill.py"
    entry_start = strategy.index(f"`{module}` (slice")
    entry_end = strategy.index("; `apps/", entry_start) + 2
    removed = strategy[:entry_start] + strategy[entry_end:]
    assert _phase11_map_problems(removed, modules) == [f"{module}: no entry in the Phase 11 map"]
    assert _phase11_map_problems(strategy, modules | {"apps/api/tests/test_unmapped.py"}) == [
        "apps/api/tests/test_unmapped.py: no entry in the Phase 11 map"]


# --- The operator runbooks for slice 11-A (review round 1) ---


def test_the_deployment_runbook_s_slice_11a_section_names_the_settings_refusals_dedupe_and_rollback():
    # An operator deploying 11-A reads, in deployment.md: the defaults that ship, the start-up refusals with DI-163's
    # pre-deploy check, the start-up de-duplication with its lock, event and backup, the flags back, and what a digest
    # rollback to a pre-11-A image does over the 11-A schema. Spec 0.1 names the behaviours that have no setting.
    deployment = _read(REPO_ROOT / "infra" / "cloudrun" / "deployment.md")
    heading = "## Phase 11 operations core (slice 11-A): defaults, refusals, start-up and rollback\n"
    assert deployment.count(heading) == 1
    section = deployment.split(heading, 1)[1].split("\n## ", 1)[0]
    for needed in ("`VITALS_LEGACY_INGEST=accept`", "`TRANSCRIPT_POLICY=strict`", "`ASSET_SOURCE=checkout`",
                   "`PUBLIC_WEB_VITALS_BUDGET_RATE_LIMIT=30/minute`", "provider caps to 0 outside development",
                   "**Start-up refusals (DI-163).**", "`RATE_LIMIT_STORAGE=memory` outside development unless `RATE_LIMIT_STORAGE_OVERRIDE=1`",
                   "refuse `ASSET_SOURCE=mount`", "the owner confirms what the deployed configuration sets",
                   "`LOCK TABLE public_web_vitals IN SHARE ROW EXCLUSIVE MODE`", "`db.schema.web_vitals_deduplicated`",
                   "the lowest id is kept", "on-demand backup before the deploy", "`deployment_record.py --backup-id`",
                   "**Flags back.**", "`RATE_LIMIT_STORAGE_OVERRIDE=1`", "DI-158", "`TRANSCRIPT_POLICY=legacy`",
                   "**Digest rollback to a pre-11-A image.** It needs no Alembic downgrade to start",
                   "Every row the 11-A ingest writes, strict and legacy alike, stores its route template in `path` (never NULL, never a raw path)",
                   "the earlier summary keeps working over 11-A rows", "No downgrade is needed for it.",
                   "Do not run the downgrade of `20261128_phase11_operations` with `-x allow_phase11_drop=true` for this",
                   "one of them answers 500 where the earlier schema stored a duplicate",
                   "`GET /analytics/public-web-vitals/budget`", "the `http.request` line", "They are rolled back by digest only."):
        assert needed in section, needed
    # The rollback bullet never sends the operator to the destructive downgrade on the claim that strict rows lack a path:
    # the ingest stores the route template in path for every row (asserted in test_phase11_web_vitals.py).
    assert "path-less" not in section and "answers 500 while" not in section
    analytics = (REPO_ROOT / "apps" / "api" / "app" / "api" / "routes" / "analytics.py").read_text(encoding="utf-8")
    assert analytics.count("PublicWebVital(") == 1 and "        path=route,\n" in analytics.replace("\r\n", "\n")
    # The section names the settings the code refuses and the event start-up logs, as the code names them.
    from app.core import log_events

    config = (REPO_ROOT / "apps" / "api" / "app" / "core" / "config.py").read_text(encoding="utf-8")
    # V-1 (P2-12-D-15) replaced the 11-A refusal of every ASSET_SOURCE=mount with design E14's rule.
    assert "RATE_LIMIT_STORAGE=memory is refused outside development" in config and "ASSET_SOURCE=mount needs SOURCE_MEDIA_ROOT" in config
    assert "db.schema.web_vitals_deduplicated" in log_events.EVENTS
    # The recovery summary pauses the retention job before the restore, as the DR runbook's order does.
    assert "Recovery follows `disaster-recovery.md`: pause the retention job first; restore to a new instance" in deployment
    # Spec 0.1 states exactly which behaviours have no setting and how each rolls back.
    spec = _read(PHASE11_SPEC)
    reversibility = spec.split("- **Reversibility (slice 11-A).**", 1)[1].split("\n", 1)[0]
    assert "Every new behaviour is behind a setting" not in reversibility
    for needed in ("Five behaviours have no setting", "the strict vitals ingest", "`GET /analytics/public-web-vitals/budget`",
                   "the `http.request` line and the `versions` object", "`revision` and `source_assets_approved`",
                   "start-up's one-time de-duplication", "rolled back by digest", "on-demand backup"):
        assert needed in reversibility, needed
    # The runbook names the same five behaviours as spec 0.1, with the same count.
    no_setting = section.split("**What ships outside development.**", 1)[1].split("\n", 1)[0]
    assert "Five behaviours have no setting" in no_setting and "Four behaviours" not in no_setting
    for needed in ("the strict vitals ingest", "`GET /analytics/public-web-vitals/budget`", "the `http.request` line and the `versions` object",
                   "`/ready`'s `revision` and `source_assets_approved`", "de-duplication"):
        assert needed in no_setting and needed.split("`/ready`'s ")[-1] in reversibility, needed
    # A strict row stores no raw path, and both texts say so; neither says it stores no path at all.
    for text in (no_setting, reversibility, spec.split("## 4. Data shapes", 1)[1].split("\n## ", 1)[0]):
        assert "never a raw path" in text and "never a path" not in text


def test_the_observability_runbook_lists_the_phase11_log_line_and_ready_fields():
    # The field contract of spec section 4 is in the runbook operators read, as the code defines it.
    from app.core import log_events
    from app.core.structured_logging import VERSION_KEYS

    runbook = _read(REPO_ROOT / "infra" / "cloudrun" / "observability.md")
    heading = "## Phase 11 log line and /ready fields (slice 11-A)\n"
    assert runbook.count(heading) == 1
    rows = dict((row[0], row[1]) for row in _table(runbook.split(heading, 1)[1], "| Field or event | Meaning |"))
    assert set(rows) == {"`versions`", "`http.request`", "`db.schema.web_vitals_deduplicated`", "`/ready` `revision`",
                         "`/ready` `source_assets_approved`"}, sorted(rows)
    assert re.findall(r"`([a-z0-9_]+)`", rows["`versions`"].split(". Set once", 1)[0]) == list(VERSION_KEYS)
    for field in log_events.EVENTS["http.request"]:
        assert f"`{field}`" in rows["`http.request`"], field
    assert "no raw path, query string, client address or request id" in rows["`http.request`"]
    for field in log_events.EVENTS["db.schema.web_vitals_deduplicated"]:
        assert f"`{field}`" in rows["`db.schema.web_vitals_deduplicated`"], field
    # The event is logged only when a row was deleted (test_phase11_migrations.py proves it), so both runbooks say so
    # and name the unique index as the way to confirm the step when no line appears.
    assert "Logged only when a row was deleted: no line when no metric id repeated" in rows["`db.schema.web_vitals_deduplicated`"]
    deployment = _read(REPO_ROOT / "infra" / "cloudrun" / "deployment.md")
    assert ("logs `db.schema.web_vitals_deduplicated` with the number deleted, only when at least one row was deleted. No line means "
            "either that no `metric_id` repeated or that the step has not run, so confirm the step by the index itself") in deployment
    assert "`CREATE UNIQUE INDEX ...` once it ran" in deployment
    schema_upgrades = (REPO_ROOT / "apps" / "api" / "app" / "core" / "schema_upgrades.py").read_text(encoding="utf-8")
    assert "if deleted and deleted > 0" in schema_upgrades
    assert "`K_REVISION`" in rows["`/ready` `revision`"] and "`source_assets`" in rows["`/ready` `source_assets_approved`"]
    main = (REPO_ROOT / "apps" / "api" / "app" / "main.py").read_text(encoding="utf-8")
    # Since slice 11-D (PD-118) the count reads the one registry readiness_check builds per call, as slis.asset_store does.
    assert '"revision": settings.k_revision' in main and '"source_assets_approved": _approved_source_assets(registry)' in main


def test_the_pd79_and_pd80_rows_state_the_package_s_values_and_the_plan_section_they_quote():
    # PD-79's row states every PD-79 value the package holds that is not a plain availability or latency bound already
    # named (the report-first and report-only rows with their objectives), and PD-80 quotes plan 15.3 at L2721.
    from app.core.config_package import get_config_package

    operations = get_config_package().operations
    spec = _read(PHASE11_SPEC)
    pd79 = next(line for line in spec.splitlines() if line.startswith("| PD-79 |"))
    pd80 = next(line for line in spec.splitlines() if line.startswith("| PD-80 |"))
    entries = [entry for entry in operations.slo if entry.record == "PD-79"]
    assert {entry.id for entry in entries if entry.burn_policy in ("report_first", "report_only")} == {
        "answer-rate", "correct-abstention", "cost-per-verified-answer"}
    for entry in entries:
        name = entry.sli.split(" (")[0]
        if entry.burn_policy == "report_first":
            target = entry.objective["target"]
            assert f"{name} at least {target['numerator']}/{target['denominator']}" in pd79, entry.id
        if entry.burn_policy == "report_only":
            assert f"{name} report only" in pd79, entry.id
    assert f"reported for its first {operations.report_first_days} days, then alerted under the burn policies" in pd79
    # The quote is the plan's 15.3 text at L2721 (BEP check check_p11_a_the_pd80_quote_is_the_plan_s_15_3_line reads
    # the plan itself), never 13.7.
    quote = "F-1, V-1: rolling 7-day window per environment; any miss is an incident"
    assert f'| 15.3 (L2721): "{quote}" |' in pd80 and '13.7: "F-1' not in pd80
