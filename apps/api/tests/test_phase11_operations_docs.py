"""Phase 11 operations documents (design E19; build plan C11; exit P "SLOs, runbooks, RACI filed", provisional until D-06
and D-18).

docs/operations/incident-process.md quotes plan 13.8's severities verbatim (L2412-2413) and the 24-hour SEV-1 record of
infra/cloudrun/FREEZE.md; docs/operations/raci.md is plan 13.8's table with roles only, under the A-9 banner (L2423);
no operations document, monitoring definition or runbook says an acceptance criterion passed (design E1: records say
"mechanism proven in CI" and name the deferred item).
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
