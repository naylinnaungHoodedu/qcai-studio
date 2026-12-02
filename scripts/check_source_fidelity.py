"""The source-fidelity check over the 12 tracked DOCX (plan F-7 "Remedy: source-fidelity CI check"; plan Phase 7 P (R-18);
Phase 11 task 3 and AC-11-3 brought forward; Phase 7 spec 4.12; PD-49).

Run: python scripts/check_source_fidelity.py --write docs/evaluation/phase7/source_fidelity_report_v1.json
     python scripts/check_source_fidelity.py --check docs/evaluation/phase7/source_fidelity_report_v1.json
     python scripts/check_source_fidelity.py --require-zero        (part of AC-11-3; not yet a CI step: 11-B, DI-105)

The register (docs/evaluation/phase7/source_fidelity_register.json) holds only established source facts: the plan's
measured facts (F-7, E-30: the QUEN row's External Sens. and External FP Rate, and the "perfectly aligned" wording where
GEA = 0.40) and the source values of the Content Owner's correction at source of 2026-12-01 (P2-12-D-16: the Quantum
Encoder Only External FP Rate, the QGSHAP BA2-Motif GEA, the corrected QUEN prose and the GEA sentence). Q-11 (other
DOCX-source discrepancies) is unresolved, so nothing else is in it. The checker lists the DOCX with
`git ls-files '*.docx'` (exactly 12, else exit 2) and reads each read-only with python-docx:
- a number entry compares the cell at its table, row and column (after checking the row and column labels, else exit 2
  "register location moved") with the source value as decimals;
- an absent_phrase entry requires its anchor in the paragraph and matches when the phrase is absent, compared without
  case and with every run of whitespace and hyphens read as one space ("perfectly-aligned" is "perfectly aligned");
- a bound_statement entry requires its anchor in the paragraph (else exit 2) and binds each figure of one sentence to
  its metric, comparator and dataset. The statement is the whole sentence: its terms (whole words; a space in a term
  stands for any whitespace) and its figure slots in order, with only punctuation and whitespace between them and after
  the last, so no word ("not", "unlike Lausanne where") and no other figure can enter; each slot equals its value (a
  slot names a number entry, whose source value it takes, or gives a value of its own). The statement's first term must
  occur in the paragraph, and every sentence that starts at an occurrence of it (found without case) must bind, so a
  second, contradictory copy is a mismatch.
It never prints or stores other DOCX text: the report holds the DOCX paths and sha256s, the cell values the register
names, "present"/"absent" and "bound"/"not bound". Engineering edits no DOCX on its own authority (D-16, D-31): the
correction at source is the Content Owner's (applied 2026-12-01, P2-12-D-16, DI-105), and the committed report states
what the check finds (0 mismatches since that correction). "registered_checks" is "match" when every entry matches;
"ac_11_3" stays "pending", and "ac_11_3_open" names what AC-11-3 still needs (Phase 11 spec, AC-11-3 row: register v2,
the inventory gate and the --require-zero CI step, all 11-B; Q-11, DI-105).
Exit codes: 0 ok; 1 the report differs from a fresh run (--check); 2 usage, a DOCX count other than 12, or a moved
location; 7 mismatches under --require-zero.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTER = REPO_ROOT / "docs" / "evaluation" / "phase7" / "source_fidelity_register.json"
DOCX_COUNT = 12
EXIT_OK, EXIT_DIFFERS, EXIT_USAGE, EXIT_MISMATCH = 0, 1, 2, 7
REPORT_FORMAT_VERSION = 2
DECIMAL_FIGURE = re.compile(r"\d+\.\d+")
# Between a statement's items, and after its last: punctuation and whitespace only (no letter, digit or underscore).
STATEMENT_GAP = r"\W*"
# An absent phrase and its paragraph are compared without case, with each run of whitespace and hyphens read as one space.
PHRASE_FOLD = re.compile(r"[\s\-\u00ad\u2010-\u2014]+")
# What AC-11-3 still needs once every registered check matches (Phase 11 spec, AC-11-3 row; DI-105).
AC_11_3_OPEN = (
    "register v2 (11-B)",
    "the inventory gate (11-B)",
    "check_source_fidelity.py --require-zero as a CI step (11-B; DI-105)",
    "Q-11: other DOCX-source discrepancies are unresolved (DI-105)",
)
AC_11_3_MISMATCHES = "zero DOCX mismatches: the correction at source is the Content Owner's (D-16; DI-105)"


class FidelityError(RuntimeError):
    """A usage fault: the DOCX set or a register location is not what the register expects (exit 2)."""


def canonical_sha256(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def tracked_docx(root: Path) -> list[str]:
    listed = subprocess.run(["git", "ls-files", "*.docx"], cwd=root, capture_output=True, text=True, timeout=30)
    if listed.returncode != 0:
        raise FidelityError("git ls-files failed")
    return sorted(line.strip() for line in listed.stdout.splitlines() if line.strip())


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def check_entry(entry: dict, document, register_entries: dict | None = None) -> dict:
    location = entry["location"]
    if entry["kind"] == "number":
        try:
            table = document.tables[location["table"]]
            row = table.rows[location["row"]]
            cell = row.cells[location["column"]].text.strip()
            row_label = row.cells[0].text.strip()
            column_label = table.rows[0].cells[location["column"]].text.strip()
        except IndexError as exc:
            raise FidelityError(f"register location moved: {entry['id']}") from exc
        if row_label != entry["row_label"] or column_label != entry["column_label"]:
            raise FidelityError(f"register location moved: {entry['id']}")
        value = _decimal(cell)
        source = Decimal(entry["source_value"])
        return {"id": entry["id"], "docx_value": cell if value is not None else "non_numeric", "source_value": entry["source_value"],
                "match": value is not None and value == source}
    if entry["kind"] == "absent_phrase":
        try:
            text = document.paragraphs[location["paragraph"]].text
        except IndexError as exc:
            raise FidelityError(f"register location moved: {entry['id']}") from exc
        if location["anchor"] not in text:
            raise FidelityError(f"register location moved: {entry['id']}")
        present = fold_phrase(entry["phrase"]) in fold_phrase(text)
        return {"id": entry["id"], "docx_value": "present" if present else "absent", "source_value": entry["source_value"], "match": not present}
    if entry["kind"] == "bound_statement":
        try:
            text = document.paragraphs[location["paragraph"]].text
        except IndexError as exc:
            raise FidelityError(f"register location moved: {entry['id']}") from exc
        if location["anchor"] not in text:
            raise FidelityError(f"register location moved: {entry['id']}")
        bound = statement_is_bound(text, [resolve_slot(item, entry, register_entries or {}) for item in entry["statement"]])
        return {"id": entry["id"], "docx_value": "bound" if bound else "not bound", "source_value": entry["source_value"], "match": bound}
    raise FidelityError(f"unknown register entry kind {entry['kind']!r}")


def resolve_slot(item, entry: dict, register_entries: dict):
    """A statement term (a string) as it is; a figure slot as its Decimal: the named number entry's source value, or its own."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict) and set(item) == {"entry"}:
        named = register_entries.get(item["entry"])
        if named is None or named["kind"] != "number":
            raise FidelityError(f"{entry['id']}: slot names no number entry {item['entry']!r}")
        return Decimal(named["source_value"])
    if isinstance(item, dict) and set(item) == {"value"} and _decimal(item["value"]) is not None:
        return Decimal(item["value"])
    raise FidelityError(f"{entry['id']}: malformed statement item")


def sentence_from(text: str, start: int) -> str:
    """text from start to the first full stop that is not inside a decimal figure (a footnote mark may follow it)."""
    figures = [match.span() for match in DECIMAL_FIGURE.finditer(text, start)]
    for index in range(start, len(text)):
        if text[index] in ".!?" and not any(low <= index < high for low, high in figures):
            return text[start:index]
    return text[start:]


def fold_phrase(text: str) -> str:
    return PHRASE_FOLD.sub(" ", text).lower()


def _whole_term(term: str) -> str:
    """A term as a pattern: whole words at its ends, any whitespace for each of its spaces."""
    body = r"\s+".join(re.escape(word) for word in term.split())
    return (r"(?<!\w)" if re.match(r"\w", term) else "") + body + (r"(?!\w)" if re.search(r"\w$", term) else "")


def statement_pattern(statement: list) -> re.Pattern:
    """The whole sentence: the terms and figure slots in order, only punctuation and whitespace between and after them."""
    if not statement or not isinstance(statement[0], str):
        raise FidelityError("a statement starts with a term")
    parts = [_whole_term(item) if isinstance(item, str) else r"(?<![\w.])(\d+\.\d+)(?![\w]|\.\d)" for item in statement]
    return re.compile(STATEMENT_GAP.join(parts) + STATEMENT_GAP)


def statement_is_bound(text: str, statement: list) -> bool:
    """Whether the first term occurs and every sentence starting at one of its occurrences is exactly the statement."""
    pattern = statement_pattern(statement)
    slots = [item for item in statement if not isinstance(item, str)]
    starts = [match.start() for match in re.finditer(_whole_term(statement[0]), text, re.IGNORECASE)]
    if not starts:
        return False
    for start in starts:
        matched = pattern.fullmatch(sentence_from(text, start))
        if matched is None or [Decimal(figure) for figure in matched.groups()] != slots:
            return False
    return True


def compute(*, root: Path = REPO_ROOT, register_path: Path = DEFAULT_REGISTER, docx_paths: dict[str, Path] | None = None) -> dict:
    """The report. docx_paths maps a register DOCX name to a file to read instead (a test's corrected copy)."""
    import docx

    register = json.loads(Path(register_path).read_text(encoding="utf-8"))
    listed = tracked_docx(root)
    if len(listed) != DOCX_COUNT:
        raise FidelityError(f"expected {DOCX_COUNT} tracked DOCX, found {len(listed)}")
    overrides = docx_paths or {}
    hashes = []
    for relative in listed:
        path = overrides.get(relative, root / relative)
        hashes.append({"path": relative, "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()})
    documents: dict = {}
    entries = []
    register_entries = {entry["id"]: entry for entry in register["entries"]}
    for entry in register["entries"]:
        name = entry["docx"]
        if name not in listed:
            raise FidelityError(f"register DOCX {name} is not tracked")
        if name not in documents:
            documents[name] = docx.Document(str(overrides.get(name, root / name)))
        entries.append(check_entry(entry, documents[name], register_entries))
    mismatches = sum(1 for entry in entries if not entry["match"])
    return {
        "report": "qcai-source-fidelity-report", "format_version": REPORT_FORMAT_VERSION,
        "register_sha256": canonical_sha256(register), "docx": hashes, "entries": entries, "mismatches": mismatches,
        "result": "mismatches_present" if mismatches else "zero_mismatches",
        "registered_checks": "mismatch" if mismatches else "match",
        "ac_11_3": "pending",
        "ac_11_3_open": ([AC_11_3_MISMATCHES] if mismatches else []) + list(AC_11_3_OPEN),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", type=Path)
    mode.add_argument("--check", type=Path)
    mode.add_argument("--require-zero", action="store_true")
    parser.add_argument("--register", type=Path, default=DEFAULT_REGISTER)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    try:
        fresh = compute(register_path=args.register)
    except FidelityError as exc:
        print(f"source fidelity: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.write:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(json.dumps(fresh, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {args.write}: {fresh['mismatches']} mismatch(es)")
        return EXIT_OK
    if args.check:
        committed = json.loads(args.check.read_text(encoding="utf-8"))
        if committed != fresh:
            print("source fidelity: the committed report differs from a fresh run (rerun --write)", file=sys.stderr)
            return EXIT_DIFFERS
        print(f"source-fidelity report is current: {fresh['mismatches']} mismatch(es); registered checks {fresh['registered_checks']}; "
              f"AC-11-3 {fresh['ac_11_3']} ({len(fresh['ac_11_3_open'])} open)")
        return EXIT_OK
    if fresh["mismatches"]:
        print(f"source fidelity: {fresh['mismatches']} DOCX mismatch(es) against the source (AC-11-3 needs zero)", file=sys.stderr)
        return EXIT_MISMATCH
    print("source fidelity: zero DOCX mismatches")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
