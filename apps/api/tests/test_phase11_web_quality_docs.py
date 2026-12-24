"""Slice 11-C (web quality) record guards (build plan C13): the changed-file record, the AC wording, the placeholders and
the reserved numbers, and the acceptance rows' open items. They read the repository only: no git call, no network."""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
PHASE11_SPEC = REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md"
CHANGED_FILES_11C = REPO_ROOT / "docs" / "architecture" / "phase11c_changed_files.json"
TEST_STRATEGY = REPO_ROOT / "docs" / "testing" / "test-strategy.md"
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"
DEPLOYMENT = REPO_ROOT / "infra" / "cloudrun" / "deployment.md"

# The design's slice 11-C file list as the build plan's section 1.1 states it (paths from the repository root; the two
# prefixes are the plan's `docs/accessibility/**` and "tests under apps/frontend/tests/"). A changed file outside it
# names an SC-11C row of the spec whose conflict cell names it in backticks.
DESIGN_LIST_11C = (
    "apps/frontend/src/components/video-panel.tsx", "apps/frontend/src/components/video-status-slot.tsx",
    "apps/frontend/src/app/globals.css", "apps/frontend/src/app/lessons/[slug]/loading.tsx",
    "apps/frontend/src/app/modules/loading.tsx", "apps/frontend/src/components/page-state.tsx",
    "apps/frontend/src/components/notes-panel.tsx", "apps/frontend/src/components/qa-panel.tsx",
    "apps/frontend/src/components/web-vitals-reporter.tsx", "apps/frontend/src/lib/api.ts",
    "apps/frontend/src/lib/types.ts", "apps/frontend/src/lib/privacy-disclosures.ts",
    "apps/frontend/src/app/status/page.tsx", "apps/frontend/Dockerfile",
    "apps/frontend/scripts/run-lighthouse-audit.mjs", "apps/frontend/scripts/run-lighthouse-flow.mjs",
    "apps/frontend/scripts/run-axe-audit.mjs", "apps/frontend/scripts/a11y-routes.mjs",
    "apps/frontend/src/app/accessibility/page.tsx", "apps/frontend/src/lib/accessibility-audits.ts",
    "apps/frontend/src/lib/operations-governance.ts", "apps/frontend/package.json", "apps/frontend/package-lock.json",
    ".github/workflows/ci.yml", "apps/api/tests/test_frontend_browser_job.py",
)
DESIGN_PREFIXES_11C = ("docs/accessibility/", "apps/frontend/tests/")
# The files of main that 11-C removes, each with the SC row that admits the removal (Codex's D-47 navigation recheck,
# its third check: a deleted entry is scoped to the approved change).
DELETED_11C = {"apps/frontend/src/app/loading.tsx": "SC-11C-33"}
SC_ROW_11C = re.compile(r"^\| (SC-11C-(\d+)) \| (.+?) \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
# The numbers the lead reserved for 11-C (DECISIONS.md, "Slice 11-C lead confirmations"); DI-190 was taken before.
RESERVED_PD_11C = tuple(f"PD-{n}" for n in range(107, 114))
RESERVED_DI_11C = (*(f"DI-{n}" for n in range(181, 190)), "DI-191", "DI-192")
# DI-199 is 11-C's too: the lead closed L81-2 with it on 2026-12-08, the next free number by the register (DI-193..DI-197
# are 11-D's, DI-198 is P2-12-D-44's). Its row follows 11-C's block in section 12.2 and every lower number, after any
# later slice's rows (the writer's pre-push review of PR #81, merge-01).
LATER_DI_11C = ("DI-199",)
MARK_11C = re.compile(r"\b11-C\b|\bSC-11C-\d+|\bPD-(?:10[7-9]|11[0-3])\b|\bDI-(?:18[1-9]|19[129])\b")
CLAUSE_11C = re.compile(r"(?<=[.!?])\s+|;\s*")
# A sentence or cell that says a Phase 11 AC is done (fence 3; 11-B's rule, D6-01 and addendum E5): one of the claim verbs
# after an AC id, before the sentence or cell ends and before the next AC id, unless a negation governs it, it sits in
# an infinitive, after a modal or in an until-clause, or the AC id follows "neither" or "nor".
AC_ID = re.compile(r"\bAC-11-[1-8]\b")
CLAIM_VERB = re.compile(r"\b(?:passed|met|satisfied|achieved|fulfilled|done|complete|completed|closed|holds|passes)\b",
                        re.IGNORECASE)
SPAN_END = re.compile(r"[.\n|]")
_VERB_GROUP = r"(?:\s+(?:yet|been|be|fully|ever|always))*\s*$"
NOT_A_CLAIM = {
    "negation": re.compile(r"(?:\b(?:not|never|no longer)\b|n't)" + _VERB_GROUP, re.IGNORECASE),
    "cannot": re.compile(r"\bcannot" + _VERB_GROUP, re.IGNORECASE),
    "to be": re.compile(r"\bto\s+be\s*$", re.IGNORECASE),
    "modal": re.compile(r"\b(?:will|must|shall|would|should|could|may|might|can)\s+(?:not\s+)?(?:yet\s+)?(?:be|have\s+been)\s*$",
                        re.IGNORECASE),
    "until": re.compile(r"\buntil\b[^,;:]*$", re.IGNORECASE),
}
NEITHER_NOR = re.compile(r"\b(?:neither|nor)\s+$", re.IGNORECASE)
# Fence 3 also forbids reading a clean axe run as the AC: the record's words for it. They are read in what 11-C wrote in
# Markdown and in its new files under these prefixes; its tests and audit scripts hold the words as what they refuse.
CONFORMANCE_WORDS = re.compile(r"\b(?:conformant|compliant|WCAG[- ]conformance)\b", re.IGNORECASE)
CONFORMANCE_SCOPE = ("apps/frontend/src/", "docs/accessibility/")
# The spec sections that hold a part headed "**Slice 11-C" (the spec's status line; section 11 names the numbers instead).
SECTIONS_WITH_11C_PART = ("### 0.3 ", "## 1. ", "## 2. ", "## 3. ", "## 4. ", "## 5. ", "## 6. ", "## 7. ", "## 8. ",
                          "## 9. ", "## 10. ", "## 13. ")
NUMBERS_11C = "Slice 11-C adds PD-107..PD-113, DI-181..DI-189, DI-191, DI-192 and DI-199"
# The unnumbered forms are joined at import, so this module never holds one itself (a shipped Python source must cite a
# real row or none, test_phase11_web_vitals.py).
UNNUMBERED_11C = tuple(prefix + "n" for prefix in ("SC-11C-", "PD-11-", "DI-11-"))
PLACEHOLDER_11C = re.compile(r"\b(?:" + "|".join(UNNUMBERED_11C) + r"|PD-1nn|DI-1nn|TBD)\b")
OWN_PLACEHOLDER_11C = re.compile(r"\b" + UNNUMBERED_11C[0] + r"\b")
# What the acceptance rows must name as open (build plan section 6; spec section 12.2).
OPEN_ITEMS = {
    "AC-11-1": ("DI-157", "DI-158", "DI-181", "DI-182", "DI-183"),
    "AC-11-2": ("DI-184", "DI-185", "DI-186", "DI-187"),
}
OTHER_OPEN_11C = ("DI-188", "DI-191", "DI-192")
# R81-03 closed DI-199 (the lesson renders in one go; the owner's P2-12-D-47): section 2's table still names it, its
# section 12.2 row says Closed, and section 11 says 11-C closes it.
CLOSED_11C = ("DI-199",)
# The main track closed DI-189 after the slice, with the audit record of the released repair.
CLOSED_AFTER_11C = ("DI-189",)
DI_158_STATE = "payload built; needs the build serving"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _record() -> dict:
    return json.loads(_text(CHANGED_FILES_11C))


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _section(spec: str, start: str, end: str) -> str:
    return spec.split(start, 1)[1].split(end, 1)[0]


def _slice_11c_parts(spec: str) -> list[str]:
    """Every block of the spec that starts with "**Slice 11-C" at the start of a line, up to the next slice's block or the
    next heading."""
    return re.findall(r"(?ms)^\*\*Slice 11-C\b.*?(?=^\*\*Slice 11-|^#{2,3} |\Z)", spec)


def _spec_section(spec: str, heading: str) -> str:
    """A spec section from its heading line to the next heading of its level or above."""
    level = heading.split(" ", 1)[0]
    found = re.search(r"(?m)^" + re.escape(heading), spec)
    if not found:
        return ""
    rest = spec[found.end():]
    following = re.search(r"(?m)^#{2," + str(len(level)) + r"} ", rest)
    return rest[:following.start()] if following else rest


def _sections_without_11c_part(spec: str) -> list[str]:
    missing = [heading.strip() for heading in SECTIONS_WITH_11C_PART
               if not re.search(r"(?m)^\*\*Slice 11-C\b", _spec_section(spec, heading))]
    if NUMBERS_11C not in _spec_section(spec, "## 11. "):
        missing.append("## 11. (the numbers)")
    return missing


def _slice_11c_text(spec: str) -> str:
    """Slice 11-C's parts of the spec and its rows of sections 1, 7, 12 and 14."""
    rows = [line for line in spec.splitlines()
            if re.match(r"\| (?:11-C\b|SC-11C-\d+ |PD-(?:10[7-9]|11[0-3]) |DI-(?:18[1-9]|19[129]) )", line)]
    return "\n".join(_slice_11c_parts(spec) + rows)


def _strategy_11c(strategy: str) -> str:
    """The test strategy's 11-C subsection, up to the next heading or the exit gate, and the AC-11-1 and AC-11-2 rows."""
    section = strategy.split("### Slice 11-C: new tests, changed existing tests and mutation checks", 1)[1]
    rows = [line for line in strategy.splitlines() if line.startswith(("| AC-11-1 |", "| AC-11-2 |"))]
    return re.split(r"\n#{2,3} |\*\*Exit gate\.\*\*", section, maxsplit=1)[0] + "\n".join(rows)


def _blocks(text: str) -> list[str]:
    """A Markdown text's blocks: each table row alone, else each run of non-blank lines."""
    blocks, run = [], []
    for line in [*text.splitlines(), ""]:
        if line.startswith("|") or not line.strip():
            if run:
                blocks.append("\n".join(run))
                run = []
            if line.startswith("|"):
                blocks.append(line)
        else:
            run.append(line)
    return blocks


def _ci_comments_11c(text: str) -> str:
    """ci.yml's comment lines that belong to 11-C: each run of comments that begins "# Phase 11 (web quality):"."""
    lines, inside = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# Phase 11 (web quality):"):
            inside = True
        elif not stripped.startswith("#"):
            inside = False
        if inside:
            lines.append(line)
    return "\n".join(lines)


def _new_files(record: dict) -> set[str]:
    return {entry["path"] for entry in record["files"] if entry.get("new")}


def _present(record: dict) -> list[dict]:
    """The record's entries for files of this tree: a file the slice removed from main is listed with "deleted"."""
    return [entry for entry in record["files"] if not entry.get("deleted")]


def _written_11c(path: str, text: str, new: set[str]) -> str:
    """What slice 11-C wrote in a changed file, so a later slice's own edit to a shared file never fails an 11-C guard: a
    new file whole; in shared Markdown the sentences and ;-separated clauses of its blocks that name 11-C or one of its
    numbers, with the spec's 11-C parts and rows and the strategy's 11-C subsection whole; in ci.yml its
    "# Phase 11 (web quality):" comments; nothing of any other shared file (OWN_PLACEHOLDER_11C reads those whole)."""
    if path in new:
        return text
    if path.endswith(".md"):
        own = [clause for block in _blocks(text) for clause in CLAUSE_11C.split(block) if MARK_11C.search(clause)]
        if path == _rel(PHASE11_SPEC):
            own.insert(0, _slice_11c_text(text))
        if path == _rel(TEST_STRATEGY):
            own.insert(0, _strategy_11c(text))
        return "\n\n".join(own)
    if path == _rel(CI):
        return _ci_comments_11c(text)
    return ""


def _unquoted(text: str) -> str:
    """The text without its double-quoted strings and code spans: a quoted test name or a code literal names the words a
    test refuses, and is no claim of the record."""
    return re.sub(r'"[^"\n]*"|`[^`\n]*`', "", text)


def _ac_claim(text: str) -> str | None:
    """The first claim that a Phase 11 AC is done, read over whitespace-folded text."""
    folded = " ".join(text.split())
    ids = list(AC_ID.finditer(folded))
    for index, found in enumerate(ids):
        if NEITHER_NOR.search(folded[:found.start()]):
            continue
        end = SPAN_END.search(folded, found.end())
        stop = min(end.start() if end else len(folded), ids[index + 1].start() if index + 1 < len(ids) else len(folded))
        span = folded[found.end():stop]
        for verb in CLAIM_VERB.finditer(span):
            if not any(rule.search(span[:verb.start()]) for rule in NOT_A_CLAIM.values()):
                return folded[found.start():found.end() + verb.end()]
    return None


def _changed_file_problems(record: dict, spec: str) -> list[str]:
    rows = {match.group(1): match.group(3) for match in SC_ROW_11C.finditer(spec)}
    problems = []
    paths = [entry["path"] for entry in record["files"]]
    if paths != sorted(set(paths)):
        problems.append("the paths are not sorted and unique")
    for own in (CHANGED_FILES_11C, PHASE11_SPEC, Path(__file__).resolve()):
        if _rel(own) not in paths:
            problems.append(f"the record does not list {_rel(own)}")
    for entry in record["files"]:
        path, source = entry["path"], entry["source"]
        if source == "design list":
            if path not in DESIGN_LIST_11C and not path.startswith(DESIGN_PREFIXES_11C):
                problems.append(f"{path}: not in the design list and names no SC row")
        elif source not in rows:
            problems.append(f"{path}: {source} is not an SC-11C row of the spec")
        elif path not in re.findall(r"`([^`]+)`", rows[source]):
            problems.append(f"{path}: {source} does not name it")
        if entry.get("deleted"):
            if entry["new"] or (REPO_ROOT / path).exists():
                problems.append(f"{path}: listed as deleted but new or still in this tree")
            if DELETED_11C.get(path) != source:
                problems.append(f"{path}: not a removal 11-C was approved to make under {source}")
        elif not (REPO_ROOT / path).is_file():
            problems.append(f"{path}: not a file of this tree")
    listed = {entry["path"] for entry in record["files"] if entry.get("deleted")}
    problems.extend(f"{path}: an approved removal the record does not list as deleted"
                    for path in DELETED_11C if path not in listed)
    return problems


def test_every_11c_changed_file_is_in_the_design_list_or_has_an_sc_row():
    # Build plan C13: the dated record names every changed file with the design list or the SC-11C row that admits it,
    # and the branch point and the merge comparison base separately. No git call: the record is the dated list.
    record, spec = _record(), _text(PHASE11_SPEC)
    assert record["slice"] == "11-C" and record["base"] == "739bf96" and record["branch"] == "phase11/11-C-web-quality"
    assert re.fullmatch(r"[0-9a-f]{7,40}", record["merge_comparison_base"]) and record["merge_comparison_base"] != record["base"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", record["recorded"])
    assert _changed_file_problems(record, spec) == []
    numbers = [int(match.group(2)) for match in SC_ROW_11C.finditer(spec)]
    assert numbers == list(range(1, len(numbers) + 1)) and len(numbers) >= 31, numbers
    assert all(set(entry) - {"deleted"} == {"path", "source", "new"} and isinstance(entry["new"], bool)
               and entry.get("deleted", True) is True for entry in record["files"])
    assert f"`docs/architecture/phase11c_changed_files.json` ({len(record['files'])} paths)" in spec
    # The file list states the record's counts as git gave them when it was written (Codex's D-47 recheck round: a
    # shared file marked new, which no other check here sees, changes the count).
    design = sum(entry["source"] == "design list" for entry in record["files"])
    assert (f"the diff lists {len(record['files'])} paths ({len(_new_files(record))} new; {design} in the design list, "
            f"{len(record['files']) - design} under SC-11C rows;") in spec
    # Control: a file outside the design list with no SC row, a deleted SC row and a row that does not name the file fail.
    planted = {**record, "files": sorted([*record["files"], {"path": "apps/frontend/next.config.ts", "source": "design list"}],
                                         key=lambda entry: entry["path"])}
    assert any("apps/frontend/next.config.ts: not in the design list" in problem
               for problem in _changed_file_problems(planted, spec))
    without = "\n".join(line for line in spec.splitlines() if not line.startswith("| SC-11C-24 |"))
    assert any("SC-11C-24 is not an SC-11C row" in problem for problem in _changed_file_problems(record, without))
    renamed = {**record, "files": [entry if entry["source"] != "SC-11C-24" else {**entry, "source": "SC-11C-23"}
                                   for entry in record["files"]]}
    assert any("does not name it" in problem for problem in _changed_file_problems(renamed, spec))
    # Control (R81-03): a file listed as deleted that is still in the tree, and a listed file that is gone, fail.
    kept = {**record, "files": [{**entry, "deleted": True} if entry["path"] == _rel(PHASE11_SPEC) else entry
                                for entry in record["files"]]}
    assert any("listed as deleted but new or still in this tree" in problem for problem in _changed_file_problems(kept, spec))
    gone = {**record, "files": [{key: value for key, value in entry.items() if key != "deleted"} for entry in record["files"]]}
    assert any("apps/frontend/src/app/loading.tsx: not a file of this tree" in problem
               for problem in _changed_file_problems(gone, spec))
    # Control (R81-03 review): a file listed as deleted and new at once fails, though it is gone from the tree.
    both = {**record, "files": [{**entry, "new": True} if entry["path"] == "apps/frontend/src/app/loading.tsx" else entry
                                for entry in record["files"]]}
    assert "apps/frontend/src/app/loading.tsx: listed as deleted but new or still in this tree" in _changed_file_problems(both, spec)
    # Control (Codex's D-47 recheck, check 3): a removal of a file of main under the design list, the approved removal
    # under another row and the approved removal left out of the deleted entries fail.
    gone_test = {"path": "apps/frontend/tests/zz-gone.integration.test.ts", "source": "design list", "new": False,
                 "deleted": True}
    unapproved = {**record, "files": sorted([*record["files"], gone_test], key=lambda entry: entry["path"])}
    assert ("apps/frontend/tests/zz-gone.integration.test.ts: not a removal 11-C was approved to make under design list"
            in _changed_file_problems(unapproved, spec))
    removed = "apps/frontend/src/app/loading.tsx"
    elsewhere = {**record, "files": [{**entry, "source": "SC-11C-32"} if entry["path"] == removed else entry
                                     for entry in record["files"]]}
    assert ("apps/frontend/src/app/loading.tsx: not a removal 11-C was approved to make under SC-11C-32"
            in _changed_file_problems(elsewhere, spec))
    unlisted = {**record, "files": [entry for entry in record["files"] if entry["path"] != removed]}
    assert ("apps/frontend/src/app/loading.tsx: an approved removal the record does not list as deleted"
            in _changed_file_problems(unlisted, spec))


def _texts_11c() -> dict[str, str]:
    """What 11-C wrote in each changed file, by path (this module apart: it holds the forms as data)."""
    record, own = _record(), _rel(Path(__file__).resolve())
    new = _new_files(record)
    return {entry["path"]: _written_11c(entry["path"], _text(REPO_ROOT / entry["path"]), new)
            for entry in _present(record) if entry["path"] != own}


def test_the_11c_section_never_says_an_ac_passed():
    # Fence 3: no record says an AC passed; "mechanism proven in CI" plus the DI is the allowed form, and no 11-C text
    # calls a page conformant or compliant. Read: the spec's 11-C parts and rows, the strategy's 11-C subsection and
    # AC rows, and what 11-C wrote in every other changed file.
    texts, spec = _texts_11c(), _text(PHASE11_SPEC)
    assert _sections_without_11c_part(spec) == []
    claims = {path: _ac_claim(text) for path, text in texts.items()}
    assert {path: claim for path, claim in claims.items() if claim} == {}
    new = _new_files(_record())
    scoped = {path: text for path, text in texts.items()
              if path.endswith(".md") or (path in new and path.startswith(CONFORMANCE_SCOPE))}
    assert any(path.startswith("apps/frontend/src/") for path in scoped) and any(path.endswith(".md") for path in scoped)
    words = {path: found.group(0) for path, text in scoped.items() if (found := CONFORMANCE_WORDS.search(_unquoted(text)))}
    assert words == {}
    assert CONFORMANCE_WORDS.search(_unquoted('the page is conformant, and "never says conformant" is a test'))
    assert not CONFORMANCE_WORDS.search(_unquoted('the test "never says conformant" and `conformant` in code'))
    # Controls: a section whose 11-C part is gone, and section 11 without the numbers, are each found.
    part_5 = re.search(r"(?ms)^\*\*Slice 11-C\.\*\* The audit scripts.*?$", spec).group(0)
    assert _sections_without_11c_part(spec.replace(part_5, "")) == ["## 5."]
    assert _sections_without_11c_part(spec.replace(NUMBERS_11C, "Slice 11-C adds rows")) == ["## 11. (the numbers)"]
    # Controls: a claim is found, in a table cell and after a negated AC; a negation, a modal, an until-clause and
    # "neither" are not claims.
    for claim in ("AC-11-2 is met.", "| AC-11-1 passed |", "AC-11-1 is not met, and AC-11-2 holds."):
        assert _ac_claim(claim), claim
    for no_claim in ("AC-11-1 is not met.", "AC-11-2 cannot be met by code.", "AC-11-1 must be met in production.",
                     "AC-11-2 stays pending until it is met.", "neither AC-11-1 passed nor AC-11-2"):
        assert _ac_claim(no_claim) is None, no_claim
    assert CONFORMANCE_WORDS.search("the page is WCAG-conformance tested")


def test_no_11c_file_keeps_a_placeholder():
    # Numbers are taken from the lead's reservation and written with the register rows; no changed file keeps a planning
    # placeholder. What 11-C wrote is read for every form; every other changed file whole for the SC-11C form only.
    record, own = _record(), _rel(Path(__file__).resolve())
    problems = []
    for path, written in _texts_11c().items():
        found = PLACEHOLDER_11C.search(written) or OWN_PLACEHOLDER_11C.search(_text(REPO_ROOT / path))
        if found:
            problems.append(f"{path}: {found.group(0)}")
    assert problems == []
    spec = _text(PHASE11_SPEC)
    pd_rows = re.findall(r"^\| (PD-\d+) \|", _section(spec, "### 12.1 Provisional defaults", "### 12.2"), re.MULTILINE)
    di_rows = re.findall(r"^\| (DI-\d+) \|", _section(spec, "### 12.2 Deferred items", "\n## 13."), re.MULTILINE)
    start = pd_rows.index("PD-106") + 1
    assert tuple(pd_rows[start:start + len(RESERVED_PD_11C)]) == RESERVED_PD_11C, pd_rows[start - 1:]
    start = di_rows.index("DI-180") + 1
    assert tuple(di_rows[start:start + len(RESERVED_DI_11C)]) == RESERVED_DI_11C, di_rows[start - 1:]
    # 11-C's later number follows its block and every lower number (a later slice's rows may come between).
    number = lambda row: int(row.split("-")[1])  # noqa: E731
    for item in LATER_DI_11C:
        assert item in di_rows, di_rows[start - 1:]
        lower = [position for position, row in enumerate(di_rows) if number(row) < number(item)]
        assert di_rows.index(item) > max(lower), di_rows[start - 1:]
    # Every PD or DI number 11-C's text cites from its block onward is one of its own.
    cited = set(re.findall(r"\b(PD-1(?:0[7-9]|[1-9]\d)|DI-1(?:8[1-9]|9\d))\b", _slice_11c_text(spec)))
    assert cited - set(RESERVED_PD_11C) - set(RESERVED_DI_11C) - set(LATER_DI_11C) - {"DI-190"} == set(), sorted(cited)
    assert set(RESERVED_PD_11C) | set(RESERVED_DI_11C) | set(LATER_DI_11C) <= cited
    # Controls: the joined forms are each prefix's unnumbered form, and each placeholder form is found.
    assert [re.fullmatch(r"(SC-11C|PD-11|DI-11)-(\w+)", form).groups() for form in UNNUMBERED_11C] == [
        ("SC-11C", "n"), ("PD-11", "n"), ("DI-11", "n")]
    for form in (*UNNUMBERED_11C, "PD-1nn", "DI-1nn", "TBD"):
        assert PLACEHOLDER_11C.search(f"a row numbered {form} later"), form
    assert not PLACEHOLDER_11C.search("PD-113 and DI-192 are numbered")


def _acceptance_rows_11c(spec: str) -> dict[str, str]:
    """The body rows of section 2's slice 11-C table, by their whole first cell (the header and rule rows left out)."""
    parts = _slice_11c_parts(_spec_section(spec, "## 2. "))
    rows = [line for part in parts for line in part.splitlines()
            if line.startswith("| ") and not line.startswith(("| AC or item |", "|---"))]
    return {line[2:].split(" | ", 1)[0]: line for line in rows}


def _acceptance_row(rows: dict[str, str], ac: str) -> str:
    """The row whose first cell starts with the AC id and a space (so AC-11-1 never reads an AC-11-1x row)."""
    found = [line for cell, line in rows.items() if cell.startswith(f"{ac} ")]
    return found[0] if len(found) == 1 else ""


def _open_item_problems(spec: str, strategy: str) -> list[str]:
    problems = []
    rows = _acceptance_rows_11c(spec)
    strategy_rows = {ac: next((line for line in strategy.splitlines() if line.startswith(f"| {ac} |")), "")
                     for ac in OPEN_ITEMS}
    deferred = {match.group(1): match.group(0)
                for match in re.finditer(r"^\| (DI-\d+) \|.*$", _section(spec, "### 12.2 Deferred items", "\n## 13."),
                                         re.MULTILINE)}
    for ac, items in OPEN_ITEMS.items():
        row = _acceptance_row(rows, ac)
        if "A mechanism proven in CI:" not in row:
            problems.append(f"spec section 2, the 11-C {ac} row: no mechanism proven in CI")
        for item in items:
            if item not in re.findall(r"\bDI-\d+\b", row):
                problems.append(f"spec section 2, the 11-C {ac} row: {item} missing")
            if item not in re.findall(r"\bDI-\d+\b", strategy_rows[ac]):
                problems.append(f"test strategy, the {ac} row: {item} missing")
        if "None yet" in strategy_rows[ac]:
            problems.append(f"test strategy, the {ac} row: still says None yet")
    table = "\n".join(rows.values())
    for item in (*OPEN_ITEMS["AC-11-1"], *OPEN_ITEMS["AC-11-2"], *OTHER_OPEN_11C):
        if item not in re.findall(r"\bDI-\d+\b", table):
            problems.append(f"spec section 2, the 11-C table: {item} missing")
        if not deferred.get(item, "").rstrip().endswith("| Open |"):
            problems.append(f"spec section 12.2: {item} is not an open row")
    for item in (*CLOSED_11C, *CLOSED_AFTER_11C):
        if item not in re.findall(r"\bDI-\d+\b", table):
            problems.append(f"spec section 2, the 11-C table: {item} missing")
        if not re.search(r"\| Closed \([^|]*\) \|$", deferred.get(item, "").rstrip()):
            problems.append(f"spec section 12.2: {item} is not a closed row")
        if item in CLOSED_11C and f"R81-03 closes {item}" not in _spec_section(spec, "## 11. "):
            problems.append(f"spec section 11: 11-C does not say it closes {item}")
    if DI_158_STATE not in deferred.get("DI-158", ""):
        problems.append("spec section 12.2: DI-158 does not say the payload is built and needs the build serving")
    return problems


def test_the_acceptance_rows_name_the_open_items():
    # Build plan section 6: the code half is a mechanism proven in CI, and each acceptance row names the deferred items
    # that carry the rest; each of them is an open row of section 12.2, and DI-158 says what 11-C built for it.
    spec, strategy = _text(PHASE11_SPEC), _text(TEST_STRATEGY)
    assert _open_item_problems(spec, strategy) == []
    rows = _acceptance_rows_11c(spec)
    assert len(rows) >= 7 and all(_acceptance_row(rows, ac) for ac in OPEN_ITEMS)
    # Controls: an item dropped from a row, a row without its mechanism, a row of the strategy back to "None yet", an
    # item closed and DI-158's state dropped are each found.
    ac1 = _acceptance_row(rows, "AC-11-1")
    dropped = spec.replace(ac1, ac1.replace("DI-183", "DI-1"))
    assert "spec section 2, the 11-C AC-11-1 row: DI-183 missing" in _open_item_problems(dropped, strategy)
    bare = spec.replace(ac1, ac1.replace("A mechanism proven in CI:", "In CI:"))
    assert "spec section 2, the 11-C AC-11-1 row: no mechanism proven in CI" in _open_item_problems(bare, strategy)
    ac2 = next(line for line in strategy.splitlines() if line.startswith("| AC-11-2 |"))
    reverted = strategy.replace(ac2, "| AC-11-2 | Zero critical accessibility issues. | (11-C) | None yet |")
    assert "test strategy, the AC-11-2 row: still says None yet" in _open_item_problems(spec, reverted)
    di_185 = next(line for line in spec.splitlines() if line.startswith("| DI-185 |"))
    closed = spec.replace(di_185, di_185.rsplit("| Open |", 1)[0] + "| Closed |")
    assert "spec section 12.2: DI-185 is not an open row" in _open_item_problems(closed, strategy)
    di_199 = next(line for line in spec.splitlines() if line.startswith("| DI-199 |"))
    reopened = spec.replace(di_199, di_199.rsplit("| Closed (", 1)[0] + "| Open |")
    assert "spec section 12.2: DI-199 is not a closed row" in _open_item_problems(reopened, strategy)
    di_189 = next(line for line in spec.splitlines() if line.startswith("| DI-189 |"))
    assert "docs/accessibility/audits/2026-12-23_a7905e2_ci.json" in di_189
    reopened = spec.replace(di_189, di_189.rsplit("| Closed (", 1)[0] + "| Open |")
    assert "spec section 12.2: DI-189 is not a closed row" in _open_item_problems(reopened, strategy)
    # Control (the writer's sixth round, TS-5): DI-199 dropped from section 2's 11-C table is found.
    unnamed = spec
    for row in rows.values():
        unnamed = unnamed.replace(row, row.replace("DI-199", "DI-1"))
    assert "spec section 2, the 11-C table: DI-199 missing" in _open_item_problems(unnamed, strategy)
    records = _spec_section(spec, "## 11. ")
    silent = spec.replace(records, records.replace("R81-03 closes DI-199", "R81-03 touches DI-199"))
    assert "spec section 11: 11-C does not say it closes DI-199" in _open_item_problems(silent, strategy)
    stale = spec.replace(DI_158_STATE, "built")
    assert any("DI-158 does not say" in problem for problem in _open_item_problems(stale, strategy))
