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
- a number entry compares the cell at its table, row and column with the source value as decimals; the cell holds a
  plain decimal. Its table is one of the register's "tables": the whole header row and, per row, the cells of the key
  columns (the explainer and the dataset, or the model variant) equal the registered ones, so a moved, renamed, added,
  hidden or deleted row or column, or another dataset in either GEA row, is exit 2 "register location moved";
- an absent_phrase entry requires its anchor in the paragraph and matches when the phrase is absent from the whole
  document, compared without case, whitespace, hyphens and characters that show nothing (visible_letters:
  "perfectly-aligned" is "perfectly aligned"), in each paragraph with its hidden runs and in each without them;
- a bound_statement entry requires its anchor in the paragraph (else exit 2) and binds each figure of one sentence to
  its metric, comparator and dataset. The statement is the whole sentence: its terms (whole words; a space in a term
  stands for any whitespace) and its figure slots in order, with only whitespace, commas, semicolons and parentheses
  between terms, and beside a figure only whitespace (after it also a comma or semicolon, and "(" before the next term),
  up to its full stop. So no word ("not", "unlike Lausanne where"), other figure, sign, comparison, approximation or
  percent mark can enter, and "?" does not end it; each slot equals its value (a slot names a number entry, whose source
  value it takes, or gives a value of its own). An equality term ("equal to SubgraphX") names two number entries of one
  dataset, the figure's and the comparator's, and holds only while both DOCX cells hold their equal source values.
  "follows" names how the paragraph's first sentence starts, the statement being the second (the subject of "Its GEA").
  "mentions" close the document to a second statement of the same metric, dataset or comparator: a term occurs only in
  the registered contexts, each as often as registered (a cell context is a whole table cell paragraph,
  and "{figure}" in a context is any one plain decimal, so the words around an unregistered figure are pinned without it).
  The statement's first term must occur in the paragraph, and every occurrence of it (found without case) must start a sentence that binds, so a second, contradictory copy is a mismatch.
Paragraph and cell text is read with tracked changes accepted (visible_text): every run, also inside
tracked insertions, content controls, smart tags, hyperlinks and fields, without tracked deletions. Content that is not
plain text (a symbol, drawing, equation, struck or hidden run) inside a bound sentence or registered cell never matches.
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
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTER = REPO_ROOT / "docs" / "evaluation" / "phase7" / "source_fidelity_register.json"
DOCX_COUNT = 12
EXIT_OK, EXIT_DIFFERS, EXIT_USAGE, EXIT_MISMATCH = 0, 1, 2, 7
REPORT_FORMAT_VERSION = 2
# The separators of a statement's sentence. Beside a figure nothing else may stand (no sign, comparison, approximation,
# percent or other mark): whitespace before it; whitespace after it, with a comma or semicolon before and "(" after that.
TERM_GAP = r"[\s,;()]+"
AFTER_FIGURE = r"[,;]?\s+\(?"
# A sentence ends with a full stop, then at most a footnote number, then whitespace or the paragraph's end; the next one
# starts after that or where the paragraph does.
# A full stop after a digit ends a sentence only when whitespace follows it ("in 2026. On"): with digits after it the stop
# may be a decimal point ("0.905 On"), so "2026.1 On" does not end one. No sentence starts with a lower-case letter.
SENTENCE_END = r"\.(?=[0-9]*(?:\s*\Z|\s+[^\sa-z]))"
SENTENCE_START = re.compile(r"(?:\A|(?<![0-9])\.[0-9]*\s+|(?<=[0-9])\.\s+)\Z")
SENTENCE_BOUNDARY = re.compile(r"(?:(?<![0-9])[.?!][0-9]*|[.?!])\s")
PLAIN_DECIMAL = r"(?:0|[1-9][0-9]*)\.[0-9]+"
# In a mention's context: any one plain decimal (a figure the register holds no source value for).
FIGURE = "{figure}"
# An absent phrase and its paragraph are compared without case and without what shows no glyph of its own: every separator
# (Z), control, format or unassigned character (C; Cf holds the zero-width and bidirectional ones), mark (M; U+034F and
# the variation selectors) and hyphen or dash (Pd), the blank letters and symbols named here, and OPAQUE.
UNSEEN_CATEGORIES = ("Z", "C", "M", "Pd")
BLANK_GLYPHS = frozenset("\u115f\u1160\u2800\u3164\uffa0")
# Reading a paragraph's or cell's XML (visible_text).
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MATH_TEXT = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
OPAQUE = "￼"
RUN_CHARACTERS = {"tab": "\t", "ptab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-", "softHyphen": "­"}
TRANSPARENT = frozenset({"ins", "moveTo", "sdt", "sdtContent", "smartTag", "customXml", "hyperlink", "fldSimple", "tbl", "tr", "tc"})
SILENT = frozenset({"pPr", "rPr", "del", "moveFrom", "delText", "instrText", "delInstrText", "fldChar", "sdtPr", "sdtEndPr", "smartTagPr",
                    "customXmlPr", "tblPr", "tblGrid", "tblPrEx", "trPr", "tcPr", "bookmarkStart", "bookmarkEnd", "proofErr", "permStart",
                    "permEnd", "commentReference", "annotationRef", "lastRenderedPageBreak"})
SECOND_PARTS = ("/header", "/footer", "/footnotes", "/endnotes")
REMOVED_ROW = frozenset({"del", "hidden"})
REMOVED_CELL = frozenset({"cellDel", "cellMerge"})
HIDDEN_RUN = frozenset({"vanish", "specVanish", "webHidden"})
UNSEEN_RUN = HIDDEN_RUN | {"strike", "dstrike"}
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


class Source:
    """One opened DOCX with what its entries are checked against: the register's entries and tables, the marks its styles
    set, and the text of every paragraph of the body, headers, footers and notes."""

    def __init__(self, document, register: dict, name: str):
        self.document = document
        self.entries = {entry["id"]: entry for entry in register["entries"] if entry["docx"] == name}
        self.tables = {table["table"]: table for table in register["tables"] if table["docx"] == name}
        self.styles = style_marks(document)
        paragraphs = [paragraph for root in (document.element.body, *_second_parts(document)) for paragraph in root.iter(_W + "p")
                      if not _inside(paragraph, "p")]
        # per reading (with and without hidden runs): (paragraph text, its plain_text, whether the paragraph is in a table cell)
        texts = [[visible_text(paragraph, hidden=hidden, styles=self.styles) for paragraph in paragraphs] for hidden in (True, False)]
        self.readings = [[(text, plain_text(text), _inside(paragraph, "tc")) for text, paragraph in zip(reading, paragraphs, strict=True)]
                         for reading in texts]

    def cell(self, element) -> str:
        return visible_text(element, styles=self.styles).strip()


def _inside(element, name: str) -> bool:
    return any(_name(above) == name for above in element.iterancestors())


def _second_parts(document) -> list:
    from docx.oxml import parse_xml

    return [parse_xml(relation.target_part.blob) for relation in document.part.rels.values()
            if not relation.is_external and relation.reltype.endswith(SECOND_PARTS)]


def style_marks(document) -> dict[str, frozenset]:
    """Per style id the run marks (UNSEEN_RUN) that it or a style it is based on sets; "" is the default paragraph style."""
    styles = {style.get(_W + "styleId"): style for style in document.styles.element.iterchildren(_W + "style")}

    def marks(style_id, seen=()) -> frozenset:
        style = styles.get(style_id)
        if style is None or style_id in seen:
            return frozenset()
        based = style.find(_W + "basedOn")
        own = frozenset(name for name in UNSEEN_RUN if _marked(style, frozenset({name})))
        return own if based is None else own | marks(based.get(_W + "val"), (*seen, style_id))

    found = {style_id: marks(style_id) for style_id in styles}
    found[""] = frozenset().union(*(found[style_id] for style_id, style in styles.items()
                                    if style.get(_W + "type") == "paragraph" and style.get(_W + "default") in ("1", "true", "on")))
    return found


def row_key(entry: dict, source: Source) -> dict[str, str]:
    """The entry's key cells, by column label, as the register's table holds them."""
    spec = source.tables.get(entry["location"]["table"])
    row = entry["location"]["row"]
    if spec is None or not 1 <= row <= len(spec["keys"]):
        raise FidelityError(f"{entry['id']}: the register holds no such table row")
    return dict(zip(spec["key_columns"], spec["keys"][row - 1], strict=True))


def number_cell(entry: dict, source: Source) -> str:
    """The text of a number entry's cell, once its whole table is the registered one (header row, key cells, row count)."""
    key = row_key(entry, source)
    spec = source.tables[entry["location"]["table"]]
    column = entry["location"]["column"]
    moved = FidelityError(f"register location moved: {entry['id']}")
    try:
        rows = list(source.document.tables[spec["table"]].rows)
        header = [source.cell(cell._tc) for cell in rows[0].cells]
        key_columns = [header.index(label) for label in spec["key_columns"]]
        keys = [[source.cell(row.cells[index]._tc) for index in key_columns] for row in rows[1:]]
        cell = rows[entry["location"]["row"]].cells[column]._tc
    except (IndexError, ValueError) as exc:
        raise moved from exc
    removed = any(_holds(row._tr.find(_W + "trPr"), REMOVED_ROW)
                  or any(_holds(tc.find(_W + "tcPr"), REMOVED_CELL) for tc in row._tr.iterchildren(_W + "tc")) for row in rows)
    if (header != spec["header"] or keys != spec["keys"] or removed or header[column] != entry["column_label"]
            or next(iter(key.values())) != entry["row_label"]):
        raise moved
    return source.cell(cell)


def check_entry(entry: dict, source: Source) -> dict:
    location = entry["location"]
    if entry["kind"] == "number":
        cell = number_cell(entry, source)
        value = Decimal(cell) if re.fullmatch(PLAIN_DECIMAL, cell) else None
        return {"id": entry["id"], "docx_value": cell if value is not None else "non_numeric", "source_value": entry["source_value"],
                "match": value is not None and value == Decimal(entry["source_value"])}
    if entry["kind"] not in ("absent_phrase", "bound_statement"):
        raise FidelityError(f"unknown register entry kind {entry['kind']!r}")
    try:
        text = visible_text(source.document.paragraphs[location["paragraph"]]._p, styles=source.styles)
    except IndexError as exc:
        raise FidelityError(f"register location moved: {entry['id']}") from exc
    if location["anchor"] not in text:
        raise FidelityError(f"register location moved: {entry['id']}")
    if entry["kind"] == "absent_phrase":
        present = any(phrase_in(entry["phrase"], other) for reading in source.readings for other, _, _ in reading)
        return {"id": entry["id"], "docx_value": "present" if present else "absent", "source_value": entry["source_value"], "match": not present}
    equalities = [equality_holds(item, entry, source) for item in entry["statement"] if isinstance(item, dict) and "equal" in item]
    statement = [resolve_slot(item, entry, source.entries) for item in entry["statement"]]
    bound = (all(equalities) and statement_is_bound(text, statement, entry.get("follows"))
             and all(mentions_hold(mention, reading) for mention in entry["mentions"] for reading in source.readings))
    return {"id": entry["id"], "docx_value": "bound" if bound else "not bound", "source_value": entry["source_value"], "match": bound}


def equality_holds(item: dict, entry: dict, source: Source) -> bool:
    """Whether both number entries of an equality hold their source values in the DOCX. The register's own side is a usage
    fault otherwise: two entries of one column whose keys differ only in the row label, of equal source values; the term
    names the second's row label; the first is a figure slot of the statement; and the statement names the key they share
    (the dataset)."""
    if set(item) != {"term", "equal"} or len(item["equal"]) != 2:
        raise FidelityError(f"{entry['id']}: malformed statement item")
    named = [source.entries.get(name) for name in item["equal"]]
    if any(other is None or other["kind"] != "number" for other in named):
        raise FidelityError(f"{entry['id']}: the equality names no number entry")
    keys = [list(row_key(other, source).values()) for other in named]
    terms = [part for part in entry["statement"] if isinstance(part, str)]
    if (keys[0][0] == keys[1][0] or keys[0][1:] != keys[1][1:] or named[0]["location"]["table"] != named[1]["location"]["table"]
            or named[0]["column_label"] != named[1]["column_label"] or Decimal(named[0]["source_value"]) != Decimal(named[1]["source_value"])
            or not re.search(_whole_term(keys[1][0]), item["term"]) or {"entry": item["equal"][0]} not in entry["statement"]
            or not all(any(re.search(_whole_term(value), term) for term in terms) for value in keys[0][1:])):
        raise FidelityError(f"{entry['id']}: the equality does not compare its two entries")
    return all(check_entry(other, source)["match"] for other in named)


def resolve_slot(item, entry: dict, register_entries: dict):
    """A statement term (a string, or an equality's) as it is; a figure slot as its Decimal: the named number entry's source
    value, or its own."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict) and "equal" in item:
        return item["term"]
    if isinstance(item, dict) and set(item) == {"entry"}:
        named = register_entries.get(item["entry"])
        if named is None or named["kind"] != "number":
            raise FidelityError(f"{entry['id']}: slot names no number entry {item['entry']!r}")
        return Decimal(named["source_value"])
    if isinstance(item, dict) and set(item) == {"value"} and re.fullmatch(PLAIN_DECIMAL, item["value"]):
        return Decimal(item["value"])
    raise FidelityError(f"{entry['id']}: malformed statement item")


def plain_text(text: str) -> str:
    """The text as a mention is searched: any space or dash as a space, without OPAQUE and what shows no glyph."""
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if char.isspace() or category in ("Zs", "Zl", "Zp", "Pd"):
            kept.append(" ")
        elif not category.startswith(UNSEEN_CATEGORIES) and char not in BLANK_GLYPHS and char != OPAQUE:
            kept.append(char)
    return " ".join("".join(kept).split())


def mentions_hold(mention: dict, reading: list) -> bool:
    """Whether the term occurs only inside the registered contexts and each context as often as registered. The term is
    found at a word's start, also as part of a longer word ("sensitivities"), without case unless "case" is set; FIGURE in a
    context is one plain decimal."""
    term = plain_text(mention["term"])
    pattern = re.compile((r"(?<!\w)" if re.match(r"\w", term) else "") + re.escape(term), 0 if mention.get("case") else re.IGNORECASE)
    contexts = [(plain_text(context["text"]), context.get("cell", False), context["count"]) for context in mention["contexts"]]
    counts = [0] * len(contexts)
    for _, text, in_cell in reading:
        spans = []
        for index, (context, cell, _) in enumerate(contexts):
            if cell:
                found = [(0, len(text))] if in_cell and text == context else []
            else:
                found = [match.span() for match in re.finditer(_whole_term(context).replace(re.escape(FIGURE), PLAIN_DECIMAL), text)]
            counts[index] += len(found)
            spans += found
        if not all(any(start <= match.start() and match.end() <= end for start, end in spans) for match in pattern.finditer(text)):
            return False
    return all(count == expected for count, (_, _, expected) in zip(counts, contexts))


def visible_letters(text: str) -> str:
    """The text in lower case without whitespace, hyphens, invisible characters, marks and OPAQUE."""
    return "".join(char for char in text if not unicodedata.category(char).startswith(UNSEEN_CATEGORIES)
                   and char not in BLANK_GLYPHS and char != OPAQUE).lower()


def phrase_in(phrase: str, text: str) -> bool:
    """Whether the phrase occurs, however its letters are spaced, hyphenated or split by invisible characters."""
    return visible_letters(phrase) in visible_letters(text)


def _name(element) -> str:
    """The element's WordprocessingML name; "" for another namespace's element, a comment or an instruction."""
    return element.tag[len(_W):] if isinstance(element.tag, str) and element.tag.startswith(_W) else ""


def _marked(run, names: frozenset) -> bool:
    """Whether one of the named run properties is set on the run."""
    return _holds(run.find(_W + "rPr"), names)


def _holds(properties, names: frozenset) -> bool:
    """Whether the properties element holds one of the named elements, not switched off."""
    return properties is not None and any(_name(child) in names and child.get(_W + "val") not in ("0", "false", "off")
                                          for child in properties)


def _opaque(text: str) -> str:
    """Text that no binding accepts, also in part: OPAQUE before it and at each whitespace."""
    return OPAQUE + re.sub(r"\s", lambda match: match.group() + OPAQUE, text)


def visible_text(element, *, hidden: bool = True, styles: dict | None = None) -> str:
    """The text of a paragraph or table cell with tracked changes accepted: every descendant run's,
    in tracked insertions, content controls, smart tags, hyperlinks and fields too, without tracked deletions. Where the
    content is not plain text (a symbol, drawing, equation, note reference, struck or hidden run, also by its character or
    paragraph style (styles, from style_marks), or an element not named here) it holds OPAQUE, which no binding accepts, and
    the text inside. With hidden=False the hidden runs are left out (what a reader sees; a struck run is seen)."""
    styles = styles or {}
    marks = styles.get(_style(element, "pPr", "pStyle"), frozenset()) if _name(element) == "p" else frozenset()
    if marks & HIDDEN_RUN and not hidden:
        return ""
    parts: list[str] = []
    for child in element.iterchildren():
        name = _name(child)
        if name == "t":
            parts.append(child.text or "")
        elif name in RUN_CHARACTERS:
            parts.append(RUN_CHARACTERS[name])
        elif name == "r":
            run_style = _style(child, "rPr", "rStyle")
            run_marks = styles.get(run_style, frozenset()) if run_style else frozenset()
            if hidden or not (_marked(child, HIDDEN_RUN) or run_marks & HIDDEN_RUN):
                inner = visible_text(child, hidden=hidden, styles=styles)
                parts.append(_opaque(inner) if _marked(child, UNSEEN_RUN) or run_marks & UNSEEN_RUN else inner)
        elif name == "p":
            parts.append(visible_text(child, hidden=hidden, styles=styles) + "\n")
        elif name in TRANSPARENT:
            parts.append(visible_text(child, hidden=hidden, styles=styles))
        elif name not in SILENT and not name.endswith(("RangeStart", "RangeEnd")):
            own = child.text if isinstance(child.tag, str) and child.tag == _MATH_TEXT else None
            parts.append(_opaque((own or "") + visible_text(child, hidden=hidden, styles=styles)))
    text = "".join(parts)
    return _opaque(text) if marks & UNSEEN_RUN else text


def _style(element, properties: str, name: str) -> str:
    """The style id the element's properties name; "" when they name none."""
    found = element.find(f"{_W}{properties}/{_W}{name}")
    return "" if found is None else found.get(_W + "val", "")


def _whole_term(term: str) -> str:
    """A term as a pattern: whole words at its ends, any whitespace for each of its spaces."""
    body = r"\s+".join(re.escape(word) for word in term.split())
    return (r"(?<!\w)" if re.match(r"\w", term) else "") + body + (r"(?!\w)" if re.search(r"\w$", term) else "")


def statement_pattern(statement: list) -> re.Pattern:
    """The whole sentence: the terms and figure slots in order, the separators between them and its full stop."""
    if not statement or not isinstance(statement[0], str):
        raise FidelityError("a statement starts with a term")
    pattern = _whole_term(statement[0])
    for previous, item in zip(statement, statement[1:]):
        if not isinstance(item, str):
            pattern += rf"\s+({PLAIN_DECIMAL})"
        else:
            pattern += (TERM_GAP if isinstance(previous, str) else AFTER_FIGURE) + _whole_term(item)
    return re.compile(pattern + SENTENCE_END)


def statement_is_bound(text: str, statement: list, follows: str | None = None) -> bool:
    """Whether the first term occurs and every occurrence of it starts a sentence that is exactly the statement; with
    follows, also whether the paragraph starts with it and the statement is the paragraph's second sentence."""
    pattern = statement_pattern(statement)
    slots = [item for item in statement if not isinstance(item, str)]
    starts = [match.start() for match in re.finditer(_whole_term(statement[0]), text, re.IGNORECASE)]
    if not starts:
        return False
    for start in starts:
        matched = pattern.match(text, start)
        if matched is None or not SENTENCE_START.search(text[:start]) or [Decimal(figure) for figure in matched.groups()] != slots:
            return False
    if follows is None:
        return True
    before = text[:starts[0]]
    return bool(re.match(_whole_term(follows), before)) and [match.end() for match in SENTENCE_BOUNDARY.finditer(before)] == [len(before)]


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
    sources: dict = {}
    entries = []
    for entry in register["entries"]:
        name = entry["docx"]
        if name not in listed:
            raise FidelityError(f"register DOCX {name} is not tracked")
        if name not in sources:
            sources[name] = Source(docx.Document(str(overrides.get(name, root / name))), register, name)
        entries.append(check_entry(entry, sources[name]))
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
