"""The source-fidelity check over the 12 tracked DOCX (plan F-7 "Remedy: source-fidelity CI check"; plan Phase 7 P (R-18);
Phase 11 task 3 and AC-11-3, slice 11-B; Phase 7 spec 4.12; PD-49, PD-99, PD-100, PD-101).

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
with `git ls-files -z '*.docx'` (once per run; exactly 12, else exit 2, as is a git failure or a 120 s timeout) and reads
each read-only with python-docx. Locations are by label and
anchor, never by index (former indices are kept as "seen_at" and never read):
- a table is the one top-level table of its entry's DOCX whose whole header row, key columns and full list of key cells (per
  data row, the cells of the key columns) equal the registered ones; none or several, or a removed (tracked-deleted or
  hidden) row or cell, is exit 2 ("register table not found"). An equal table in another DOCX is not counted;
- a number entry's row is the one whose key cells equal its registered key, its column the one whose header equals its
  column label (a repeated label is exit 2); the cell holds a plain decimal compared with the source value as decimals.
  The register's source value is itself a plain decimal string for a number entry and a non-empty string for an absent
  phrase or a bound statement; any other value is a malformed register, exit 2, in every mode (addendum E1);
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
AC-11-3 still needs. The report's "inventory" block holds every count of the numeric inventory below (statuses, forms,
kinds, DI-105's numeric cells and text items apart, images, and the out-of-scope counts); it never refuses content.

The numeric inventory (11-B C7; design E11, PD-100, PD-101; docs/evaluation/phase11/numeric_inventory_v1.json):
     python scripts/check_source_fidelity.py --require-inventory-current [--base-ref FETCH_HEAD]   (a CI step since 11-B)
     python scripts/check_source_fidelity.py --write-inventory --authority <decision id>          (after review only)
- reading: every w:p of the main document once, with visible_text's marked reading (hidden runs in, tracked deletions
  out, insertions in) and OPAQUE removed, so hidden and struck runs count and are flagged: a struck or hidden stretch is
  marked in the context, so striking or hiding a figure is drift (D4-02); a run set raised or lowered (w:vertAlign
  superscript or subscript, by its properties or style) is a token boundary whose digits are out (D4-04); a paragraph or
  content control in a table cell (at any depth) is a "cell" token's, every other one a "body" token's;
- the token (PD-100): an optional sign ("-", "+" or U+2212, not after a word character or ")"), a number with or without a
  leading zero (".828"), with optional thousands separators and dotted parts, or with a decimal exponent ("1e-3",
  "1.2E+5"), then optionally "%", " percent", " per cent" or " percentage point(s)"; listed when it has a dot, a thousands
  separator, an exponent or a percent expression, as its exact string, with form decimal, percent, thousands, dotted (two
  or more dots: "5.0.1" and a footnote-glued "0.828.1" alike) or scientific. A dot directly after a word character, a dot
  or ellipsis, a closing bracket, "%", a closing quote, a closing "$" or an inline drawing is a full stop, so the digits
  after it are a bare integer (a citation number glued after a sentence). Bare integers, number words, fractions,
  superscript digits, the digits of a raised or lowered run, automatic list numbers and images are out (counted in the
  report);
- the allow-list: a part whose content type is not main document, styles, settings, webSettings, numbering, fontTable,
  fonts, theme, core or extended properties or PNG is exit 2 whether or not it holds a digit (header, footer, notes,
  comments, glossary, chart, SmartArt, embedded workbook or object, altChunk, another image type), and so is a body element
  outside visible_text's vocabulary (an equation, text box, AlternateContent, object, altChunk, symbol, note reference), a
  drawing that is not a picture or whose alt text holds a digit, a table whose alt text (caption or description) holds a
  digit (D4-03), text holding a noncharacter (the reading's marks) and a VML pict other than the bare horizontal-rule rect.
  R-18 reads headers and notes for terms and phrases, which needs no location; the inventory has no identity rule there;
- identity: per DOCX an ordered list of tokens, each with kind, heading-trail hash (the Heading 1-4 text above, masked),
  context hash (the paragraph; for a cell also its table's header row, the row's key cell, the column label, the cell's
  text and the nearest non-empty paragraphs before and after the table; masked: listed tokens as "#", a struck or hidden
  stretch marked), occurrence, form, value and status; "pictures", each displayed body picture's PNG part and sha256 in
  document order, and apart from them "unshown", each PNG part no displayed picture shows, by name (format v2, R75-03: in
  v1 one list held both, so a picture whose drawing was removed while its part stayed could keep its row). Only hashes,
  values and ordinals are stored, never DOCX text. A changed value, sign, unit, neighbour word, order, heading, caption,
  strike or hidden mark, or a changed, added, removed, reordered or no longer displayed image is drift; NOT_DRIFT names
  what the identity cannot see. Documents are paired by path: a renamed or moved DOCX is named as
  "document:<path>" on each side, and every DOCX both sides hold is still compared token by token (D4-07); a changed
  order of the DOCX is "documents", and a path listed twice, or counts.documents other than the number of blocks, is a
  malformed inventory (exit 2), so --write-inventory leaves the file untouched (addendum E2);
- status (PD-101), derived, never hand-set: "registered_match" when the token is exactly the cell of a number entry or
  exactly a figure slot of a bound statement (a footnote glued after the slot's figure ignored) and that entry matches;
  "known_mismatch_candidate" in a DI-105 numeric candidate's cell; else "unverified";
- the gate: exit 8 when the committed inventory differs from a fresh run (identities only are named), when an earlier
  "changes" entry was edited or removed, when an identity changed since --base-ref without a later "changes" entry naming
  it, or when the base holds an inventory and head does not. A base without one passes with "no base inventory at <ref>:
  append-only not checked" (the 11-B pull request itself). CI passes the pull request's base commit, on a push to main the
  commit before the push, and on any other push main's tip, so a branch behind main can see main's own changes (the exit 8
  message says so; D4-01). The base copy is read by `git cat-file blob <ref>:<path>` (addendum E3). Exit 2 for
  an unknown ref, an unreadable git object, a missing inventory with no base copy, a malformed inventory, register or base,
  and a refused part or element. --write-inventory appends {authority, identities, recorded} to "changes" (recorded: the
  UTC date; entries before R75-03 have none); the authority id is checked for form only, so review of the diff is the
  control (the author of a bad change could rewrite the inventory). A v1 inventory is read as a base or a committed copy
  and compared, its rows named "<path>:media:<part>"; a v1 copy at head is never current.
Exit codes: 0 ok; 1 the report differs from a fresh run (--check); 2 usage, a DOCX count other than 12, a register v1 or
a malformed register (addendum E1), a register location that is not found or not unique, a refused part or element, or
any fault reading the register, an inventory, a report, a DOCX or git (OSError, ValueError, KeyError, TypeError,
AttributeError, ArithmeticError, a subprocess error, a bad zip or package, XML that does not parse; D4-05); 7 mismatches
under --require-zero; 8 the numeric inventory is not current or not append-only.
"""

from __future__ import annotations

import argparse
import copy
from datetime import UTC, datetime
from decimal import Decimal
import functools
import hashlib
import json
import operator
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
import zipfile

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
# The register entry kinds whose source value is text the report repeats (addendum E1: a non-empty string).
TEXT_SOURCE_VALUE = {"absent_phrase": "an absent phrase's", "bound_statement": "a bound statement's"}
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
STRUCK_RUN = frozenset({"strike", "dstrike"})
UNSEEN_RUN = HIDDEN_RUN | STRUCK_RUN
# What AC-11-3 still needs once every registered check matches (Phase 11 spec, AC-11-3 row; DI-105, DI-179). Register v2,
# the inventory gate and the --require-zero CI step are built (11-B C6-C8); what is left is the Content Owner's.
AC_11_3_OPEN = (
    "Q-11: other DOCX-source discrepancies are unresolved, the two DI-105 candidates included, and nearly every inventoried "
    "figure is unverified (DI-105, DI-179)",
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


_TRACKED: dict[str, list[str]] = {}


def tracked_docx(root: Path) -> list[str]:
    """The tracked DOCX under root, sorted: listed once per root for the process, NUL-separated and read as UTF-8 (D4-08).
    A failed, timed-out (120 s) or missing git, or a path that is not UTF-8, is exit 2."""
    key = str(Path(root).resolve())
    if key not in _TRACKED:
        try:
            listed = subprocess.run(["git", "ls-files", "-z", "--", "*.docx"], cwd=root, capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise FidelityError("git ls-files timed out after 120 s") from None
        except OSError as exc:
            raise FidelityError(f"git ls-files could not run ({type(exc).__name__})") from None
        if listed.returncode != 0:
            raise FidelityError("git ls-files failed")
        try:
            names = listed.stdout.decode("utf-8").split("\0")
        except UnicodeDecodeError:
            raise FidelityError("git ls-files listed a path that is not UTF-8") from None
        _TRACKED[key] = sorted(name for name in names if name)
    return list(_TRACKED[key])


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
    """Per style id the run marks (UNSEEN_RUN) that it or a style it is based on sets, and RAISED_MARK when its runs are
    raised or lowered (its own w:vertAlign, else the one it is based on; only the numeric inventory reads it, D4-04); "" is
    the default paragraph style."""
    styles = {style.get(_W + "styleId"): style for style in document.styles.element.iterchildren(_W + "style")}

    def marks(style_id, seen=()) -> frozenset:
        style = styles.get(style_id)
        if style is None or style_id in seen:
            return frozenset()
        based = style.find(_W + "basedOn")
        own = frozenset(name for name in UNSEEN_RUN if _marked(style, frozenset({name})))
        inherited = frozenset() if based is None else marks(based.get(_W + "val"), (*seen, style_id))
        align = style.find(f"{_W}rPr/{_W}vertAlign")
        if align is not None:
            inherited = (inherited - {RAISED_MARK}) | ({RAISED_MARK} if align.get(_W + "val") in RAISED_ALIGNMENTS else frozenset())
        return own | inherited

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
    return source.cell(number_tc(entry, source))


def number_tc(entry: dict, source: Source):
    """The w:tc element of a number entry's cell (number_cell reads its text; the inventory marks its token)."""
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
    return matched[0].cells[column]._tc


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


def visible_text(element, *, hidden: bool = True, styles: dict | None = None, drawn: str = OPAQUE, marked: bool = False) -> str:
    """The text of a paragraph or table cell with tracked changes accepted: every descendant run's,
    in tracked insertions, content controls, smart tags, hyperlinks and fields too, without tracked deletions. Where the
    content is not plain text (a symbol, drawing, equation, note reference, struck or hidden run, also by its character or
    paragraph style (styles, from style_marks), or an element not named here) it holds OPAQUE, which no binding accepts, and
    the text inside. With hidden=False the hidden runs are left out (what a reader sees; a struck run is seen). A drawing
    or VML picture opens with drawn instead of OPAQUE (the numeric inventory's DRAWN; every other reader keeps OPAQUE).
    marked=True is the numeric inventory's reading (D4-02, D4-04): a run or paragraph read as raised or lowered, struck or
    hidden opens with its RUN_OPEN marks and closes with as many RUN_CLOSE, instead of OPAQUE."""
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
                inner = visible_text(child, hidden=hidden, styles=styles, drawn=drawn, marked=marked)
                if marked:
                    opened = _run_marks(child, run_marks)
                    parts.append(opened + inner + RUN_CLOSE * len(opened))
                else:
                    parts.append(_opaque(inner) if _marked(child, UNSEEN_RUN) or run_marks & UNSEEN_RUN else inner)
        elif name == "p":
            parts.append(visible_text(child, hidden=hidden, styles=styles, drawn=drawn, marked=marked) + "\n")
        elif name in TRANSPARENT:
            parts.append(visible_text(child, hidden=hidden, styles=styles, drawn=drawn, marked=marked))
        elif name not in SILENT and not name.endswith(("RangeStart", "RangeEnd")):
            own = child.text if isinstance(child.tag, str) and child.tag == _MATH_TEXT else None
            inner = _opaque((own or "") + visible_text(child, hidden=hidden, styles=styles, drawn=drawn, marked=marked))
            parts.append(drawn + inner[1:] if name in ("drawing", "pict") else inner)
    text = "".join(parts)
    if marked:
        opened = (RAISED_OPEN if RAISED_MARK in marks else "") + _unseen_marks(marks)
        return opened + text + RUN_CLOSE * len(opened)
    return _opaque(text) if marks & UNSEEN_RUN else text


def _run_marks(run, from_style: frozenset) -> str:
    """The marked reading's opening marks of a run: raised or lowered (its own w:vertAlign, else its character style's),
    struck and hidden (its own properties or its character style)."""
    align = run.find(f"{_W}rPr/{_W}vertAlign")
    raised = align.get(_W + "val") in RAISED_ALIGNMENTS if align is not None else RAISED_MARK in from_style
    own = frozenset(name for name in UNSEEN_RUN if _marked(run, frozenset({name})))
    return (RAISED_OPEN if raised else "") + _unseen_marks(own | from_style)


def _unseen_marks(marks: frozenset) -> str:
    return (STRUCK_OPEN if marks & STRUCK_RUN else "") + (HIDDEN_OPEN if marks & HIDDEN_RUN else "")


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
        # Addendum E1: a number entry's source value is a plain decimal string ('n/a', '0,828' or '' raised Decimal's
        # InvalidOperation; a JSON number, or '0.828 ', which Decimal reads after stripping, was taken as the value and
        # reported as a DOCX mismatch); a text entry's is a non-empty string. Either way a malformed register, exit 2.
        value = entry.get("source_value")
        if entry.get("kind") == "number" and not (isinstance(value, str) and re.fullmatch(PLAIN_DECIMAL, value)):
            raise FidelityError(f"malformed register: {entry['id']}: a number entry's source_value is a plain decimal string")
        if entry.get("kind") in TEXT_SOURCE_VALUE and not (isinstance(value, str) and value.strip()):
            raise FidelityError(f"malformed register: {entry['id']}: {TEXT_SOURCE_VALUE[entry['kind']]} source_value is a "
                                "non-empty string")


def candidate_tcs(candidate: dict, source: Source) -> list:
    """The w:tc elements of a numeric candidate's column below the header row of its located table; a label that is
    missing or repeated, or a table without a data row, is exit 2."""
    locator = candidate["locator"]
    rows = _table_rows(source, source.located_tables[locator["table"]])
    header = [source.cell(cell._tc) for cell in rows[0].cells]
    if header.count(locator["column_label"]) != 1 or len(rows) < 2:
        raise FidelityError(f"candidate {candidate['id']}: its column resolves to no current cell")
    column = header.index(locator["column_label"])
    if any(len(row.cells) <= column for row in rows[1:]):
        raise FidelityError(f"candidate {candidate['id']}: its column resolves to no current cell")
    return [row.cells[column]._tc for row in rows[1:]]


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
            resolved.append({"id": candidate["id"], "kind": "number", "di": candidate["di"], "cells": len(candidate_tcs(candidate, source))})
        elif candidate.get("kind") == "text" and set(locator) == {"anchor"}:
            found = anchored(source, locator["anchor"])
            if len(found) != 1:
                raise FidelityError(f"candidate {candidate['id']}: its anchor resolves to {len(found)} paragraphs")
            resolved.append({"id": candidate["id"], "kind": "text", "di": candidate["di"], "paragraphs": 1})
        else:
            raise FidelityError(f"candidate {candidate.get('id')}: malformed locator")
    return resolved


# ===================================================================== the numeric inventory (11-B C7; E11, PD-100, PD-101)

# PD-100, the in-scope numeric token: an optional sign ("-", "+" or U+2212, not after a word character or ")"), a number
# with or without a leading zero (".828"), with optional thousands separators and dotted parts, or a decimal exponent
# ("1e-3", "1.2E+5": form scientific, never after a word character, so a hash or an id is not one), then optionally "%",
# " percent", " per cent" or " percentage point(s)". It is listed when it has a dot, a thousands separator, an exponent or
# a percent expression, as its exact string, sign included (R75-01). A dot is a full stop, never the start of a number
# without a leading zero, directly after a word character, a dot or ellipsis, a closing bracket, "%", a typographic
# closing quote, an ASCII quote or "$" that follows a non-space (a closing quote, a closing LaTeX "$") or an inline drawing
# (FULL_STOP): the digits after it are a bare integer, a citation number glued after a sentence (110 in the 12 DOCX).
# A run set raised or lowered (w:vertAlign superscript or subscript: a note mark, an exponent) is a token boundary (D4-04):
# the matcher reads each of its characters as RAISED, which no number holds, a dot after which is a full stop and a sign
# after which is an operator, as after a word character; its digits are out of every token.
RAISED = "\ufdd2"
FULL_STOP_BEFORE = r"(?<![\w.\u2026)\]}%\u201d\u2019\u00bb\ufdd2])(?<!\S[\"'$])"
TOKEN = re.compile(r"(?P<sign>(?<![\w)\ufdd2])[-+\u2212])?(?<![0-9])"
                   r"(?P<number>(?:(?<![\w.])[0-9]+(?:\.[0-9]+)?|" + FULL_STOP_BEFORE + r"\.[0-9]+)[eE][-+\u2212]?[0-9]+(?!\w)"
                   r"|[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)*|[0-9]+(?:\.[0-9]+)*|" + FULL_STOP_BEFORE + r"\.[0-9]+(?:\.[0-9]+)*)(?![0-9])"
                   r"(?P<percent>[ \u00a0]?%|\s+(?i:percentage\s+points?|percent|per\s+cent)(?!\w))?")
# The inventory's reading of a drawing before it is removed, and of the full stop directly after one: Unicode
# noncharacters, never in interchange text, one character each.
DRAWN, FULL_STOP = "\ufdd1", "\ufdd0"
# The inventory's run marks (D4-02, D4-04): visible_text(marked=True) opens a run read as raised or lowered, struck or
# hidden (by its own properties, its character style or its paragraph's style) with one of these and closes it with
# RUN_CLOSE; inventory_reading turns them into per-character flags. Noncharacters too; a DOCX whose text holds one
# (U+FDD0-U+FDEF) is refused. In a context a struck or hidden stretch is marked (CONTEXT_MARKS), so hiding or striking a
# figure, or its neighbour words, is drift; raising one takes it out of the token.
RAISED_FLAG, STRUCK_FLAG, HIDDEN_FLAG = 1, 2, 4
RUN_OPEN = {"\ufdd3": RAISED_FLAG, "\ufdd4": STRUCK_FLAG, "\ufdd5": HIDDEN_FLAG}
RAISED_OPEN, STRUCK_OPEN, HIDDEN_OPEN = RUN_OPEN
RUN_CLOSE = "\ufdd6"
CONTEXT_MARKS = {state: chr(0xFDE0 + state) for state in (0, STRUCK_FLAG, HIDDEN_FLAG, STRUCK_FLAG | HIDDEN_FLAG)}
NONCHARACTER = re.compile("[\ufdd0-\ufdef]")
RAISED_ALIGNMENTS = frozenset({"superscript", "subscript"})
RAISED_MARK = "raised"  # style_marks' name for a style that raises or lowers its runs (w:vertAlign)
TOKEN_FORMS = ("decimal", "percent", "thousands", "dotted", "scientific")
TOKEN_KINDS = ("body", "cell")
TOKEN_STATUSES = ("registered_match", "known_mismatch_candidate", "unverified")
TOKEN_KEYS = frozenset({"id", "kind", "trail", "context", "occurrence", "form", "value", "status"})
# Out of the token, counted in the report's inventory block (never listed): digit runs outside a listed token (bare
# integers, also inside words, and the digits of a raised or lowered run), cardinal number words, fractions, superscript
# digits (exponents and note marks alike: superscript characters, and superscript runs holding a digit), automatic list
# numbers (paragraphs with a numbering property) and images (PNG parts, hashed in the inventory, not read).
NUMBER_WORDS = re.compile(r"(?<!\w)(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
                          r"|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
                          r"|hundred|thousand|million|billion|trillion)(?!\w)", re.IGNORECASE)
FRACTIONS = re.compile(r"(?<![0-9])[0-9]+/[0-9]+(?![0-9])|[\u00bc-\u00be\u2150-\u215e]")
SUPERSCRIPT_DIGITS = re.compile(r"[\u00b2\u00b3\u00b9\u2070\u2074-\u2079]")
EXIT_INVENTORY = 8
DEFAULT_INVENTORY = REPO_ROOT / "docs" / "evaluation" / "phase11" / "numeric_inventory_v1.json"
INVENTORY_RECORD = "qcai-numeric-inventory"
INVENTORY_FORMAT_VERSION = 2
# The image lists of a DOCX per format version. v1 (until R75-03) held one "media" list: the displayed pictures in document
# order, then the PNG parts no picture displays, by name, with nothing between them, so a picture whose drawing was removed
# while its relationship and part stayed could keep its row and its place. v2 keeps the two apart. A v1 inventory is read
# only to be compared (a base, or a committed copy to regenerate); its "media" rows are named "<path>:media:<part>".
MEDIA_LISTS = {1: ("media",), 2: ("pictures", "unshown")}
MEDIA_NAMES = {"media": "media", "pictures": "picture", "unshown": "unshown"}
RECORDED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# --authority: a recorded decision id (checked for form only; review of the diff is the control, PD-101).
AUTHORITY = re.compile(r"(?:P[0-9]+(?:-[0-9]+)?-D|PD|DI|D)-[0-9]+")
# The parts a tracked DOCX may hold, by content type; any other part is refused whether or not it holds a digit (a header,
# footer, footnotes, endnotes, comments, glossary, chart, SmartArt, embedded workbook or object, altChunk, another image
# type): the inventory has no identity rule for a token there, so it stops instead of passing it (R-18 reads headers and
# notes for terms and phrases, which needs no location).
_CT = "application/vnd.openxmlformats-officedocument."
ALLOWED_PARTS = frozenset({
    _CT + "wordprocessingml.document.main+xml", _CT + "wordprocessingml.styles+xml", _CT + "wordprocessingml.settings+xml",
    _CT + "wordprocessingml.webSettings+xml", _CT + "wordprocessingml.numbering+xml", _CT + "wordprocessingml.fontTable+xml",
    _CT + "obfuscatedFont", "application/x-font-ttf", _CT + "theme+xml",
    "application/vnd.openxmlformats-package.core-properties+xml", _CT + "extended-properties+xml", "image/png"})
PICTURE_URI = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_PIC = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_V = "{urn:schemas-microsoft-com:vml}"
# The body elements the inventory reads (visible_text's vocabulary); "drawing" and "pict" are checked on their own.
READ = frozenset({"p", "r", "t", *RUN_CHARACTERS, *TRANSPARENT})
# Stated in the inventory, PD-100 and DI-179: what the ordered identity cannot see.
NOT_DRIFT = (
    "an inserted paragraph without a listed token (a trade-off; directly beside a table it changes the table's context and is drift)",
    "a move past paragraphs without a listed token only, under the same heading",
    "a moved or swapped heading that is not in a Heading 1-4 style",
    "a swap of table captions that are neither the nearest non-empty paragraph before nor after the table",
    "a change to anything outside the token: bare integers, number words, fractions, the digits of a raised or lowered run "
    "(superscript or subscript, a token boundary), list numbers (counted in the report, not listed) and the content of images "
    "(each displayed picture's PNG part is hashed in document order and each part no picture displays apart, so a changed, "
    "added, removed, reordered or no longer displayed image is drift, but its figures are unread)",
    "a figure written as a bare integer: a number attached to letters or a unit (5nm, 10x, Q1), a range's integer ends "
    "(3-5, either dash), a decimal comma (0,5), thousands separated by spaces, a caret or superscript exponent (10^-3, "
    "10 with a superscript -3) and the digits after a full stop (a dot directly after a word character, a dot, a closing "
    "bracket, %, a closing quote, a closing $ or an inline drawing: a citation number glued after a sentence, also where "
    "an author wrote a figure without its leading zero there)",
    "a sign or approximation written outside the token (an en or em dash used as a minus, +/-, ~, <, >): it is in the "
    "masked context, so changing it is drift, but the token's value does not carry it",
)


def token_form(match: re.Match) -> str | None:
    """The listed token's form, or None for a bare integer (not listed)."""
    number = match.group("number")
    if match.group("percent"):
        return "percent"
    if "e" in number.lower():
        return "scientific"
    if number.count(".") >= 2:
        return "dotted"  # a version-like "5.0.1" and a footnote-glued "0.828.1" look alike: both listed whole
    if "," in number:
        return "thousands"
    return "decimal" if "." in number else None


def listed_tokens(text: str, flags: list[int] | None = None) -> list[tuple[int, int, str, str]]:
    """(start, end, exact string, form) of every listed token of the text, in order. With inventory_reading's flags, each
    raised or lowered character reads as RAISED, so no token holds or crosses one (D4-04)."""
    view = text if flags is None else "".join(RAISED if flag & RAISED_FLAG else character for character, flag in zip(text, flags, strict=True))
    return [(match.start(), match.end(), match.group(), form) for match in TOKEN.finditer(view) if (form := token_form(match))]


def masked(text: str, flags: list[int] | None = None) -> str:
    """A context without its figures: every listed token as "#", each struck or hidden stretch between CONTEXT_MARKS (a
    token takes the marks of any of its characters; D4-02), NFC, whitespace as single spaces."""
    flags = [0] * len(text) if flags is None else flags
    pieces, state, at = [], 0, 0

    def emit(piece: str, flag: int) -> None:
        nonlocal state
        if flag & (STRUCK_FLAG | HIDDEN_FLAG) != state:
            state = flag & (STRUCK_FLAG | HIDDEN_FLAG)
            pieces.append(CONTEXT_MARKS[state])
        pieces.append(piece)

    for start, end, _, _ in listed_tokens(text, flags):
        for index in range(at, start):
            emit(text[index], flags[index])
        emit("#", functools.reduce(operator.or_, flags[start:end], 0))
        at = end
    for index in range(at, len(text)):
        emit(text[index], flags[index])
    if state:
        pieces.append(CONTEXT_MARKS[0])
    replaced = "".join(pieces).replace(FULL_STOP, ".")
    return " ".join(unicodedata.normalize("NFC", replaced).split())


def masked_reading(element, styles: dict) -> str:
    """masked() of an element's inventory_reading."""
    return masked(*inventory_reading(element, styles))


def _digest(value) -> str:
    return canonical_sha256(value)[:32]


def token_id(kind: str, trail: str, context: str, occurrence: int) -> str:
    return canonical_sha256([kind, trail, context, occurrence])[:16]


def inventory_reading(element, styles: dict) -> tuple[str, list[int]]:
    """A paragraph's or cell's text as the inventory reads it, with a flag per character (RAISED_FLAG, STRUCK_FLAG,
    HIDDEN_FLAG; D4-02, D4-04): visible_text's marked reading with hidden runs and tracked changes accepted (insertions in,
    deletions out), its marks and OPAQUE removed, so hidden and struck runs count and are flagged. A dot directly after an
    inline drawing with no digit before the drawing is a full stop (the 12 DOCX hold 28, each a citation number after an
    equation image's sentence): it reads as FULL_STOP, so no number without a leading zero starts there, and masked() writes
    it back as "." (one character for one, so every position is the reading's)."""
    text = visible_text(element, hidden=True, styles=styles, drawn=DRAWN, marked=True)
    marks = f"{OPAQUE}{DRAWN}{''.join(RUN_OPEN)}{RUN_CLOSE}"
    text = re.sub(f"(?<![0-9{marks}])([{marks}]*{DRAWN}[{marks}]*)\\.(?=[0-9])", lambda match: match.group(1) + FULL_STOP, text)
    characters, flags, opened = [], [], []
    for character in text:
        if character in RUN_OPEN:
            opened.append(RUN_OPEN[character])
        elif character == RUN_CLOSE:
            opened.pop()
        elif character not in (OPAQUE, DRAWN):
            characters.append(character)
            flags.append(sum(set(opened)))
    return "".join(characters), flags


def inventory_text(element, styles: dict) -> str:
    """inventory_reading's text alone."""
    return inventory_reading(element, styles)[0]


def _label(element) -> str:
    local = element.tag.rsplit("}", 1)[-1]
    return f"{element.prefix}:{local}" if element.prefix else local


def refused_part(document) -> str | None:
    """The first part outside ALLOWED_PARTS, by content type and part name (never its content)."""
    for part in document.part.package.iter_parts():
        if part.content_type not in ALLOWED_PARTS:
            return f"refused part: {part.content_type} ({part.partname})"
    return None


def refused_element(element) -> str | None:
    """The first body element the inventory cannot read: an equation, text box, AlternateContent, object, altChunk, symbol,
    note reference or any element not named in READ; a drawing that is not a picture or whose alt text holds a digit; a
    table whose alt text (w:tblCaption, w:tblDescription) holds a digit (D4-03); text holding a noncharacter; a VML pict
    that is not the bare horizontal-rule rect. Other properties and tracked deletions are not content."""
    for child in element.iterchildren():
        if not isinstance(child.tag, str):
            continue
        name = _name(child)
        if name == "tblPr" and any(re.search(r"\d", item.get(_W + "val") or "")
                                   for item in child.iterchildren(_W + "tblCaption", _W + "tblDescription")):
            return "refused element: table alt text holds a digit"  # D4-03, as a picture's alt text
        if name == "t" and NONCHARACTER.search(child.text or ""):
            return "refused element: w:t holds a noncharacter (U+FDD0-U+FDEF), which the inventory reserves for its marks"
        if name in SILENT or name == "sectPr" or name.endswith(("RangeStart", "RangeEnd")):
            continue
        if name == "drawing":
            refused = _refused_drawing(child)
        elif name == "pict":
            refused = None if _is_rule(child) else "refused element: w:pict (a VML shape or text box)"
        elif name in READ:
            refused = refused_element(child)
        else:
            refused = f"refused element: {_label(child)}"
        if refused:
            return refused
    return None


def _refused_drawing(drawing) -> str | None:
    frames = [child for child in drawing.iterchildren() if isinstance(child.tag, str)]
    if not frames or any(frame.tag not in (_WP + "inline", _WP + "anchor") for frame in frames):
        return "refused element: w:drawing (not an inline or anchored picture)"
    data = list(drawing.iter(_A + "graphicData"))
    if not data or any(item.get("uri") != PICTURE_URI for item in data):
        return "refused element: w:drawing (a chart, diagram, shape or other graphic, not a picture)"
    inside = [element for element in drawing.iter() if element is not drawing and isinstance(element.tag, str)]
    if any(element.tag.startswith(_W) or element.tag == _A + "t" for element in inside):
        return "refused element: w:drawing (text inside a drawing)"
    for properties in drawing.iter(_WP + "docPr", _PIC + "cNvPr"):
        if any(re.search(r"\d", properties.get(attribute) or "") for attribute in ("descr", "title")):
            return "refused element: picture alt text holds a digit"
    return None


def _is_rule(pict) -> bool:
    """The one VML form read: a pict holding only a v:rect without children (a horizontal rule)."""
    children = [child for child in pict.iterchildren() if isinstance(child.tag, str)]
    return (len(children) == 1 and children[0].tag == _V + "rect"
            and not any(isinstance(grandchild.tag, str) for grandchild in children[0].iterchildren()))


def heading_levels(document) -> dict[str, int]:
    """Per paragraph style id, its level when the style is named "heading 1" to "heading 4"."""
    levels = {}
    for style in document.styles.element.iterchildren(_W + "style"):
        name = style.find(_W + "name")
        found = re.fullmatch(r"heading ([1-4])", (name.get(_W + "val") or "").strip().lower()) if name is not None else None
        if found and style.get(_W + "type") == "paragraph":
            levels[style.get(_W + "styleId")] = int(found.group(1))
    return levels


def _nearest(element, name: str):
    return next((above for above in element.iterancestors() if _name(above) == name), None)


def _same(element, items) -> int:
    found = [index for index, item in enumerate(items) if item is element]
    if len(found) != 1:
        raise FidelityError("a table, row or cell the inventory cannot place")
    return found[0]


def statement_figure_spans(entry: dict, source: Source) -> list[tuple[int, int]]:
    """The figure slots of a bound statement in its anchored paragraph, as (start, end) in the inventory's reading of it
    (OPAQUE removed)."""
    paragraph = source.located_paragraphs[entry["location"]["paragraph"]]
    text = visible_text(paragraph, styles=source.styles)
    statement = [resolve_slot(item, entry, source.entries) for item in entry["statement"]]
    pattern = statement_pattern(statement)
    spans = []
    for found in re.finditer(_whole_term(statement[0]), text, re.IGNORECASE):
        matched = pattern.match(text, found.start())
        if matched is not None:
            spans += [(matched.start(group) - text.count(OPAQUE, 0, matched.start(group)),
                       matched.end(group) - text.count(OPAQUE, 0, matched.end(group))) for group in range(1, len(matched.groups()) + 1)]
    return spans


def status_marks(register: dict, sources: dict) -> dict[str, dict]:
    """PD-101, per registered DOCX: the cells and statement figure slots whose token is "registered_match" (only while the
    entry matches) and the numeric candidates' cells ("known_mismatch_candidate"). Elements are held, so their ids stay
    theirs while the marks live."""
    marks = {}
    for name, source in sources.items():
        cells, spans = {}, {}
        for entry in source.entries.values():
            try:
                matched = check_entry(entry, source)["match"]
            except MovedLocation:
                matched = False
            if not matched:
                continue
            if entry["kind"] == "number":
                cell = number_tc(entry, source)
                cells[id(cell)] = (cell, "registered_match")
            elif entry["kind"] == "bound_statement":
                paragraph = source.located_paragraphs[entry["location"]["paragraph"]]
                spans.setdefault(id(paragraph), (paragraph, []))[1].extend(statement_figure_spans(entry, source))
        for candidate in register["candidates"]:
            if candidate["docx"] == name and candidate["kind"] == "number":
                for cell in candidate_tcs(candidate, source):
                    cells.setdefault(id(cell), (cell, "known_mismatch_candidate"))
        marks[name] = {"cells": cells, "spans": spans}
    return marks


def _token_status(start: int, end: int, value: str, text: str, paragraph, cell, marks: dict | None, styles: dict) -> str:
    if marks is None:
        return "unverified"
    if cell is not None and id(cell) in marks["cells"]:
        held, status = marks["cells"][id(cell)]
        if held is cell and (status != "registered_match" or inventory_text(cell, styles).strip() == value):
            return status
    held = marks["spans"].get(id(paragraph))
    if held is not None and held[0] is paragraph:
        # A figure slot exactly; a footnote number glued after the statement's full stop ("0.40.1") is ignored.
        if any(start == slot_start and (end == slot_end or re.fullmatch(r"\.[0-9]+", text[slot_end:end]))
               for slot_start, slot_end in held[1]):
            return "registered_match"
    return "unverified"


def read_inventory_document(document, styles: dict, marks: dict | None) -> tuple[list[dict], dict[str, int]]:
    """The listed tokens of one DOCX in document order, each with its identity (kind, heading-trail hash, context hash,
    occurrence), form, value and derived status; and its out-of-scope counts. Each w:p is read once: a body paragraph or
    one inside a content control is "body", one in a table cell (of any depth) "cell". Text in a paragraph nested in
    another paragraph (a text box) is never read here; refused_element stops the gate before that."""
    levels = heading_levels(document)
    trail: dict[int, str] = {}
    tables: dict[int, tuple] = {}
    tokens: list[dict] = []
    counts = dict.fromkeys(("bare_integers", "number_words", "fractions", "superscript_digit_runs", "superscript_digit_characters",
                            "list_numbered_paragraphs"), 0)
    for paragraph in document.element.body.iter(_W + "p"):
        if _inside(paragraph, "p"):
            continue
        text, flags = inventory_reading(paragraph, styles)
        cell = _nearest(paragraph, "tc")
        level = levels.get(_style(paragraph, "pPr", "pStyle"))
        if cell is None and level is not None:
            trail = {key: value for key, value in trail.items() if key < level}
            trail[level] = masked(text, flags)
        found = listed_tokens(text, flags)
        spans = [(start, end) for start, end, _, _ in found]
        counts["bare_integers"] += sum(1 for run in re.finditer(r"[0-9]+", text)
                                       if not any(start <= run.start() and run.end() <= end for start, end in spans))
        counts["number_words"] += len(NUMBER_WORDS.findall(text))
        counts["fractions"] += len(FRACTIONS.findall(text))
        counts["superscript_digit_characters"] += len(SUPERSCRIPT_DIGITS.findall(text))
        counts["superscript_digit_runs"] += sum(
            1 for run in paragraph.iter(_W + "r") if not _inside(run, "del") and not _inside(run, "moveFrom")
            and (align := run.find(f"{_W}rPr/{_W}vertAlign")) is not None and align.get(_W + "val") == "superscript"
            and re.search(r"[0-9]", "".join(t.text or "" for t in run.iter(_W + "t"))))
        counts["list_numbered_paragraphs"] += paragraph.find(f"{_W}pPr/{_W}numPr") is not None
        if not found:
            continue
        kind = "body" if cell is None else "cell"
        context = (_digest(["body", masked(text, flags)]) if cell is None
                   else _digest(["cell", *_cell_context(cell, paragraph, styles, tables), masked(text, flags)]))
        trail_hash = _digest(sorted(trail.items()))
        for occurrence, (start, end, value, form) in enumerate(found):
            tokens.append({"id": token_id(kind, trail_hash, context, occurrence), "kind": kind, "trail": trail_hash,
                           "context": context, "occurrence": occurrence, "form": form, "value": value,
                           "status": _token_status(start, end, value, text, paragraph, cell, marks, styles)})
    return tokens, counts


def _cell_context(cell, paragraph, styles: dict, tables: dict) -> list:
    """A cell token's context: its table's header row, its row's key cell, its column's label, the cell's text and the
    paragraph's place in it, and the nearest non-empty paragraphs before and after the table (all masked)."""
    table = _nearest(cell, "tbl")
    if id(table) not in tables:
        rows = list(_visible_children(table, {"tr"}))
        header = [masked_reading(tc, styles) for tc in _visible_children(rows[0], {"tc"})] if rows else []
        container = next(above for above in table.iterancestors() if _name(above) in ("body", "tc"))
        blocks = list(_visible_children(container, {"p", "tbl"}))
        index = _same(table, blocks)
        neighbours = []
        for side in (reversed(blocks[:index]), blocks[index + 1:]):
            neighbours.append(next((text for block in side if _name(block) == "p" and (text := masked_reading(block, styles))), ""))
        tables[id(table)] = (table, header, *neighbours)
    _, header, before, after = tables[id(table)]
    cells = list(_visible_children(_nearest(cell, "tr"), {"tc"}))
    column = _same(cell, cells)
    in_cell = [item for item in cell.iter(_W + "p") if _nearest(item, "tc") is cell]
    return [header, masked_reading(cells[0], styles), header[column] if column < len(header) else None,
            masked_reading(cell, styles), _same(paragraph, in_cell), before, after]


def media_parts(document) -> dict[str, list[dict]]:
    """"pictures": the PNG part and sha256 of each picture the body displays, in document order (one row per picture, so a
    part shown twice has two rows; tracked deletions out); "unshown": each PNG part no displayed picture shows, by name, with
    its sha256. The two lists are kept apart, so a changed, added, removed or reordered image is drift although its figures
    are unread (D4-02), and so is a picture whose drawing is removed or deleted while its part stays (R75-03)."""
    parts = {str(part.partname): part for part in document.part.package.iter_parts() if part.content_type == "image/png"}
    shown = []
    for blip in document.element.body.iter(_A + "blip"):
        if _inside(blip, "del") or _inside(blip, "moveFrom"):
            continue
        target = document.part.related_parts.get(blip.get(_R + "embed") or "")
        if target is not None and str(target.partname) in parts:
            shown.append(str(target.partname))

    def rows(names) -> list[dict]:
        return [{"part": name, "sha256": hashlib.sha256(parts[name].blob).hexdigest()} for name in names]

    return {"pictures": rows(shown), "unshown": rows(sorted(parts.keys() - set(shown)))}


def _media_rows(document: dict) -> list[dict]:
    """Every image row of an inventory document, whatever its format version."""
    return [item for key in MEDIA_NAMES for item in document.get(key, [])]


def token_counts(documents: list[dict], candidates: list[dict]) -> dict:
    tokens = [token for document in documents for token in document["tokens"]]
    return {
        "documents": len(documents), "tokens": len(tokens),
        "by_status": {status: sum(token["status"] == status for token in tokens) for status in TOKEN_STATUSES},
        "by_form": {form: sum(token["form"] == form for token in tokens) for form in TOKEN_FORMS},
        "by_kind": {kind: sum(token["kind"] == kind for token in tokens) for kind in TOKEN_KINDS},
        "signed": sum(token["value"][0] in "-+\u2212" for token in tokens),
        "worded_percent": sum(token["form"] == "percent" and bool(re.search(r"[A-Za-z]", token["value"])) for token in tokens),
        "images": sum(len({item["part"] for item in _media_rows(document)}) for document in documents),  # PNG parts, not pictures
        # DI-105's candidates, counted apart: numeric cells (their tokens are known_mismatch_candidate) and text items
        # (outside every token count).
        "numeric_candidate_cells": sum(item["cells"] for item in candidates if item["kind"] == "number"),
        "text_candidates": sum(item["paragraphs"] for item in candidates if item["kind"] == "text"),
    }


INVENTORY_NOTE = (
    "Engineering record (Phase 11 slice 11-B, design E11, PD-100, PD-101): every in-scope numeric token of the 12 tracked "
    "DOCX in document order, by identity, form, value and derived status; each displayed picture's PNG part and sha256 in "
    "document order, and apart from them each PNG part no picture displays. It holds hashes, values and ordinals only, "
    "never DOCX text. registered_match means equal to the registered "
    "source value; no primary page was checked by this tool. Nearly every token is unverified: Q-11 is open (DI-105, "
    "DI-179), so AC-11-3 stays pending.")
INVENTORY_DEFINITIONS = {
    "registered_match": "the token is exactly the cell of a register number entry, or exactly a figure slot of a bound "
                        "statement, and that entry matches; equals the registered value; no primary page was checked by this tool",
    "known_mismatch_candidate": "a token in a cell of a DI-105 numeric candidate (located and counted, never valued)",
    "unverified": "every other token, a registered one whose entry does not match included",
    "identity": "kind (body or cell), heading-trail hash (Heading 1-4 text above, masked), context hash (the paragraph; for "
                "a cell also its table's header row, the row's key cell, the column label, the cell's text, the paragraph's "
                "place in the cell and the nearest non-empty paragraphs before and after the table; masked: listed tokens "
                "as #, each struck or hidden stretch marked) and occurrence in the paragraph; id is the first 16 hex of the "
                "sha256 of the four",
    "token": "PD-100: an optional sign (-, + or U+2212), a number with or without a leading zero, with optional thousands "
             "separators and dotted parts or a decimal exponent, an optional percent expression; listed with a dot, a "
             "thousands separator, an exponent or a percent expression. A dot directly after a word character, a dot, a "
             "closing bracket, %, a closing quote, a closing $ or an inline drawing is a full stop: the digits after it are a "
             "bare integer. A raised or lowered run (superscript or subscript) is a token boundary. Out (counted in the "
             "report's inventory block): bare integers, number words, fractions, superscript digits and the digits of a raised "
             "or lowered run, list numbers, images",
    "pictures": "each picture the body displays (tracked deletions out), in document order: its PNG part and that part's "
                "sha256, one row per picture, so a part displayed twice has two rows",
    "unshown": "each PNG part of the DOCX that no displayed picture shows, by part name, with its sha256; kept apart from "
               "the pictures, so removing or deleting a picture's drawing while its part stays is drift (R75-03)",
}


def compute_inventory(*, root: Path = REPO_ROOT, register_path: Path = DEFAULT_REGISTER, docx_paths: dict[str, Path] | None = None) -> dict:
    """The inventory (without its changes). A part or body element outside the allow-list, a DOCX count other than 12 or
    a register fault is exit 2. docx_paths maps a tracked DOCX name to a file to read instead (a test's edited copy)."""
    import docx

    register = json.loads(Path(register_path).read_text(encoding="utf-8"))
    check_register(register)
    listed = tracked_docx(root)
    if len(listed) != DOCX_COUNT:
        raise FidelityError(f"expected {DOCX_COUNT} tracked DOCX, found {len(listed)}")
    paths = {relative: Path((docx_paths or {}).get(relative, root / relative)) for relative in listed}
    named = register_docx(register, listed)
    opened = {name: docx.Document(str(paths[name])) for name in named}
    for relative in listed:
        document = opened.get(relative)
        refused = (refused_part(document) or refused_element(document.element.body)) if document is not None else unregistered_reading(paths[relative])[0]
        if refused:
            raise FidelityError(f"{relative}: {refused}")
    sources = {name: Source(opened[name], register, name) for name in named}
    marks = status_marks(register, sources)
    documents = []
    for relative in listed:
        if relative in sources:
            tokens, _ = read_inventory_document(opened[relative], sources[relative].styles, marks[relative])
            media = media_parts(opened[relative])
        else:
            _, tokens, _, media = unregistered_reading(paths[relative])
        documents.append({"path": relative, "tokens": copy.deepcopy(tokens), **copy.deepcopy(media)})
    return {"record": INVENTORY_RECORD, "format_version": INVENTORY_FORMAT_VERSION, "note": INVENTORY_NOTE,
            "definitions": INVENTORY_DEFINITIONS, "not_drift": list(NOT_DRIFT),
            "counts": token_counts(documents, resolve_candidates(register, sources)), "documents": documents}


def register_docx(register: dict, listed: list[str]) -> list[str]:
    """The DOCX the register names, in register order; one that is not tracked is exit 2."""
    named = []
    for item in (*register["entries"], *register["tables"], *register["paragraphs"], *register["candidates"]):
        name = item.get("docx")
        if name not in listed:
            raise FidelityError(f"register DOCX {name} is not tracked")
        if name not in named:
            named.append(name)
    return named


_UNREGISTERED: dict[str, tuple] = {}


def unregistered_reading(path: Path) -> tuple:
    """(refusal or None, tokens, out-of-scope counts, media) of a DOCX the register names nowhere (all its tokens are
    unverified, whatever the register says), kept per sha256 of its bytes for the process. Callers copy before changing."""
    import docx

    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if digest not in _UNREGISTERED:
        document = docx.Document(str(path))
        refused = refused_part(document) or refused_element(document.element.body)
        _UNREGISTERED[digest] = (refused, *read_inventory_document(document, style_marks(document), None), media_parts(document))
    return _UNREGISTERED[digest]


def _no_duplicate_keys(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def load_inventory(text: str, where: str) -> dict:
    """A committed inventory, shape-checked; anything else is exit 2 ("malformed inventory")."""
    try:
        value = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except ValueError:
        raise FidelityError(f"malformed inventory {where}") from None
    problem = _inventory_problem(value)
    if problem:
        raise FidelityError(f"malformed inventory {where}: {problem}")
    return value


def _inventory_problem(value) -> str | None:
    version = value.get("format_version") if isinstance(value, dict) else None
    if not isinstance(value, dict) or value.get("record") != INVENTORY_RECORD or type(version) is not int or version not in MEDIA_LISTS:
        return "not a numeric inventory v1 or v2"
    if not isinstance(value.get("documents"), list) or not isinstance(value.get("changes"), list) or not value["changes"]:
        return "documents and a non-empty changes list are required"
    lists = MEDIA_LISTS[version]
    for document in value["documents"]:
        if not isinstance(document, dict) or set(document) != {"path", "tokens", *lists} or not isinstance(document["path"], str):
            return f"a document needs exactly path, tokens and {' and '.join(lists)}"
        if not all(isinstance(document[key], list) for key in ("tokens", *lists)):
            return f"tokens and {' and '.join(lists)} are lists"
        for token in document["tokens"]:
            if not isinstance(token, dict) or set(token) != TOKEN_KEYS:
                return "a token has exactly id, kind, trail, context, occurrence, form, value and status"
            if (token["kind"] not in TOKEN_KINDS or token["form"] not in TOKEN_FORMS or token["status"] not in TOKEN_STATUSES
                    or type(token["occurrence"]) is not int or not isinstance(token["value"], str)
                    or not all(isinstance(token[key], str) and re.fullmatch(r"[0-9a-f]{32}", token[key]) for key in ("trail", "context"))
                    or token["id"] != token_id(token["kind"], token["trail"], token["context"], token["occurrence"])):
                return "a token's kind, form, status, hashes or id is not one the checker writes"
        rows = _media_rows(document)
        for item in rows:
            if not isinstance(item, dict) or set(item) != {"part", "sha256"} or not isinstance(item["part"], str) \
                    or not re.fullmatch(r"[0-9a-f]{64}", str(item["sha256"])):
                return "an image row has exactly part and sha256"
        if len({(item["part"], item["sha256"]) for item in rows}) != len({item["part"] for item in rows}):
            return "a PNG part has one sha256"
        if version >= 2:
            unshown = [item["part"] for item in document["unshown"]]
            if unshown != sorted(set(unshown)) or set(unshown) & {item["part"] for item in document["pictures"]}:
                return "the unshown parts are unique, in name order, and none is a displayed picture's part"
    # Addendum E2: documents are paired by path (D4-07), so a path listed twice would let one copy stand in for the other.
    paths = [document["path"] for document in value["documents"]]
    if len(paths) != len(set(paths)):
        return "a document path appears more than once"
    if not isinstance(value.get("counts"), dict) or value["counts"].get("documents") != len(paths):
        return "counts.documents is not the number of document blocks"
    for change in value["changes"]:
        if not isinstance(change, dict) or not AUTHORITY.fullmatch(str(change.get("authority", ""))):
            return "every change names an authority id"
        if set(change) == {"authority", "created"} and type(change["created"]) is int:
            continue
        if set(change) - {"recorded"} != {"authority", "identities"} or not isinstance(change["identities"], list) \
                or not change["identities"] or not all(isinstance(name, str) for name in change["identities"]) \
                or ("recorded" in change and not RECORDED.fullmatch(str(change["recorded"]))):
            return "a change holds an authority, the identities it changed and optionally the date it was recorded, or the created count"
    if any("created" in change for change in value["changes"][1:]):
        return "only the first change creates the inventory"
    return None


def _token_key(token: dict) -> tuple:
    return tuple(token[key] for key in sorted(TOKEN_KEYS))


def inventory_differences(old: dict, new: dict) -> list[str]:
    """What differs between two inventories, as identities only, with the documents paired by path (D4-07): "document:<path>"
    for a DOCX on one side only (a rename or move names both paths), "documents" when the DOCX both sides hold are in
    another order (addendum E2; a path listed twice is a malformed inventory, refused before this), then per DOCX both sides hold, in
    the new order,
    "<path>:<token id>" for each token the ordered comparison does not pair equal (so a swap, move, addition, deletion or
    changed value, form or status), then "<path>:picture:<part>" for each displayed picture and "<path>:unshown:<part>" for
    each PNG part no picture displays that its own list's ordered comparison does not pair equal (changed, added, removed,
    reordered, or moved between the two lists: a drawing removed or deleted while its part stays names both; R75-03), and
    "<path>:media:<part>" for a row of a v1 inventory's single list, then "field:<name>" for another definition or count.
    Never a value or DOCX text."""
    import difflib

    fields = [f"field:{key}" for key in sorted((old.keys() | new.keys()) - {"changes", "documents"}) if old.get(key) != new.get(key)]
    before_paths = {document["path"]: document for document in old["documents"]}
    after_paths = {document["path"]: document for document in new["documents"]}
    names = [f"document:{path}" for path in sorted(before_paths.keys() ^ after_paths.keys())]
    if [path for path in before_paths if path in after_paths] != [path for path in after_paths if path in before_paths]:
        names.append("documents")

    def unpaired(before: list, after: list, key) -> list:
        found = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [key(item) for item in before], [key(item) for item in after],
                                                           autojunk=False).get_opcodes():
            if tag != "equal":
                found += [*before[i1:i2], *after[j1:j2]]
        return found

    for path in (document["path"] for document in new["documents"] if document["path"] in before_paths):
        before, after = before_paths[path], after_paths[path]
        names += [f"{path}:{token['id']}" for token in unpaired(before["tokens"], after["tokens"], _token_key)]
        for key, label in MEDIA_NAMES.items():
            names += [f"{path}:{label}:{item['part']}"
                      for item in unpaired(before.get(key, []), after.get(key, []), lambda item: (item["part"], item["sha256"]))]
    return list(dict.fromkeys([*names, *fields]))


def base_inventory(ref: str, path: Path, git_root: Path = REPO_ROOT) -> dict | None:
    """The inventory as the base tree holds it, or None when the base has none. An unknown ref, an unreadable git object
    or a malformed base inventory is exit 2."""
    if not ref or ref.startswith("-"):
        raise FidelityError(f"unknown ref {ref!r}")
    try:
        relative = Path(path).resolve().relative_to(Path(git_root).resolve()).as_posix()
    except ValueError:
        raise FidelityError("the inventory must lie inside the repository to be compared with a base") from None

    def git(*args: str):
        return subprocess.run(["git", *args], cwd=git_root, capture_output=True, timeout=60)

    if git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
        raise FidelityError(f"unknown ref {ref!r}")
    if git("cat-file", "-e", f"{ref}:{relative}").returncode != 0:
        return None
    # Addendum E3: cat-file takes an object name only; `git show` let Git for Windows lstat it as a working-tree path
    # first, which failed ("Filename too long") under a long repository path right after cat-file -e succeeded.
    shown = git("cat-file", "blob", f"{ref}:{relative}")
    if shown.returncode != 0:
        raise FidelityError(f"unreadable git object {ref}:{relative}")
    try:
        text = shown.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise FidelityError(f"malformed inventory at {ref}") from None
    return load_inventory(text, f"at {ref}")


def _named(names: list[str], limit: int = 12) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


# The append-only findings' hint (D4-01): CI compares a pull request with its base commit and a push to main with the commit
# before it, but any other push with main's tip, which may hold inventory changes the branch has not merged yet.
BEHIND = " (on a branch push the base is main's tip: if the branch is behind main, merge main first)"


def inventory_gate(fresh: dict, path: Path, base_ref: str | None, git_root: Path = REPO_ROOT) -> tuple[int, str]:
    """--require-inventory-current. Exit 8 when the committed inventory differs from a fresh run (identities named), when
    an earlier changes entry was edited or removed, when an identity changed since the base without a later changes
    entry naming it, or when the base holds an inventory and head does not. Exit 2 (FidelityError) for an unknown ref, an
    unreadable git object, a malformed inventory or base, or a missing inventory with no base copy."""
    base = base_inventory(base_ref, path, git_root) if base_ref is not None else None
    if not Path(path).is_file():
        if base is not None:
            return EXIT_INVENTORY, f"numeric inventory: present at {base_ref} and absent at head"
        raise FidelityError(f"no numeric inventory at {path}")
    committed = load_inventory(Path(path).read_text(encoding="utf-8"), str(path))
    names = inventory_differences(committed, fresh)
    if names:
        return EXIT_INVENTORY, (f"numeric inventory: {len(names)} identities differ from a fresh run: {_named(names)} "
                                "(after review, record the change with --write-inventory --authority <decision id>)")
    if base_ref is None:
        appended = "no --base-ref: append-only not checked"
    elif base is None:
        appended = f"no base inventory at {base_ref}: append-only not checked"
    else:
        earlier = base["changes"]
        if committed["changes"][:len(earlier)] != earlier:
            return EXIT_INVENTORY, f"numeric inventory: an earlier changes entry was edited or removed since {base_ref}{BEHIND}"
        recorded = {name for change in committed["changes"][len(earlier):] for name in change.get("identities", [])}
        unrecorded = [name for name in inventory_differences(base, committed) if name not in recorded]
        if unrecorded:
            return EXIT_INVENTORY, (f"numeric inventory: {len(unrecorded)} identities changed since {base_ref} without a changes "
                                    f"entry naming them: {_named(unrecorded)}{BEHIND}")
        appended = f"append-only against {base_ref}: {len(committed['changes']) - len(earlier)} new changes entries"
    counts = fresh["counts"]
    pictures = sum(len(document["pictures"]) for document in fresh["documents"])
    unshown = sum(len(document["unshown"]) for document in fresh["documents"])
    return EXIT_OK, (f"numeric inventory is current: {counts['tokens']} tokens over {counts['documents']} DOCX ("
                     + ", ".join(f"{status} {count}" for status, count in counts["by_status"].items())
                     + f"); text candidates {counts['text_candidates']} (not counted as tokens); {counts['images']} images hashed "
                     + f"({pictures} displayed pictures in document order, {unshown} PNG parts no picture displays); "
                     + appended)


def write_inventory(fresh: dict, path: Path, authority: str | None) -> tuple[int, str]:
    """--write-inventory: the fresh inventory with the committed changes and one appended entry naming the authority, the
    identities that differ and the UTC date it was recorded (the first write records "created"). Nothing is written when
    nothing differs."""
    if not AUTHORITY.fullmatch(authority or ""):
        raise FidelityError("--write-inventory needs --authority <decision id> (for example P2-12-D-16 or PD-100)")
    path = Path(path)
    if path.exists():
        existing = load_inventory(path.read_text(encoding="utf-8"), str(path))
        names = inventory_differences(existing, fresh)
        if not names:
            return EXIT_OK, "numeric inventory unchanged: nothing appended"
        changes = [*existing["changes"], {"authority": authority, "identities": names,
                                          "recorded": datetime.now(UTC).date().isoformat()}]
    else:
        changes = [{"authority": authority, "created": fresh["counts"]["tokens"]}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(inventory_json({**fresh, "changes": changes}), encoding="utf-8", newline="\n")
    return EXIT_OK, f"wrote {path.name}: {fresh['counts']['tokens']} tokens; changes entry {len(changes)} by {authority}"


def inventory_json(value: dict) -> str:
    """The inventory as written: one token, image or change per line, so a reviewed diff shows each identity once."""
    def one(item) -> str:
        return json.dumps(item, ensure_ascii=False, separators=(", ", ": "))

    def rows(items: list, indent: str) -> str:
        return "[]" if not items else "[\n" + ",\n".join(indent + " " + one(item) for item in items) + "\n" + indent + "]"

    fields = []
    for key, item in value.items():
        if key == "documents":
            documents = [f'  {{"path": {one(document["path"])},\n   "tokens": {rows(document["tokens"], "   ")}'
                         + "".join(f',\n   {one(name)}: {rows(document[name], "   ")}' for name in MEDIA_NAMES if name in document)
                         + "}" for document in item]
            fields.append(' "documents": [\n' + ",\n".join(documents) + "\n ]")
        elif key == "changes":
            fields.append(f' "changes": {rows(item, " ")}')
        else:
            fields.append(f" {one(key)}: " + json.dumps(item, indent=1, ensure_ascii=False).replace("\n", "\n "))
    return "{\n" + ",\n".join(fields) + "\n}\n"


def inventory_summary(register: dict, sources: dict, listed: list[str], paths: dict[str, Path]) -> dict:
    """The report's inventory block: every count (statuses, forms, kinds, candidates apart, images and the out-of-scope
    counts). It reads like the inventory without its allow-list (refused content is the inventory gate's exit 2), so it
    never stops the register checks."""
    marks = status_marks(register, sources)
    documents, outside = [], {}
    for relative in listed:
        if relative in sources:
            document = sources[relative].document
            tokens, counts = read_inventory_document(document, sources[relative].styles, marks[relative])
            media = media_parts(document)
        else:
            _, tokens, counts, media = unregistered_reading(paths[relative])
        documents.append({"path": relative, "tokens": tokens, **media})
        for key, count in counts.items():
            outside[key] = outside.get(key, 0) + count
    summary = token_counts(documents, resolve_candidates(register, sources))
    return {**summary, "out_of_scope": {**outside, "images": summary["images"]}}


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
    inventory = inventory_summary(register, sources, listed, {relative: Path(overrides.get(relative, root / relative)) for relative in listed})
    mismatches = sum(not check["match"] for check in (*entries, *blocks))
    return {
        "report": "qcai-source-fidelity-report", "format_version": REPORT_FORMAT_VERSION,
        "register_sha256": canonical_sha256(register), "docx": hashes, "entries": entries, "blocks": blocks,
        "candidates": candidates, "inventory": inventory, "mismatches": mismatches,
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
    mode.add_argument("--require-inventory-current", action="store_true")
    mode.add_argument("--write-inventory", action="store_true")
    parser.add_argument("--register", type=Path, default=DEFAULT_REGISTER)
    parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    parser.add_argument("--base-ref")
    parser.add_argument("--authority")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    if args.base_ref is not None and not args.require_inventory_current:
        print("source fidelity: --base-ref is accepted only with --require-inventory-current", file=sys.stderr)
        return EXIT_USAGE
    if (args.authority is not None) != args.write_inventory:
        print("source fidelity: --authority is required with --write-inventory and accepted only there", file=sys.stderr)
        return EXIT_USAGE
    from docx.opc.exceptions import PackageNotFoundError
    from lxml.etree import LxmlError

    try:
        return _run(args)
    except FidelityError as exc:
        print(f"source fidelity: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError, subprocess.SubprocessError,
            zipfile.BadZipFile, PackageNotFoundError, LxmlError) as exc:
        # D4-05: any other fault reading the register, the inventory, a report, a DOCX (a bad zip or package, XML that does
        # not parse) or git is exit 2 too, never the "differs" exit 1 of --check; one line, the exception's class and the
        # first line of its message. AttributeError is a register item that is not an object; ArithmeticError (decimal's
        # InvalidOperation) is the backstop behind check_register's source-value rule (addendum E1).
        detail = (str(exc).strip().splitlines() or [""])[0][:200]
        print(f"source fidelity: {type(exc).__name__}" + (f": {detail}" if detail else ""), file=sys.stderr)
        return EXIT_USAGE


def _run(args) -> int:
    if args.require_inventory_current or args.write_inventory:
        fresh = compute_inventory(register_path=args.register)
        if args.write_inventory:
            code, line = write_inventory(fresh, args.inventory, args.authority)
        else:
            code, line = inventory_gate(fresh, args.inventory, args.base_ref)
        print(line, file=sys.stdout if code == EXIT_OK else sys.stderr)
        return code
    fresh = compute(register_path=args.register)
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
    # The registered entries only: "zero DOCX mismatches" over the 12 DOCX is not established (Q-11; DI-105, DI-179).
    print(f"source fidelity: 0 mismatches among the registered entries; AC-11-3 {fresh['ac_11_3']} "
          f"({len(fresh['ac_11_3_open'])} open)")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
