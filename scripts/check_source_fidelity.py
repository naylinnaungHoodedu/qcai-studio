"""The source-fidelity check over the 12 tracked DOCX (plan F-7 "Remedy: source-fidelity CI check"; plan Phase 7 P (R-18);
Phase 11 task 3 and AC-11-3, slice 11-B; Phase 7 spec 4.12; PD-49, PD-99).

Run: python scripts/check_source_fidelity.py --write docs/evaluation/phase11/source_fidelity_report_v2.json
     python scripts/check_source_fidelity.py --check docs/evaluation/phase11/source_fidelity_report_v2.json
     python scripts/check_source_fidelity.py --require-zero        (AC-11-3's registered half; a CI step since 11-B)

The register is v2 (docs/evaluation/phase11/source_fidelity_register_v2.json, format_version 2; Phase 11 slice 11-B, design
E11, PD-99). Register v1 (docs/evaluation/phase7/source_fidelity_register.json) and its report v1 are dated, hash-pinned
records of main 1ca74df4; --register with a format_version 1 register is exit 2 (SC-11B-20). The register holds only
established source facts: the plan's measured facts (F-7, E-30: the QUEN row's External Sens. and External FP Rate, and the
"perfectly aligned" wording where GEA = 0.40) and the source values of the Content Owner's correction at source of
2026-12-01 (P2-12-D-16). Q-11 (other DOCX-source discrepancies) is unresolved, so nothing else is in it; its two "candidates"
(DI-105's External Dice column and "vastly outperforming" wording) are located, never valued. The checker lists the DOCX
with `git ls-files '*.docx'` (exactly 12, else exit 2) and reads each read-only with python-docx. Locations are by label and
anchor, never by index (former indices are kept as "seen_at" and never read):
- a table is the one top-level table of its entry's DOCX whose whole header row, key columns and full list of key cells (per
  data row, the cells of the key columns) equal the registered ones; none or several, or a removed (tracked-deleted or
  hidden) row or cell, is exit 2 ("register table not found"). An equal table in another DOCX is not counted;
- a number entry's row is the one whose key cells equal its registered key, its column the one whose header equals its
  column label (a repeated label is exit 2); the cell holds a plain decimal compared with the source value as decimals;
- a paragraph is the one body paragraph (content controls and accepted insertions included) whose text holds the
  registered anchor (both read as plain text: spaces and dashes as one space, hidden runs included); several are exit 2; none makes its entries "location changed" (a mismatch, exit 7 under
  --require-zero), so an inserted, deleted or moved paragraph or table elsewhere moves no location;
- an absent_phrase entry requires its anchored paragraph and matches when the phrase is absent from the whole document,
  compared without case, whitespace, hyphens and characters that show nothing (visible_letters), in each paragraph with its
  hidden runs and in each without them;
- a bound_statement entry binds each figure of one sentence of its anchored paragraph to its metric, comparator and
  dataset. The statement is the whole sentence: its terms (whole words; a space in a term stands for any whitespace) and its
  figure slots in order, with only whitespace, commas, semicolons and parentheses between terms, and beside a figure only
  whitespace (after it also a comma or semicolon, and "(" before the next term), up to its full stop. So no word, other
  figure, sign, comparison, approximation or percent mark can enter, and "?" does not end it; each slot equals its value (a
  slot names a number entry, whose source value it takes, or gives a value of its own). An equality term ("equal to
  SubgraphX") names two number entries of one table and dataset, and holds only while both DOCX cells hold their equal
  source values. "follows" names how the paragraph's first sentence starts, the statement being the second. "mentions"
  close the document to a second statement of the same metric, dataset or comparator: a term occurs only in the registered
  contexts, each as often as registered ("{figure}" in a context is any one plain decimal). The statement's first term must
  occur in the paragraph, and every occurrence of it must start a sentence that binds.
- block pins: the register pins the SHA-256 of each located table and anchored paragraph ("table:<id>", "paragraph:<id>")
  and of the nearest paragraph before and after each within its section (":before", ":after"; a block already pinned keeps
  its first key). An edit inside a pinned block, or a move of a registered block to new neighbours, is a mismatch until the
  register's pins are deliberately re-approved; an insertion away from them changes nothing.
Paragraph and cell text is read with tracked changes accepted (visible_text): every run, also inside tracked insertions,
content controls, smart tags, hyperlinks and fields, without tracked deletions. Content that is not plain text (a symbol,
drawing, equation, struck or hidden run) inside a bound sentence or registered cell never matches. It never prints or stores
other DOCX text: the report holds the DOCX paths and sha256s, the cell values the register names, "present"/"absent",
"bound"/"not bound", block hashes and the candidates' cell and paragraph counts. Engineering edits no DOCX (D-16, D-31).
"registered_checks" is "match" when every entry and pin matches; "ac_11_3" stays "pending", and "ac_11_3_open" names what
AC-11-3 still needs.
Exit codes: 0 ok; 1 the report differs from a fresh run (--check); 2 usage, a DOCX count other than 12, a register v1, or a
register location that is not found or not unique; 7 mismatches under --require-zero.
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
DEFAULT_REGISTER = REPO_ROOT / "docs" / "evaluation" / "phase11" / "source_fidelity_register_v2.json"
DEFAULT_REPORT = REPO_ROOT / "docs" / "evaluation" / "phase11" / "source_fidelity_report_v2.json"
DOCX_COUNT = 12
EXIT_OK, EXIT_DIFFERS, EXIT_USAGE, EXIT_MISMATCH = 0, 1, 2, 7
REGISTER_FORMAT_VERSION = 2
# Format 3: register v2 (label and anchor locations, id-keyed block pins, candidates). Format 2 was register v1's.
REPORT_FORMAT_VERSION = 3
# The separators of a statement's sentence. Beside a figure nothing else may stand (no sign, comparison, approximation,
# percent or other mark): whitespace before it; whitespace after it, with a comma or semicolon before and "(" after that.
TERM_GAP = r"[\s,;()]+"
AFTER_FIGURE = r"[,;]?\s+\(?"
# A sentence ends with a full stop, then at most a footnote number, then whitespace or the paragraph's end; the next one
# starts after that or where the paragraph does.
# A full stop after a digit ends a sentence only when whitespace follows it ("in 2026. On"): with digits after it the stop
# may be a decimal point ("0.905 On"), so "2026.1 On" does not end one. No sentence starts with a lower-case letter.
SENTENCE_END = r"\.(?=[0-9]*(?:\s*\Z|\s+[^\sa-z]))"
SENTENCE_BOUNDARY = re.compile(r"(?:(?<![0-9])[.?!][0-9]*|[.?!])\s+")
SENTENCE_START = re.compile(r"(?:\A|" + SENTENCE_BOUNDARY.pattern + r")\Z")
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
# What AC-11-3 still needs once every registered check matches (Phase 11 spec, AC-11-3 row; DI-105, DI-179). Register v2 is
# built (11-B C6); the items 11-B builds later leave this list in the commit that builds them.
AC_11_3_OPEN = (
    "the inventory gate (11-B C7)",
    "check_source_fidelity.py --require-zero as a CI step (11-B C8; DI-105)",
    "Q-11: other DOCX-source discrepancies are unresolved, the two DI-105 candidates included (DI-105, DI-179)",
)
AC_11_3_MISMATCHES = "zero DOCX mismatches: the correction at source is the Content Owner's (D-16; DI-105)"


class FidelityError(RuntimeError):
    """A usage fault: the DOCX set or a register location is not what the register expects (exit 2)."""


class MovedLocation(FidelityError):
    """A paragraph entry whose anchor occurs in no body paragraph: its entries are "location changed" (a mismatch)."""

    def __init__(self, entry):
        self.block = f"paragraph:{entry['location']['paragraph']}"
        super().__init__(f"register location moved: {entry['id']}")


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
        self.tables = {table["id"]: table for table in register["tables"] if table["docx"] == name}
        self.paragraph_specs = {paragraph["id"]: paragraph for paragraph in register.get("paragraphs", []) if paragraph["docx"] == name}
        self.styles = style_marks(document)
        self.body = list(_visible_children(document.element.body, {"p", "tbl"}))
        # Register v2: every registered table located by its labels, every registered paragraph by its anchor, once.
        self.located_tables = {table_id: locate_table(self, spec) for table_id, spec in self.tables.items()}
        self.located_paragraphs = {paragraph_id: locate_paragraph(self, spec) for paragraph_id, spec in self.paragraph_specs.items()}
        paragraphs = [paragraph for root in (document.element.body, *_second_parts(document)) for paragraph in root.iter(_W + "p")
                      if not _inside(paragraph, "p")]
        # per reading (with and without hidden runs): (paragraph text, its plain_text, whether the paragraph is in a table cell)
        texts = [[visible_text(paragraph, hidden=hidden, styles=self.styles) for paragraph in paragraphs] for hidden in (True, False)]
        self.readings = [[(text, plain_text(text), _inside(paragraph, "tc")) for text, paragraph in zip(reading, paragraphs, strict=True)]
                         for reading in texts]

    def cell(self, element) -> str:
        return visible_text(element, styles=self.styles).strip()


def _visible_children(element, names):
    """Direct content children, including accepted insertions and content controls."""
    for child in element:
        name = _name(child)
        if name in names:
            yield child
        elif name in TRANSPARENT and name not in {"tbl", "tr", "tc"}:
            yield from _visible_children(child, names)


def _block_value(block, styles):
    if _name(block) == "p":
        text = visible_text(block, hidden=False, styles=styles)
        return " ".join(unicodedata.normalize("NFC", text).split())
    # Preserve row, cell and paragraph boundaries, including paragraphs in nested tables.
    return [[[_block_value(child, styles) for child in _visible_children(cell, {"p", "tbl"})]
             for cell in _visible_children(row, {"tc"}) if not _holds(cell.find(_W + "tcPr"), REMOVED_CELL)]
            for row in _visible_children(block, {"tr"}) if not _holds(row.find(_W + "trPr"), REMOVED_ROW)]


def _starts_heading(paragraph, document) -> bool:
    from docx.text.paragraph import Paragraph

    if _name(paragraph) != "p":
        return False
    properties = paragraph.find(_W + "pPr")
    style = Paragraph(paragraph, document).style
    seen = set()
    while True:
        level = properties.find(_W + "outlineLvl") if properties is not None else None
        if level is not None:
            return level.get(_W + "val") in set("012345678")
        if style is None or style.style_id in seen:
            return False
        seen.add(style.style_id)
        properties = style.element.find(_W + "pPr")
        style = style.base_style


def block_hashes(source: Source) -> dict[str, str]:
    """Hash each located registered block ("table:<id>", "paragraph:<id>") and the nearest paragraph before and after it
    within its section ("<key>:before", "<key>:after"). Targets are keyed first, in register order, then neighbours; a
    block already keyed keeps its first key, so each block is hashed once."""
    document = source.document
    blocks = source.body
    position = {id(block): index for index, block in enumerate(blocks)}
    targets = [(f"table:{key}", block) for key, block in source.located_tables.items()]
    targets += [(f"paragraph:{key}", block) for key, block in source.located_paragraphs.items() if block is not None]
    keyed: dict[int, tuple[str, object]] = {}
    for key, block in targets:
        keyed.setdefault(id(block), (key, block))
    for key, block in targets:
        index = position[id(block)]
        for step, role in ((-1, "before"), (1, "after")):
            pos = index
            while 0 <= pos + step < len(blocks):
                left, right = sorted((pos, pos + step))
                if blocks[left].find(_W + "pPr/" + _W + "sectPr") is not None or _starts_heading(blocks[right], document):
                    break
                pos += step
                if _name(blocks[pos]) == "p":
                    keyed.setdefault(id(blocks[pos]), (f"{key}:{role}", blocks[pos]))
                    break
    return {key: canonical_sha256(_block_value(block, source.styles)) for key, block in keyed.values()}


def _table_rows(source: Source, table_element):
    from docx.table import Table

    return list(Table(table_element, source.document._body).rows)


def table_signature(source: Source, table_element, spec: dict):
    """(header, keys) of a table read as the register reads it, or None when it cannot be the registered table: a row or
    cell is removed (a tracked deletion accepted, or hidden), or a key column label is missing or repeated."""
    try:
        rows = _table_rows(source, table_element)
        header = [source.cell(cell._tc) for cell in rows[0].cells]
    except IndexError:
        return None
    if any(_holds(row._tr.find(_W + "trPr"), REMOVED_ROW)
           or any(_holds(tc.find(_W + "tcPr"), REMOVED_CELL) for tc in row._tr.iterchildren(_W + "tc")) for row in rows):
        return None
    if any(header.count(label) != 1 for label in spec["key_columns"]):
        return None
    columns = [header.index(label) for label in spec["key_columns"]]
    try:
        keys = [[source.cell(row.cells[index]._tc) for index in columns] for row in rows[1:]]
    except IndexError:
        return None
    return header, keys


def locate_table(source: Source, spec: dict):
    """The one top-level table of the DOCX whose whole header row and full key-cell list equal the registered ones; none or
    several is exit 2."""
    found = [block for block in source.body if _name(block) == "tbl"
             and table_signature(source, block, spec) == (spec["header"], spec["keys"])]
    if len(found) != 1:
        raise FidelityError(f"register table not found: {spec['id']} matches {len(found)} tables of its DOCX")
    return found[0]


def anchored(source: Source, anchor: str) -> list:
    """The body paragraphs whose text holds the anchor, both read as a mention is (plain_text: any space or dash a space,
    without what shows no glyph), hidden runs included. A location is identity only: a struck or otherwise opaque run in the
    paragraph does not move it, and the content checks still refuse what they cannot read as plain text."""
    wanted = plain_text(anchor)
    return [block for block in source.body if _name(block) == "p" and wanted in plain_text(visible_text(block, styles=source.styles))]


def locate_paragraph(source: Source, spec: dict):
    """The one body paragraph holding the registered anchor; several is exit 2, none is None (its entries: location changed)."""
    found = anchored(source, spec["anchor"])
    if len(found) > 1:
        raise FidelityError(f"register anchor not unique: {spec['id']} occurs in {len(found)} body paragraphs")
    return found[0] if found else None


def check_block_pins(sources: dict, register: dict) -> list[dict]:
    pins = register.get("block_pins")
    if not isinstance(pins, dict) or set(pins) != set(sources):
        raise FidelityError("the register must pin the blocks of each registered document")
    checks = []
    for name, source in sources.items():
        observed = block_hashes(source)
        expected = pins[name]
        if not isinstance(expected, dict) or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in expected.values()):
            raise FidelityError(f"invalid block pins for {name}")
        for block in sorted(expected.keys() | observed.keys()):
            checks.append({"docx": name, "block": block, "expected_sha256": expected.get(block),
                           "observed_sha256": observed.get(block), "match": expected.get(block) == observed.get(block)})
    return checks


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
    """The entry's key cells, by column label: its registered key, which must be one of its table's registered rows."""
    location = entry["location"]
    spec = source.tables.get(location.get("table"))
    key = location.get("key")
    if spec is None or not isinstance(key, list) or key not in spec["keys"] or len(key) != len(spec["key_columns"]):
        raise FidelityError(f"{entry['id']}: the register holds no such table row")
    if key[0] != entry["row_label"]:
        raise FidelityError(f"{entry['id']}: the row label is not the key's first cell")
    return dict(zip(spec["key_columns"], key, strict=True))


def number_cell(entry: dict, source: Source) -> str:
    """The text of a number entry's cell: the row of its key cells, the column of its label, in its located table."""
    key = list(row_key(entry, source).values())
    spec = source.tables[entry["location"]["table"]]
    rows = _table_rows(source, source.located_tables[spec["id"]])
    header = [source.cell(cell._tc) for cell in rows[0].cells]
    if header.count(entry["column_label"]) != 1:
        raise FidelityError(f"{entry['id']}: column label {entry['column_label']!r} occurs {header.count(entry['column_label'])} times")
    column = header.index(entry["column_label"])
    columns = [header.index(label) for label in spec["key_columns"]]
    matched = [row for row in rows[1:] if [source.cell(row.cells[index]._tc) for index in columns] == key]
    if len(matched) != 1:
        raise FidelityError(f"{entry['id']}: {len(matched)} rows hold its key")
    return source.cell(matched[0].cells[column]._tc)


def check_entry(entry: dict, source: Source) -> dict:
    location = entry["location"]
    if entry["kind"] == "number":
        cell = number_cell(entry, source)
        value = Decimal(cell) if re.fullmatch(PLAIN_DECIMAL, cell) else None
        return {"id": entry["id"], "docx_value": cell if value is not None else "non_numeric", "source_value": entry["source_value"],
                "match": value is not None and value == Decimal(entry["source_value"])}
    if entry["kind"] not in ("absent_phrase", "bound_statement"):
        raise FidelityError(f"unknown register entry kind {entry['kind']!r}")
    if location.get("paragraph") not in source.paragraph_specs:
        raise FidelityError(f"{entry['id']}: the register holds no such paragraph")
    paragraph = source.located_paragraphs[location["paragraph"]]
    if paragraph is None:
        raise MovedLocation(entry)
    text = visible_text(paragraph, styles=source.styles)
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


def check_register(register: dict) -> None:
    """Register v2's own shape; a v1 register (a dated record, SC-11B-20) or a malformed one is exit 2."""
    if not isinstance(register, dict) or register.get("format_version") != REGISTER_FORMAT_VERSION:
        raise FidelityError("register format_version 1 is a historical record (docs/evaluation/phase7); use register v2"
                            if isinstance(register, dict) and register.get("format_version") == 1 else "register v2 expected")
    for name in ("tables", "paragraphs", "entries", "candidates"):
        if not isinstance(register.get(name), list):
            raise FidelityError(f"register v2 needs a {name} list")
    ids = [item.get("id") for name in ("tables", "paragraphs", "entries", "candidates") for item in register[name]]
    if any(not isinstance(value, str) or not value for value in ids) or len(ids) != len(set(ids)):
        raise FidelityError("register ids must be unique non-empty strings")
    for table in register["tables"]:
        keys = table.get("keys")
        if not isinstance(keys, list) or len({json.dumps(key) for key in keys}) != len(keys):
            raise FidelityError(f"register table {table['id']}: its keys must be unique")
    for entry in register["entries"]:
        if any(name in entry["location"] for name in ("row", "column")) or isinstance(entry["location"].get("paragraph"), int):
            raise FidelityError(f"{entry['id']}: an index location is register v1's")


def resolve_candidates(register: dict, sources: dict) -> list[dict]:
    """DI-105's candidates, located and counted, never valued (Q-11 answers stay the Content Owner's). A numeric candidate
    is a column of a registered table by its label; a text candidate is one body paragraph by its anchor. A locator that
    resolves to no current cell or not to exactly one paragraph is exit 2."""
    resolved = []
    for candidate in register["candidates"]:
        source = sources.get(candidate.get("docx"))
        locator = candidate.get("locator", {})
        if source is None or not str(candidate.get("di", "")).startswith("DI-"):
            raise FidelityError(f"candidate {candidate.get('id')}: needs a registered DOCX and a DI reference")
        if candidate.get("kind") == "number" and set(locator) == {"table", "column_label"} and locator["table"] in source.located_tables:
            rows = _table_rows(source, source.located_tables[locator["table"]])
            header = [source.cell(cell._tc) for cell in rows[0].cells]
            if header.count(locator["column_label"]) != 1 or len(rows) < 2:
                raise FidelityError(f"candidate {candidate['id']}: its column resolves to no current cell")
            resolved.append({"id": candidate["id"], "kind": "number", "di": candidate["di"], "cells": len(rows) - 1})
        elif candidate.get("kind") == "text" and set(locator) == {"anchor"}:
            found = anchored(source, locator["anchor"])
            if len(found) != 1:
                raise FidelityError(f"candidate {candidate['id']}: its anchor resolves to {len(found)} paragraphs")
            resolved.append({"id": candidate["id"], "kind": "text", "di": candidate["di"], "paragraphs": 1})
        else:
            raise FidelityError(f"candidate {candidate.get('id')}: malformed locator")
    return resolved


def compute(*, root: Path = REPO_ROOT, register_path: Path = DEFAULT_REGISTER, docx_paths: dict[str, Path] | None = None) -> dict:
    """The report. docx_paths maps a register DOCX name to a file to read instead (a test's corrected copy)."""
    import docx

    register = json.loads(Path(register_path).read_text(encoding="utf-8"))
    check_register(register)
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
    for item in (*register["entries"], *register["tables"], *register["paragraphs"], *register["candidates"]):
        name = item.get("docx")
        if name not in listed:
            raise FidelityError(f"register DOCX {name} is not tracked")
        if name not in sources:
            sources[name] = Source(docx.Document(str(overrides.get(name, root / name))), register, name)
    blocks = check_block_pins(sources, register)
    for entry in register["entries"]:
        try:
            entries.append(check_entry(entry, sources[entry["docx"]]))
        except MovedLocation:
            # The anchor left every body paragraph: a content change, reported as a mismatch (its pin is absent too).
            entries.append({"id": entry["id"], "docx_value": "location changed",
                            "source_value": entry["source_value"], "match": False})
    candidates = resolve_candidates(register, sources)
    mismatches = sum(not check["match"] for check in (*entries, *blocks))
    return {
        "report": "qcai-source-fidelity-report", "format_version": REPORT_FORMAT_VERSION,
        "register_sha256": canonical_sha256(register), "docx": hashes, "entries": entries, "blocks": blocks,
        "candidates": candidates, "mismatches": mismatches,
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
