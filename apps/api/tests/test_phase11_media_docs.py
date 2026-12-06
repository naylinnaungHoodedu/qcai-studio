"""Phase 11 slice 11-D: the slice's records (ADR-013, the runbook, the observability section, the Phase 11 spec and the
test strategy; SC-11D-3, SC-11D-17, SC-11D-23). Mechanism only: no test here is evidence for AC-11-5 or plan H.

C10: ADR-013 has its sections and records the D-10 reading as awaiting ratification (DI-149); the runbook in
infra/cloudrun/deployment.md names MEDIA_VERIFY (PD-114), the withdrawal order (the list, the manifest and the licence
register in one pull request, then the deploy, then the printed removal; PD-116, PD-117, SC-11D-20) and the cloud-write
mark on every command it says is printed; docs/operations/video-serving.md states what 11-D built; the 11-D section of
infra/cloudrun/observability.md names each 11-D event, its fields and the /ready block (PD-118); no 11-D text claims
a pass for AC-11-5, and a check over zero items says it is vacuous; every PD-114..PD-123, DI-193..DI-198 and
SC-11D number that 11-D's text cites has its row in the Phase 11 spec, and no unnumbered row or placeholder stays.

The slice's text is read as 11-D wrote it: its new files whole; in shared Markdown the sentences and ;-separated clauses
of each block that name 11-D or one of its ids, with the spec's 11-D blocks and rows and the test strategy's 11-D
subsection and AC-11-5 row; in a shared Python source the lines that name 11-D, one of its ids or AC-11-5.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
ADR = REPO_ROOT / "docs" / "adr" / "ADR-013-media-delivery.md"
DEPLOYMENT = REPO_ROOT / "infra" / "cloudrun" / "deployment.md"
VIDEO_SERVING = REPO_ROOT / "docs" / "operations" / "video-serving.md"
OBSERVABILITY = REPO_ROOT / "infra" / "cloudrun" / "observability.md"
SPEC = REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md"
STRATEGY = REPO_ROOT / "docs" / "testing" / "test-strategy.md"
WITHDRAWALS = REPO_ROOT / "corpus" / "public" / "withdrawals.json"
V1_HEADING = "## Video serving (V-1): the media mount\n"
OBSERVABILITY_HEADING = "## Phase 11 media (slice 11-D)\n"
STRATEGY_HEADING = "### Slice 11-D: new tests, changed existing tests and mutation checks"

# The files slice 11-D added, read whole.
NEW_FILES_11D = (
    "apps/api/app/core/withdrawals.py", "apps/api/tests/data/scan_boundary_corpus_v1.tsv",
    "apps/api/tests/test_phase11_media_delivery.py", "apps/api/tests/test_phase11_media_docs.py",
    "apps/api/tests/test_phase11_releases.py", "corpus/public/withdrawals.json", "docs/adr/ADR-013-media-delivery.md",
    "infra/cloudrun/runbooks/asset-store-hash-mismatch.md", "infra/cloudrun/runbooks/asset-store-withdrawn-approved.md",
    "scripts/check_asset_store.py", "scripts/stage_assets.py",
)
# Shared files 11-D edited: Markdown is read by blocks and clauses, Python by lines.
SHARED_FILES_11D = (
    "README.md", "apps/api/app/api/routes/assets.py", "apps/api/app/core/config.py",
    "apps/api/app/core/corpus_governance.py", "apps/api/app/core/log_events.py", "apps/api/app/core/media_store.py",
    "apps/api/app/main.py", "docs/architecture/phase11-implementation-spec.md", "docs/operations/video-serving.md",
    "docs/testing/test-strategy.md", "infra/cloudrun/deployment.md", "infra/cloudrun/observability.md",
    "scripts/rollback_by_digest.py", "scripts/scan_boundary.py", "scripts/synthetic_probe.py",
    "scripts/validate_corpus.py", "tools/package_release.py",
)
MARK_11D = re.compile(r"\b11-D\b|\bSC-11D-\d+|\bPD-(?:11[4-9]|12[0-3])\b|\bDI-19[3-8]\b|\bAC-11-5\b")
CLAUSE_11D = re.compile(r"(?<=[.!?])\s+|;\s*")
# The numbers 11-D owns or carries (the lead's DECISIONS line; P2-12-D-44 for DI-198).
NUMBER_11D = re.compile(r"\b(SC-11D-\d+|PD-(?:11[4-9]|12[0-3])|DI-19[3-8])\b")
SPEC_ROW = re.compile(r"^\| (SC-11D-\d+|PD-\d+|DI-\d+) \|", re.MULTILINE)
# The unnumbered row forms and the planning placeholders are joined at import, so this module holds none of them.
UNNUMBERED_11D = tuple(prefix + suffix for prefix in ("SC-11D-", "PD-1", "DI-1") for suffix in ("n", "nn", "xx"))
PLACEHOLDER_11D = re.compile(r"\b(?:" + "|".join(re.escape(form) for form in UNNUMBERED_11D) + r"|T" + r"BD)\b")

# A completion claim for the slice's AC: a claim verb after the AC id, before the sentence, line or table cell ends and
# before the next AC id. A verb a negation governs, one after cannot, "to be" or a modal, one in an until-clause, and an
# AC id after neither or nor are no claim. The plan's own wording of the AC's first clause (L1785) has a claim verb in
# it: quoting it is no claim, so the scan replaces it with one word. The AC id is joined at import, so this module's own
# sentences are never read as claims.
AC_ID = re.compile(r"\bAC-11-\d\b")
AC_11D = "-".join(("AC", "11", "5"))
AC_IMAGE_STATEMENT = "Image holds no MP4 or DOCX"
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


def _script(name: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    assert text.count(heading) == 1, heading
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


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


def _spec_11d(spec: str) -> str:
    """The spec's 11-D parts: each block starting "**Slice 11-D" at a line start, up to the next slice's block or heading,
    and its 11-D rows (the slice row, the SC-11D, PD and DI rows, the AC-11-5 row and the review rows)."""
    parts = re.findall(r"(?ms)^\*\*Slice 11-D\b.*?(?=^\*\*Slice 11-|^#{2,3} |\Z)", spec)
    rows = [line for line in spec.splitlines()
            if re.match(r"\| (?:11-D\b|SC-11D-\d+ |PD-(?:11[4-9]|12[0-3]) |DI-19[3-8] |AC-11-5 )", line)]
    return "\n".join(parts + rows)


def _strategy_11d(strategy: str) -> str:
    """The test strategy's 11-D subsection, up to the next heading or the exit gate, and its AC-11-5 row."""
    section = strategy.split(STRATEGY_HEADING, 1)[1]
    rows = [line for line in strategy.splitlines() if line.startswith("| AC-11-5 |")]
    return re.split(r"\n#{2,3} |\*\*Exit gate\.\*\*", section, maxsplit=1)[0] + "\n" + "\n".join(rows)


def _written_11d(path: str, text: str) -> str:
    """What slice 11-D wrote in a file: a new file whole; in shared Markdown the clauses of its blocks that name 11-D or
    one of its ids, with the spec's 11-D parts and the strategy's 11-D subsection whole; in a shared Python source the
    lines that name 11-D, one of its ids or AC-11-5."""
    if path in NEW_FILES_11D:
        return text
    if path.endswith(".md"):
        own = [clause for block in _blocks(text) for clause in CLAUSE_11D.split(block) if MARK_11D.search(clause)]
        if path == "docs/architecture/phase11-implementation-spec.md":
            own.insert(0, _spec_11d(text))
        if path == "docs/testing/test-strategy.md":
            own.insert(0, _strategy_11d(text))
        if path == "infra/cloudrun/observability.md":
            own.insert(0, _section(text, OBSERVABILITY_HEADING))
        return "\n\n".join(own)
    return "\n".join(line for line in text.splitlines() if MARK_11D.search(line))


def _texts_11d() -> dict[str, str]:
    return {path: _written_11d(path, _text(REPO_ROOT / path)) for path in (*NEW_FILES_11D, *SHARED_FILES_11D)}


def _ac_claim(text: str) -> str | None:
    """The first completion claim for the slice's AC, over whitespace-folded text."""
    folded = " ".join(text.split()).replace(AC_IMAGE_STATEMENT, "STATEMENT")
    ids = list(AC_ID.finditer(folded))
    for index, found in enumerate(ids):
        if found.group(0) != AC_11D or NEITHER_NOR.search(folded[:found.start()]):
            continue
        end = SPAN_END.search(folded, found.end())
        stop = min(end.start() if end else len(folded), ids[index + 1].start() if index + 1 < len(ids) else len(folded))
        span = folded[found.end():stop]
        for verb in CLAIM_VERB.finditer(span):
            if not any(rule.search(span[:verb.start()]) for rule in NOT_A_CLAIM.values()):
                return folded[found.start():found.end() + verb.end()]
    return None


# --- C10: ADR-013, the runbook and video-serving.md ---


def test_adr_013_has_its_sections_and_records_the_pending_d10_reading():
    # ADR-013 states the decision in the house sections and records the D-10 "existing route" reading as provisional,
    # awaiting the PfO's ratification (DI-149), with the one third-party media file the API image may hold (SC-11D-21).
    adr = _text(ADR)
    headings = re.findall(r"^## (.+)$", adr, re.MULTILINE)
    assert headings == ["Status", "Context", "Decision", "Consequences", "Alternatives", "Residuals"], headings
    status = adr.split("## Status\n", 1)[1].split("\n## ", 1)[0]
    assert "Accepted for engineering" in status and "D-10" in status and "awaits the PfO's" in status
    assert "DI-149" in " ".join(status.split())
    decision = " ".join(adr.split("## Decision\n", 1)[1].split("\n## ", 1)[0].split())
    for needed in ("**The route stays the only path.**", "**Read-only mount, content-addressed keys.**", "**`MEDIA_VERIFY`**",
                   "**Withdrawals and retention.**", "**Code-only releases**", "**No media in images or releases**",
                   "`usr/local/lib/python3.13/site-packages/docx/templates/default.docx`"):
        assert needed in decision, needed
    residuals = " ".join(adr.split("## Residuals\n", 1)[1].split())
    assert "AC-11-5 is not claimed" in residuals and "a recorded deviation from the QC-01 order" in residuals


def test_the_runbook_names_media_verify_the_withdrawal_order_and_marks_each_printed_command():
    # deployment.md's V-1 section (SC-11D-3): MEDIA_VERIFY with its cost (PD-114, DI-194); the withdrawal in its order,
    # the list, the manifest and the licence register in one pull request, then the deploy, then the printed removal
    # (PD-116, PD-117, SC-11D-20); retention and the bucket check (PD-123, DI-165); the new start-up refusal; the
    # slis.asset_store probe. Every paragraph that says a command is printed also says it is a cloud write under D-05,
    # with the mark the plan-only script prints.
    section = _section(_text(DEPLOYMENT), V1_HEADING)
    folded = " ".join(section.split())
    for needed in ("`MEDIA_VERIFY=size`", "`MEDIA_VERIFY=sha256`", "`Retry-After: 30`",
                   "**Cost:** every instance start reads every object in full, about 3.9 GB over the mount",
                   "`MANIFEST_DRIFT_CHECK=full` start-up hashes every object as well, so each is read twice",
                   "(DI-193, DI-194)", "the withdrawals list `corpus/public/withdrawals.json` is missing or is not the PD-116 shape",
                   "`slis.asset_store` shows `mode` `mount`", "`check_asset_store.py`", "(DI-165)", "(SC-11D-29)", "DI-198"):
        assert needed in folded, needed
    withdrawal = folded.split("**Withdrawal (PD-116, PD-117; SC-11D-20).**", 1)[1].split("**Retention", 1)[0]
    pull_request = withdrawal.index("1. One pull request appends the item's entry to `corpus/public/withdrawals.json` "
                                    "**and** withdraws the item's approval in `corpus/public/manifest.json` and in its "
                                    "`corpus/license-register.csv` row")
    deploy = withdrawal.index("2. Merge, then deploy the build that carries the change (D-05 approval)")
    removal = withdrawal.index("3. Only then run the printed `gcloud storage rm` (cloud write, D-05 approval)")
    assert pull_request < deploy < removal
    for name in ("`item_id`", "`sha256`", "`basis`", "`withdrawn_on`"):
        assert name in withdrawal, name
    assert "never a name" in withdrawal
    stage_assets = _script("stage_assets")  # the plan-only stager
    assert stage_assets.WRITE_MARK == "# cloud write, D-05 approval"
    printed = [paragraph for paragraph in section.split("\n\n") if re.search(r"\bprint(?:s|ed)\b", paragraph)
               and "`gcloud storage" in paragraph]
    assert len(printed) >= 2
    for paragraph in printed:
        assert f"`{stage_assets.WRITE_MARK}`" in paragraph or "(cloud write, D-05 approval)" in paragraph, paragraph[:120]
    integrity = folded.split("**Integrity (E14b-e; DI-194).**", 1)[1]
    assert "Hashing before serving is available as `MEDIA_VERIFY=sha256`, off by default" in integrity
    assert "No object is hashed at start-up or when it is served" not in folded


def test_video_serving_states_what_11d_built_and_its_limits():
    # docs/operations/video-serving.md says what 11-D did where V-1 said it would come later: the sixth start-up refusal,
    # withdrawn items, MEDIA_VERIFY with SC-11D-11's limit, and documents under mount (SC-11D-19).
    text = " ".join(_text(VIDEO_SERVING).split())
    for absent in ("later absorbs or supersedes", "the slice 11-D generalisation", "Start-up refuses in five cases",
                   "No object is hashed at start-up or when it is served"):
        assert absent not in text, absent
    for needed in ("Slice 11-D (ADR-013) builds on it", "Start-up refuses in six cases",
                   "the withdrawals list is missing or is not the PD-116 shape", "`slis.asset_store.withdrawn` counts it",
                   "the object leaves service, not the catalogue built at start-up", "(SC-11D-11)", "(SC-11D-19)",
                   "`sha256` stays off in production until its cost is measured and approved (DI-194)"):
        assert needed in text, needed


def test_the_withdrawals_file_and_its_runbook_name_only_the_pd116_fields():
    # The committed list is empty and carries only its two keys; the runbook's entry names exactly the four PD-116 fields
    # and never a person (PD-116: no name in an entry).
    document = json.loads(_text(WITHDRAWALS))
    assert document == {"schema_version": "1.0", "withdrawals": []}
    section = " ".join(_section(_text(DEPLOYMENT), V1_HEADING).split())
    assert "An entry holds exactly `item_id`, `sha256`, `basis` and `withdrawn_on`, never a name." in section


def test_the_11d_observability_section_names_each_event_its_fields_and_the_ready_block():
    # SC-11D-23: the 11-D section names each asset_store event by the filter its metric uses, each field the event
    # registers, and the /ready slis.asset_store block with its nine keys; its banner says nothing is created (DI-160).
    from app.core.log_events import EVENTS

    section = _section(_text(OBSERVABILITY), OBSERVABILITY_HEADING)
    events = {name: fields for name, fields in EVENTS.items() if name.startswith("asset_store.")}
    assert sorted(events) == ["asset_store.hash_mismatch", "asset_store.verification_done", "asset_store.withdrawn_approved"]
    for name, fields in events.items():
        assert f'`jsonPayload.event="{name}"`' in section, name
        row = next(line for line in section.splitlines() if f'"{name}"' in line)
        for field in fields:
            assert f"`{field}`" in row, (name, field)
    block = next(line for line in section.splitlines() if line.startswith("| `/ready` `slis.asset_store` |"))
    for key in ("mode", "verify", "approved", "present", "missing", "verified", "unverified", "mismatched", "withdrawn"):
        assert f"`{key}`" in block, key
    assert "nothing there has been created" in section and "(DI-160)" in section


# --- C10: the AC claim, the numbers and the placeholders over 11-D's text ---


CLAIMS = tuple((sentence.replace("{ac}", AC_11D), claim and claim.replace("{ac}", AC_11D)) for sentence, claim in (
    ("{ac} is met.", "{ac} is met"),
    ("The image scan shows {ac} passed in CI.", "{ac} passed"),
    ("{ac} holds for every image", "{ac} holds"),
    ("{ac} is not met.", None),
    ("{ac} has never passed", None),
    ("{ac} cannot be met before 11-F", None),
    ("{ac} is yet to be met.", None),
    ("{ac} will be met at 11-F.", None),
    ("{ac} remains pending until it is met.", None),
    ("Neither {ac} nor AC-11-7 is met.", None),
    ("{ac} is not claimed; {ac} is met", "{ac} is met"),
    ("{ac} pending | done", None),
    ("AC-11-3 is met.", None),
    ("{ac} \"Image holds no MP4 or DOCX\" (L1785)", None),
    ("{ac} \"Image holds no MP4 or DOCX\" is met.", "{ac} \"STATEMENT\" is met"),
))


@pytest.mark.parametrize("sentence, claim", CLAIMS)
def test_the_ac_claim_scan_reads_each_sentence(sentence, claim):
    # The scan's sentences and verdicts, each rule both ways: a claim verb after the AC id is a claim unless a negation,
    # cannot, "to be", a modal or until governs it, or neither or nor introduces the id; a cell or sentence end stops
    # it; another AC's claim is not 11-D's; the plan's wording of the AC, quoted, is no claim.
    assert _ac_claim(sentence) == claim


def test_no_11d_text_says_ac_11_5_passed_and_a_zero_item_check_says_it_is_vacuous():
    # Fence 3: no 11-D file claims a pass for an AC; a check over zero items says it is vacuous.
    texts = _texts_11d()
    claims = {path: claim for path, text in texts.items() if (claim := _ac_claim(text))}
    assert claims == {}
    assert all(texts[path] for path in NEW_FILES_11D)
    assert "0 == 0" in texts["apps/api/tests/test_phase11_media_delivery.py"]
    assert "vacuous" in texts["apps/api/tests/test_phase11_media_delivery.py"]
    assert "(0 == 0, vacuous)" in texts["docs/architecture/phase11-implementation-spec.md"]
    # Control: a claim planted in a new file or in a shared clause is found.
    planted = _written_11d("docs/adr/ADR-013-media-delivery.md", _text(ADR) + f"\n{AC_11D} is met.\n")
    assert _ac_claim(planted) == f"{AC_11D} is met"
    shared = _written_11d("infra/cloudrun/deployment.md", _text(DEPLOYMENT) + f"\nSlice 11-D: {AC_11D} passed.\n")
    assert _ac_claim(shared) == f"{AC_11D} passed"


def _number_problems(texts: dict[str, str], spec: str) -> list[str]:
    rows = set(SPEC_ROW.findall(spec))
    problems = [f"{path}: {number} has no row in the Phase 11 spec"
                for path, text in sorted(texts.items()) for number in sorted(set(NUMBER_11D.findall(text)))
                if number not in rows]
    problems += [f"{path}: placeholder {found}" for path, text in sorted(texts.items())
                 for found in sorted(set(PLACEHOLDER_11D.findall(text)))]
    return problems


def test_every_11d_number_cited_has_its_spec_row_and_no_placeholder_stays():
    # Every PD-114..PD-123, DI-193..DI-198 and SC-11D number 11-D's text cites has its row in the Phase 11 spec's
    # register tables (sections 7, 12.1, 12.2), and no unnumbered row form or planning placeholder stays.
    spec = _text(SPEC)
    texts = {path: _text(REPO_ROOT / path) if path.endswith(".py") else text for path, text in _texts_11d().items()}
    assert _number_problems(texts, spec) == []
    rows = SPEC_ROW.findall(spec)
    assert [row for row in rows if row.startswith("SC-11D-")] == [f"SC-11D-{number}" for number in range(1, 32)]
    assert [row for row in rows if re.fullmatch(r"PD-(?:11[4-9]|12[0-3])", row)] == [f"PD-{n}" for n in range(114, 124)]
    assert [row for row in rows if re.fullmatch(r"DI-19[3-8]", row)] == [f"DI-{n}" for n in range(193, 199)]
    # Control: a deleted row and a planted placeholder are each found.
    without = "\n".join(line for line in spec.splitlines() if not line.startswith("| PD-118 |"))
    assert any("PD-118 has no row" in problem for problem in _number_problems(texts, without))
    planted = {**texts, "infra/cloudrun/deployment.md": texts["infra/cloudrun/deployment.md"] + " " + UNNUMBERED_11D[0]}
    assert any("placeholder" in problem for problem in _number_problems(planted, spec))
    tbd = {**texts, "scripts/stage_assets.py": texts["scripts/stage_assets.py"] + " T" + "BD"}
    assert any("placeholder" in problem for problem in _number_problems(tbd, spec))
