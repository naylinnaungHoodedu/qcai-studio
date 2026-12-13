"""Phase 11 slice 11-B: register v2 with label and anchor locations (C6), and the numeric inventory gate (C7).

Design E11 (task 3, AC-11-3; PD-99..PD-101). What these tests prove: register v2 finds its tables by their whole header and
key cells and its paragraphs by a unique anchor, so an insertion or a move elsewhere is not a moved location; a relabelled,
added, removed, hidden or duplicated row, column, table or anchor is exit 2; a changed registered value is exit 7; DI-105's
two candidates are located and counted, never valued. What they cannot prove: that any figure outside the register is
right (Q-11), nor that "zero DOCX mismatches" holds over the 12 DOCX. No test says AC-11-3 passed; the report keeps
"ac_11_3": "pending".
"""

from __future__ import annotations

import collections
import copy
from datetime import UTC, datetime
import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
DOCX = "Quantum Computing AI Research Synthesis 2026.docx"
OTHER_DOCX = "Analyzing Quantum Computing and AI Paper 2025.docx"
REGISTER_V1 = REPO_ROOT / "docs" / "evaluation" / "phase7" / "source_fidelity_register.json"
REPORT_V1 = REPO_ROOT / "docs" / "evaluation" / "phase7" / "source_fidelity_report_v1.json"
# Register v1 and its report as main 1ca74df4 holds them (LF): dated records, never computed again (SC-11B-20).
REGISTER_V1_SHA256 = "4ceb8f8466690c0033e48cc64532eb4dfe707daf5ca66fcd97985f6b211f8c6d"
REPORT_V1_SHA256 = "e81c43ab2032c3720ee8af52ac4fea16e2ecca67cac65fe3d46b32d0fe2c6e09"


def _fidelity():
    spec = importlib.util.spec_from_file_location("phase11_check_source_fidelity", REPO_ROOT / "scripts" / "check_source_fidelity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fidelity():
    return _fidelity()


def _register(fidelity) -> dict:
    return json.loads(fidelity.DEFAULT_REGISTER.read_text(encoding="utf-8"))


def _write(tmp_path: Path, value: dict) -> Path:
    path = tmp_path / f"register-{hashlib.sha256(json.dumps(value).encode()).hexdigest()[:8]}.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _document():
    import docx

    return docx.Document(str(REPO_ROOT / DOCX))


def _report(fidelity, tmp_path: Path, document, **kwargs) -> dict:
    copy_path = tmp_path / f"edited-{len(list(tmp_path.glob('edited-*.docx')))}.docx"
    document.save(str(copy_path))
    return fidelity.compute(docx_paths={DOCX: copy_path}, **kwargs)


def _failing(report: dict) -> set[str]:
    return {entry["id"] for entry in report["entries"] if not entry["match"]}


def _xml(body: str):
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    return parse_xml(body.replace(">", f" {nsdecls('w')}>", 1))


# ============================================================================================ C6: register v2


def test_register_v2_locates_by_label_and_anchor_never_by_index(fidelity):
    register = _register(fidelity)
    assert register["format_version"] == 2 and fidelity.DEFAULT_REGISTER == REPO_ROOT / "docs" / "evaluation" / "phase11" / "source_fidelity_register_v2.json"
    assert {table["id"] for table in register["tables"]} == {"quen-model-variants", "gnn-explainers"}
    for entry in register["entries"]:
        assert set(entry["location"]) in ({"table", "key"}, {"paragraph"}) and "seen_at" in entry
        assert not any(isinstance(value, int) for value in entry["location"].values())
    report = fidelity.compute()
    assert report["mismatches"] == 0 and report["format_version"] == 3 and report["ac_11_3"] == "pending"
    assert len(register["entries"]) == 8 and len(report["entries"]) == 8


def test_an_inserted_paragraph_or_table_away_from_registered_blocks_changes_nothing(fidelity, tmp_path):
    document = _document()
    first = document.paragraphs[0]._p
    first.addprevious(_xml("<w:p><w:r><w:t>An inserted paragraph with 0.828 and 1.143.</w:t></w:r></w:p>"))
    assert _report(fidelity, tmp_path, document)["mismatches"] == 0
    document = _document()
    table = copy.deepcopy(document.tables[0]._tbl)
    document.paragraphs[10]._p.addprevious(table)
    assert _report(fidelity, tmp_path, document)["mismatches"] == 0


def test_both_tables_moved_are_still_located_and_their_new_context_is_reported(fidelity, tmp_path):
    # SC-11B-23: block pins are keyed by register id and role, so a moved table is found (no exit 2) and every entry still
    # matches; its new neighbours differ from the pinned ones, a context change that needs a deliberate re-approval.
    document = _document()
    body = document.element.body
    last = body[-1]  # sectPr
    for index in (6, 4):
        table = document.tables[index]._tbl
        last.addprevious(table)
    report = _report(fidelity, tmp_path, document)
    assert all(entry["match"] for entry in report["entries"])
    changed = {block["block"] for block in report["blocks"] if not block["match"]}
    assert changed and "table:quen-model-variants" not in changed and "table:gnn-explainers" not in changed
    assert all(key.endswith((":before", ":after")) for key in changed)


@pytest.mark.parametrize(("name", "edit"), [
    ("relabelled column", lambda d: setattr(d.tables[4].rows[0].cells[4], "text", "External Sensitivity")),
    ("repeated column label", lambda d: setattr(d.tables[4].rows[0].cells[6], "text", "External Sens.")),
    ("relabelled key cell of another row", lambda d: setattr(d.tables[6].rows[1].cells[0], "text", "GNNExplainer v2")),
    ("duplicate key row", lambda d: d.tables[4].rows[2]._tr.addnext(copy.deepcopy(d.tables[4].rows[2]._tr))),
    ("duplicate table in the same DOCX", lambda d: d.tables[4]._tbl.addnext(copy.deepcopy(d.tables[4]._tbl))),
    ("removed column", lambda d: [row._tr.remove(row._tr.findall(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tc")[6]) for row in d.tables[4].rows]),
])
def test_a_structural_change_to_a_registered_table_is_exit_2(fidelity, tmp_path, name, edit):
    document = _document()
    edit(document)
    with pytest.raises(fidelity.FidelityError, match="register table not found"):
        _report(fidelity, tmp_path, document)


def test_an_equal_table_in_another_docx_is_not_counted(fidelity, tmp_path):
    import docx

    other = docx.Document(str(REPO_ROOT / OTHER_DOCX))
    other.paragraphs[3]._p.addnext(copy.deepcopy(_document().tables[4]._tbl))
    other_path = tmp_path / "other.docx"
    other.save(str(other_path))
    assert fidelity.compute(docx_paths={OTHER_DOCX: other_path})["mismatches"] == 0


def test_a_duplicate_anchor_is_exit_2(fidelity, tmp_path):
    for anchor in ("Its GEA, the Jaccard similarity", "Lausanne (internal) and ADAM (external)"):
        document = _document()
        document.paragraphs[80]._p.addnext(_xml(f"<w:p><w:r><w:t>{anchor} again.</w:t></w:r></w:p>"))
        with pytest.raises(fidelity.FidelityError, match="register anchor not unique"):
            _report(fidelity, tmp_path, document)


def test_swapped_quen_cells_and_a_changed_gea_are_exit_7(fidelity, tmp_path, monkeypatch):
    import docx

    document = _document()
    cells = document.tables[4].rows[2].cells
    cells[4].text, cells[5].text = "1.143", "0.828"
    assert {"quen-external-sensitivity", "quen-external-fp-rate"} <= _failing(_report(fidelity, tmp_path, document))
    monkeypatch.setattr(docx, "Document", lambda _: document)
    assert fidelity.main(["--require-zero"]) == fidelity.EXIT_MISMATCH
    monkeypatch.undo()
    document = _document()
    document.tables[6].rows[4].cells[5].text = "0.41"
    assert _failing(_report(fidelity, tmp_path, document)) == {"qgshap-ba2motif-gea", "gea-measured-values"}


def test_the_phrase_absent_with_the_value_missing_is_exit_7(fidelity, tmp_path):
    # E11: the GEA entry requires the value 0.40 in the anchored paragraph, not only the phrase's absence.
    document = _document()
    paragraph = next(p for p in document.paragraphs if "Its GEA" in p.text)
    text = "".join(run.text for run in paragraph.runs)
    assert text.count("was 0.40 on BA2-Motif") == 1 and "perfectly aligned" not in text
    paragraph.runs[0].text = text.replace("was 0.40 on BA2-Motif", "was high on BA2-Motif")
    for run in paragraph.runs[1:]:
        run.text = ""
    report = _report(fidelity, tmp_path, document)
    assert _failing(report) == {"gea-measured-values"}
    assert next(entry for entry in report["entries"] if entry["id"] == "gea-alignment-wording")["match"] is True


def test_the_column_is_the_labels_never_the_seen_at_position(fidelity, tmp_path):
    register = _register(fidelity)
    entry = next(e for e in register["entries"] if e["id"] == "quen-external-sensitivity")
    entry["column_label"] = "External FP Rate"  # seen_at still says column 4 (External Sens.)
    report = fidelity.compute(register_path=_write(tmp_path, register))
    assert next(e for e in report["entries"] if e["id"] == "quen-external-sensitivity")["docx_value"] == "1.143"


@pytest.mark.parametrize(("name", "change"), [
    ("numeric column that is not there", lambda r: r["candidates"][0]["locator"].update(column_label="No Such Column")),
    ("numeric candidate of an unknown table", lambda r: r["candidates"][0]["locator"].update(table="no-such-table")),
    ("text anchor in two paragraphs", lambda r: r["candidates"][1]["locator"].update(anchor="vastly outperforming")),
    ("text anchor in none", lambda r: r["candidates"][1]["locator"].update(anchor="no such words anywhere")),
    ("candidate without a DI reference", lambda r: r["candidates"][1].update(di="")),
])
def test_a_candidate_that_does_not_resolve_is_exit_2(fidelity, tmp_path, name, change):
    register = _register(fidelity)
    change(register)
    with pytest.raises(fidelity.FidelityError, match="candidate"):
        fidelity.compute(register_path=_write(tmp_path, register))


def test_the_candidates_are_counted_never_valued(fidelity):
    register = _register(fidelity)
    assert [(c["id"], c["di"], c["kind"]) for c in register["candidates"]] == [
        ("quen-external-dice", "DI-105", "number"), ("gnnexplainer-vastly-outperforming", "DI-105", "text")]
    assert not any(key in candidate for candidate in register["candidates"] for key in ("value", "source_value", "corrected"))
    assert fidelity.compute()["candidates"] == [
        {"id": "quen-external-dice", "kind": "number", "di": "DI-105", "cells": 2},
        {"id": "gnnexplainer-vastly-outperforming", "kind": "text", "di": "DI-105", "paragraphs": 1}]


def test_register_v1_is_refused_and_its_files_are_fixed_records(fidelity, tmp_path):
    assert fidelity.main(["--require-zero", "--register", str(REGISTER_V1)]) == fidelity.EXIT_USAGE
    with pytest.raises(fidelity.FidelityError, match="format_version 1 is a historical record"):
        fidelity.compute(register_path=REGISTER_V1)
    assert fidelity.main(["--check", str(REPORT_V1), "--register", str(REGISTER_V1)]) == fidelity.EXIT_USAGE
    assert hashlib.sha256(REGISTER_V1.read_bytes()).hexdigest() == REGISTER_V1_SHA256
    assert hashlib.sha256(REPORT_V1.read_bytes()).hexdigest() == REPORT_V1_SHA256
    assert _register(fidelity)["supersedes"]["sha256"] == REGISTER_V1_SHA256
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "source_fidelity_report_v1.json" not in ci and "phase7/source_fidelity_register.json" not in ci
    # An index location is v1's: a v2 register carrying one is refused.
    register = _register(fidelity)
    register["entries"][0]["location"]["column"] = 4
    with pytest.raises(fidelity.FidelityError, match="index location"):
        fidelity.compute(register_path=_write(tmp_path, register))


def test_the_committed_v2_report_is_current_and_ci_checks_it(fidelity, capsys):
    assert fidelity.main(["--check", str(fidelity.DEFAULT_REPORT)]) == fidelity.EXIT_OK
    assert "registered checks match; AC-11-3 pending" in capsys.readouterr().out
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert ("      - run: python scripts/check_source_fidelity.py --check docs/evaluation/phase11/source_fidelity_report_v2.json "
            "--register docs/evaluation/phase11/source_fidelity_register_v2.json\n") in ci


# ============================================================================================ C7: the numeric inventory
# PD-100 (token, identity, exit 8) and PD-101 (derived status, authority). What these tests prove: every in-scope token of
# the 12 DOCX is listed in order with an identity, and a change of its value, sign, unit, neighbour word, order, heading or
# table context, or of an image, is exit 8 until a reviewed --write-inventory records it; a part or element the inventory
# cannot read is exit 2. What they cannot prove: that any listed figure is right (Q-11; nearly all are "unverified"), nor
# that what NOT_DRIFT names is caught. No test says AC-11-3 passed.

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
INVENTORY = REPO_ROOT / "docs" / "evaluation" / "phase11" / "numeric_inventory_v1.json"
SYNTHESIS = 5  # the 2026 synthesis DOCX's index among the 12 tracked DOCX (sorted)


@pytest.fixture(scope="module")
def committed_inventory(fidelity):
    return fidelity.load_inventory(INVENTORY.read_text(encoding="utf-8"), "committed")


@pytest.fixture(scope="module")
def fresh(fidelity):
    """A fresh inventory of the unedited DOCX, computed by the code under test (so a mutation cannot hide behind the file)."""
    return fidelity.compute_inventory()


@pytest.fixture(scope="module")
def fresh_file(fidelity, fresh, tmp_path_factory):
    path = tmp_path_factory.mktemp("fresh") / "numeric_inventory_v1.json"
    fidelity.write_inventory(fresh, path, "PD-100")
    return path


def _inventory(fidelity, tmp_path: Path, document, name: str = DOCX) -> dict:
    path = tmp_path / f"inventory-{len(list(tmp_path.glob('inventory-*.docx')))}.docx"
    document.save(str(path))
    return fidelity.compute_inventory(docx_paths={name: path})


def _gate(fidelity, inventory: dict, path: Path = INVENTORY, base_ref: str | None = None, git_root: Path = REPO_ROOT):
    return fidelity.inventory_gate(inventory, path, base_ref, git_root)


def _replace(paragraph, old: str, new: str) -> None:
    run = next(run for run in paragraph.runs if old in run.text)
    run.text = run.text.replace(old, new, 1)


def _paragraph(text: str):
    return _xml(f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>')


def _values(inventory: dict, index: int = SYNTHESIS) -> list[str]:
    return [token["value"] for token in inventory["documents"][index]["tokens"]]


def _token(inventory: dict, value: str, index: int = SYNTHESIS) -> dict:
    found = [token for token in inventory["documents"][index]["tokens"] if token["value"] == value]
    assert len(found) == 1, (value, len(found))
    return found[0]


def test_the_committed_inventory_is_current_and_lists_577_tokens(fidelity, committed_inventory, capsys):
    fresh = fidelity.compute_inventory()
    assert {key: value for key, value in committed_inventory.items() if key != "changes"} == fresh
    # Created by PD-100 at 582. One regeneration, by PD-100 too, records the review fixes of b4ed56e's inventory together
    # (R75-01: a figure without a leading zero, scientific notation; D4-02: pictures in document order, a struck or hidden
    # stretch marked; D4-04: a raised or lowered run a token boundary; D4-07: documents paired by path): its identities are
    # every difference from b4ed56e's inventory, named by path (the recheck request lists them).
    changes = committed_inventory["changes"]
    assert changes[0] == {"authority": "PD-100", "created": 582} and len(changes) == 3 and set(changes[1]) == {"authority", "identities"}
    identities = changes[1]["identities"]
    assert changes[1]["authority"] == "PD-100" and len(identities) == 226 and len(set(identities)) == len(identities)
    assert hashlib.sha256(chr(10).join(identities).encode("utf-8")).hexdigest() == "265e106700dd5ad15f77977d30f12857b60867616bb9b20aaac4542ebdb4d801"
    assert identities[-4:] == ["field:counts", "field:definitions", "field:not_drift", "field:note"]
    paths = {document["path"] for document in fresh["documents"]}
    assert all(name.startswith("field:") or name.split(":", 1)[0] in paths for name in identities)
    # Then one regeneration by PD-101, dated, for format v2 (R75-03: the displayed pictures and the PNG parts no picture
    # displays kept apart): every v1 row named once as "media", every part once as a displayed "picture" (none is unshown
    # today), and the four fields the format changed; the counts do not change.
    v2 = changes[2]
    assert set(v2) == {"authority", "identities", "recorded"} and v2["authority"] == "PD-101" and v2["recorded"] == "2026-12-05"
    kinds = collections.Counter(name.split(":")[1] if not name.startswith("field:") else name for name in v2["identities"])
    assert kinds == {"media": 277, "picture": 277, "field:definitions": 1, "field:format_version": 1, "field:not_drift": 1, "field:note": 1}
    assert len(set(v2["identities"])) == len(v2["identities"]) == 558
    assert all(name.startswith("field:") or name.split(":", 1)[0] in paths for name in v2["identities"])
    counts = fresh["counts"]
    # Measured by the checker's own reader (P-3), never typed from the plan: 577 tokens, 4 dotted, 4 signed, 2 worded
    # percents, 23 thousands, 1 scientific; 10 registered (5 number cells and 5 statement slots), the 2 External Dice cells.
    # b4ed56e read 582: five integers with a full stop and a superscript note mark as decimals and eight figures with a
    # glued superscript note mark as dotted tokens (D4-04).
    assert counts["tokens"] == 577 and counts["by_form"] == {"decimal": 404, "percent": 145, "thousands": 23, "dotted": 4, "scientific": 1}
    assert counts["signed"] == 4 and counts["worded_percent"] == 2 and counts["images"] == 277 and counts["documents"] == 12
    # 357 displayed pictures in document order, over 277 parts; no PNG part is left that no picture displays.
    assert sum(len(document["pictures"]) for document in fresh["documents"]) == 357
    assert sum(len(document["unshown"]) for document in fresh["documents"]) == 0 and fresh["format_version"] == 2
    assert counts["by_status"] == {"registered_match": 10, "known_mismatch_candidate": 2, "unverified": 565}
    assert counts["numeric_candidate_cells"] == 2 and counts["text_candidates"] == 1
    assert fidelity.main(["--require-inventory-current"]) == fidelity.EXIT_OK
    out = capsys.readouterr().out
    assert "numeric inventory is current: 577 tokens over 12 DOCX" in out and "append-only not checked" in out
    for status in ("registered_match", "known_mismatch_candidate", "unverified"):
        assert status in committed_inventory["definitions"]
    assert "no primary page was checked by this tool" in committed_inventory["definitions"]["registered_match"]
    assert "AC-11-3 stays pending" in committed_inventory["note"]


def test_the_report_prints_every_count_with_the_text_candidates_apart(fidelity, committed_inventory):
    report = json.loads(fidelity.DEFAULT_REPORT.read_text(encoding="utf-8"))
    block = report["inventory"]
    assert {key: block[key] for key in committed_inventory["counts"]} == committed_inventory["counts"]
    assert block["text_candidates"] == 1 and block["by_status"]["unverified"] > 0.9 * block["tokens"]
    assert set(block["out_of_scope"]) == {"bare_integers", "number_words", "fractions", "superscript_digit_runs",
                                          "superscript_digit_characters", "list_numbered_paragraphs", "images"}
    assert all(type(value) is int for value in block["out_of_scope"].values()) and block["out_of_scope"]["bare_integers"] > 1000
    assert report["ac_11_3"] == "pending" and not any("inventory gate" in item for item in report["ac_11_3_open"])


def test_the_statuses_are_derived_from_the_register_and_its_matches(fidelity, fresh):
    tokens = fresh["documents"][SYNTHESIS]["tokens"]
    registered = [token["value"] for token in tokens if token["status"] == "registered_match"]
    # The table cells (0.828, 1.143, 1.583 and the two GEA 0.40) and the statement slots (1.143, 1.583, 0.828, whose
    # superscript note mark is no longer glued to it (D4-04), 0.40, 1.00).
    assert sorted(registered) == sorted(["1.583", "0.828", "1.143", "1.143", "1.583", "0.828", "0.40", "0.40", "0.40", "1.00"])
    assert sorted(token["value"] for token in tokens if token["status"] == "known_mismatch_candidate") == ["0.340", "0.349"]
    # A second figure in a bound paragraph stays unverified: the internal-dataset figures of the QUEN paragraph.
    quen = next(token for token in tokens if token["value"] == "0.828" and token["kind"] == "body")
    in_paragraph = {token["value"]: token["status"] for token in tokens if token["context"] == quen["context"]}
    assert in_paragraph == {"2.361": "unverified", "1.472": "unverified", "1.143": "registered_match",
                            "1.583": "registered_match", "0.828": "registered_match"}
    assert all(token["status"] == "unverified" for index, document in enumerate(fresh["documents"])
               if index != SYNTHESIS for token in document["tokens"])


def test_a_bound_cell_that_mismatches_is_not_registered(fidelity, tmp_path, fresh_file):
    document = _document()
    document.tables[4].rows[2].cells[4].text = "0.829"
    inventory = _inventory(fidelity, tmp_path, document)
    assert _token(inventory, "0.829")["status"] == "unverified"
    assert inventory["counts"]["by_status"]["registered_match"] == 9
    code, message = _gate(fidelity, inventory, fresh_file)
    assert code == fidelity.EXIT_INVENTORY and _token(inventory, "0.829")["id"] in message


def _swap_headings(document) -> None:
    first, second = document.paragraphs[26].runs[0], document.paragraphs[34].runs[0]
    first.text, second.text = second.text, first.text


@pytest.mark.parametrize(("name", "edit"), [
    ("value change", lambda d: _replace(d.paragraphs[33], "4.74%", "4.75%")),
    ("sign change", lambda d: _replace(d.paragraphs[41], " 0.12", " -0.12")),
    ("percent reworded", lambda d: _replace(d.paragraphs[33], "19.49%", "19.49 percent")),
    ("glued footnote", lambda d: _replace(d.paragraphs[40], "16.37", "16.37.2")),
    ("swap of two cells", lambda d: [setattr(d.tables[1].rows[1].cells[1], "text", "98.0"), setattr(d.tables[1].rows[1].cells[2], "text", "100.0")]),
    ("neighbour-word change", lambda d: _replace(d.paragraphs[17], "critical", "key")),
    ("addition", lambda d: d.paragraphs[3]._p.addnext(_paragraph("A further gain of 3.5% was reported."))),
    ("deletion", lambda d: d.element.body.remove(d.paragraphs[60]._p)),
    ("heading swap", _swap_headings),
], ids=["value change", "sign change", "percent reworded", "glued footnote", "swap of two cells", "neighbour-word change", "addition", "deletion", "heading swap"])
def test_a_change_to_a_listed_token_or_its_identity_is_exit_8(fidelity, tmp_path, fresh, fresh_file, name, edit):
    document = _document()
    edit(document)
    inventory = _inventory(fidelity, tmp_path, document)
    code, message = _gate(fidelity, inventory, fresh_file)
    assert code == fidelity.EXIT_INVENTORY, name
    names = fidelity.inventory_differences(fresh, inventory)
    assert names[0] in message and set(names) - {"field:counts"} and all(name.startswith(f"{DOCX}:") for name in names if name != "field:counts")


def test_the_heading_swap_changes_only_heading_trails(fidelity, tmp_path, fresh):
    document = _document()
    _swap_headings(document)
    inventory = _inventory(fidelity, tmp_path, document)
    before, after = fresh["documents"][SYNTHESIS]["tokens"], inventory["documents"][SYNTHESIS]["tokens"]
    assert [(t["value"], t["context"]) for t in before] == [(t["value"], t["context"]) for t in after]
    assert [t["trail"] for t in before] != [t["trail"] for t in after]


def _baseline_and_edit(fidelity, tmp_path, build, edit):
    """Two inventories of the 2026 DOCX that differ only by edit, both with build applied first."""
    document = _document()
    build(document)
    before = _inventory(fidelity, tmp_path, document)
    document = _document()
    build(document)
    edit(document)
    return before, _inventory(fidelity, tmp_path, document)


def _two_paragraphs(document) -> None:
    anchor = document.paragraphs[3]._p
    anchor.addnext(_paragraph("Second figure of 2.5 here."))
    anchor.addnext(_paragraph("First figure of 1.25 here."))


def test_a_verbatim_move_past_another_token_is_drift(fidelity, tmp_path):
    def swap(document):
        first = next(p for p in document.paragraphs if p.text.startswith("First figure"))._p
        second = next(p for p in document.paragraphs if p.text.startswith("Second figure"))._p
        second.addnext(first)

    before, after = _baseline_and_edit(fidelity, tmp_path, _two_paragraphs, swap)
    # Every token keeps its identity, form and value: only the order differs, and the ordered comparison sees it.
    keys = [sorted(map(fidelity._token_key, inventory["documents"][SYNTHESIS]["tokens"])) for inventory in (before, after)]
    assert keys[0] == keys[1]
    assert fidelity.inventory_differences(before, after)


def test_a_verbatim_move_under_another_heading_is_drift(fidelity, tmp_path):
    def build(document):
        document.paragraphs[8]._p.addnext(_paragraph("A moved figure of 6.5 here."))  # the last paragraph before heading 9

    def move(document):
        moved = next(p for p in document.paragraphs if p.text.startswith("A moved figure"))._p
        next(p for p in document.paragraphs if p.style.name == "Heading 2" and p._p.getprevious() is moved)._p.addnext(moved)

    before, after = _baseline_and_edit(fidelity, tmp_path, build, move)
    assert _values(before) == _values(after)
    assert fidelity.inventory_differences(before, after) == [f"{DOCX}:{_token(before, '6.5')['id']}", f"{DOCX}:{_token(after, '6.5')['id']}"]
    assert _token(before, "6.5")["context"] == _token(after, "6.5")["context"] and _token(before, "6.5")["trail"] != _token(after, "6.5")["trail"]


def _caption_before(document, table_index: int):
    """The nearest non-empty body paragraph before a table of the 2026 DOCX."""
    body = list(document.element.body)
    position = next(i for i, block in enumerate(body) if block is document.tables[table_index]._tbl)
    return next(block for block in reversed(body[:position]) if block.tag == f"{{{W_NS}}}p" and "".join(block.itertext()).strip())


def test_a_changed_word_beside_a_table_changes_its_cells_context(fidelity, tmp_path, fresh):
    document = _document()
    caption = _caption_before(document, 3)
    assert not fidelity.listed_tokens("".join(caption.itertext()))  # a caption without a figure: only the table's context changes
    text = next(t for t in caption.iter(f"{{{W_NS}}}t") if t.text and t.text.strip())
    text.text = "Changed " + text.text
    inventory = _inventory(fidelity, tmp_path, document)
    names = set(fidelity.inventory_differences(fresh, inventory)) - {"field:counts"}
    cells = {f"{DOCX}:{t['id']}" for side in (inventory, fresh) for t in side["documents"][SYNTHESIS]["tokens"] if t["kind"] == "cell"}
    assert names and names <= cells


def test_a_caption_swap_between_two_tables_is_drift(fidelity, tmp_path, fresh, fresh_file):
    document = _document()
    first, second = _caption_before(document, 1), _caption_before(document, 2)
    assert not fidelity.listed_tokens("".join(first.itertext())) and not fidelity.listed_tokens("".join(second.itertext()))
    marker = _xml("<w:p></w:p>")
    second.addprevious(marker)
    first.addprevious(second)
    marker.addprevious(first)
    marker.getparent().remove(marker)
    inventory = _inventory(fidelity, tmp_path, document)
    assert _gate(fidelity, inventory, fresh_file)[0] == fidelity.EXIT_INVENTORY
    names = set(fidelity.inventory_differences(fresh, inventory)) - {"field:counts"}
    cells = {f"{DOCX}:{t['id']}" for side in (inventory, fresh) for t in side["documents"][SYNTHESIS]["tokens"] if t["kind"] == "cell"}
    # The second caption holds a picture (image25): moving it moves that picture in document order, which is drift too (D4-02).
    moved = {f"{DOCX}:picture:{document.part.rels[blip.get(R_EMBED)].target_part.partname}"
             for blip in second.iter(f"{{{A_NS}}}blip")}
    assert moved == {f"{DOCX}:picture:/word/media/image25.png"}
    assert names & cells and moved <= names and names <= cells | moved


def test_a_version_like_value_change_is_drift(fidelity, tmp_path):
    before, after = _baseline_and_edit(
        fidelity, tmp_path, lambda d: d.paragraphs[3]._p.addnext(_paragraph("Release 2.1.0 notes.")),
        lambda d: _replace(next(p for p in d.paragraphs if p.text.startswith("Release")), "2.1.0", "2.1.1"))
    assert _token(before, "2.1.0")["form"] == "dotted" and _token(after, "2.1.1")["form"] == "dotted"
    assert fidelity.inventory_differences(before, after) == [f"{DOCX}:{_token(before, '2.1.0')['id']}"]


def test_a_changed_image_is_drift(fidelity, tmp_path, fresh, fresh_file):
    document = _document()
    images = sorted((part for part in document.part.package.iter_parts() if part.content_type == "image/png"), key=lambda p: str(p.partname))
    images[0]._blob = images[1].blob
    inventory = _inventory(fidelity, tmp_path, document)
    assert fidelity.inventory_differences(fresh, inventory) == [f"{DOCX}:picture:{images[0].partname}"]
    assert _gate(fidelity, inventory, fresh_file)[0] == fidelity.EXIT_INVENTORY


def test_a_changed_part_that_no_picture_displays_is_drift(fidelity, tmp_path):
    # R75-03: the parts no picture displays are compared too, by name and hash, apart from the pictures.
    document = _document()
    _one_picture(document)
    before = _inventory(fidelity, tmp_path, document)
    unshown = before["documents"][SYNTHESIS]["unshown"]
    assert len(unshown) == 48
    part = next(part for part in document.part.package.iter_parts() if str(part.partname) == unshown[-1]["part"])
    part._blob = part.blob + b"\0"
    after = _inventory(fidelity, tmp_path, document)
    assert fidelity.inventory_differences(before, after) == [f"{DOCX}:unshown:{part.partname}"]


def test_an_unrelated_paragraph_without_a_token_is_not_drift(fidelity, tmp_path, fresh_file):
    document = _document()
    document.paragraphs[3]._p.addnext(_paragraph("An inserted paragraph without any figure."))
    code, message = _gate(fidelity, _inventory(fidelity, tmp_path, document), fresh_file)
    assert code == fidelity.EXIT_OK and "numeric inventory is current" in message


def test_hidden_struck_and_nested_table_figures_are_listed_and_a_deleted_one_is_not(fidelity, tmp_path):
    document = _document()
    anchor = document.paragraphs[3]._p
    anchor.addnext(_xml('<w:p><w:del w:id="91" w:author="fixture"><w:r><w:delText>9.87</w:delText></w:r></w:del></w:p>'))
    anchor.addnext(_xml("<w:p><w:r><w:rPr><w:strike/></w:rPr><w:t>6.75</w:t></w:r></w:p>"))
    anchor.addnext(_xml("<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>7.125</w:t></w:r></w:p>"))
    cell = document.tables[0].rows[1].cells[0]._tc
    cell.append(_xml("<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid><w:tr><w:tc><w:p><w:r><w:t>3.875</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"))
    cell.append(_xml("<w:p></w:p>"))
    inventory = _inventory(fidelity, tmp_path, document)
    assert _token(inventory, "6.75")["kind"] == "body" and _token(inventory, "7.125")["kind"] == "body"
    assert _token(inventory, "3.875")["kind"] == "cell"
    assert "9.87" not in _values(inventory)


def _add_part(document, partname: str, content_type: str, reltype: str, blob: bytes = b"<?xml version='1.0'?><x/>") -> None:
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part

    document.part.relate_to(Part(PackURI(partname), content_type, blob, document.part.package), reltype)


def _drawing_with(uri: str) -> str:
    return (f'<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            f'<wp:docPr id="901" name="x"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<a:graphicData uri="{uri}"/></a:graphic></wp:inline></w:drawing></w:r>')


def _in_paragraph(document, content: str) -> None:
    document.paragraphs[3]._p.addnext(_xml(f"<w:p>{content}</w:p>"))


def _set_alt_text(document) -> None:
    from docx.oxml.ns import qn

    next(document.element.body.iter(qn("wp:docPr"))).set("descr", "Figure 3 of the results")


def _set_table_alt_text(attribute: str, text: str):
    def edit(document) -> None:
        document.tables[0]._tbl.tblPr.append(_xml(f'<w:{attribute} w:val="{text}"></w:{attribute}>'))
    return edit


_RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_OFFICE = "application/vnd.openxmlformats-officedocument."


@pytest.mark.parametrize(("carrier", "edit", "refusal"), [
    ("header", lambda d: setattr(d.sections[0].header.paragraphs[0], "text", "A header"), "refused part"),
    ("footer", lambda d: setattr(d.sections[0].footer.paragraphs[0], "text", "A footer"), "refused part"),
    ("footnote", lambda d: _add_part(d, "/word/footnotes.xml", _OFFICE + "wordprocessingml.footnotes+xml", _RT + "footnotes"), "refused part"),
    ("endnote", lambda d: _add_part(d, "/word/endnotes.xml", _OFFICE + "wordprocessingml.endnotes+xml", _RT + "endnotes"), "refused part"),
    ("comment", lambda d: d.add_comment(d.paragraphs[3].runs[0], text="A comment"), "refused part"),
    ("glossary", lambda d: _add_part(d, "/word/glossary/document.xml", _OFFICE + "wordprocessingml.document.glossary+xml",
                                     _RT + "glossaryDocument"), "refused part"),
    ("chart part", lambda d: _add_part(d, "/word/charts/chart1.xml", _OFFICE + "drawingml.chart+xml", _RT + "chart"), "refused part"),
    ("SmartArt part", lambda d: _add_part(d, "/word/diagrams/data1.xml", _OFFICE + "drawingml.diagramData+xml", _RT + "diagramData"), "refused part"),
    ("embedded workbook", lambda d: _add_part(d, "/word/embeddings/sheet1.xlsx", _OFFICE + "spreadsheetml.sheet", _RT + "package", b"PK"),
     "refused part"),
    ("embedded object", lambda d: _add_part(d, "/word/embeddings/oleObject1.bin", _OFFICE + "oleObject", _RT + "oleObject", b"\0"), "refused part"),
    ("altChunk part", lambda d: _add_part(d, "/word/afchunk.htm", "text/html", _RT + "aFChunk", b"<p>1.5</p>"), "refused part"),
    ("another image type", lambda d: _add_part(d, "/word/media/extra.jpeg", "image/jpeg", _RT + "image", b"\xff\xd8"), "refused part"),
    ("altChunk element", lambda d: d.paragraphs[3]._p.addnext(
        _xml('<w:altChunk xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId999"></w:altChunk>')), "refused element: w:altChunk"),
    ("VML text box", lambda d: _in_paragraph(d, '<w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml"><v:textbox><w:txbxContent>'
                                                '<w:p><w:r><w:t>2.5</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r>'),
     "refused element: w:pict"),
    ("DrawingML text box", lambda d: _in_paragraph(d, '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
                                                      '<mc:Fallback/></mc:AlternateContent>'), "refused element: mc:AlternateContent"),
    ("equation", lambda d: _in_paragraph(d, '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><m:r><m:t>x</m:t></m:r></m:oMath>'),
     "refused element: m:oMath"),
    ("object element", lambda d: _in_paragraph(d, "<w:r><w:object/></w:r>"), "refused element: w:object"),
    ("symbol", lambda d: _in_paragraph(d, '<w:r><w:sym w:font="Symbol" w:char="F0B1"/></w:r>'), "refused element: w:sym"),
    ("note reference", lambda d: _in_paragraph(d, '<w:r><w:footnoteReference w:id="1"/></w:r>'), "refused element: w:footnoteReference"),
    ("chart drawing", lambda d: _in_paragraph(d, _drawing_with("http://schemas.openxmlformats.org/drawingml/2006/chart")), "not a picture"),
    ("SmartArt drawing", lambda d: _in_paragraph(d, _drawing_with("http://schemas.openxmlformats.org/drawingml/2006/diagram")), "not a picture"),
    ("digit in alt text", _set_alt_text, "alt text holds a digit"),
    ("digit in table caption", _set_table_alt_text("tblCaption", "Table 2: results"), "table alt text holds a digit"),
    ("digit in table description", _set_table_alt_text("tblDescription", "Scores for 3 datasets"), "table alt text holds a digit"),
    ("noncharacter in text", lambda d: _in_paragraph(d, "<w:r><w:t>a\ufdd3b</w:t></w:r>"), "holds a noncharacter"),
], ids=["header", "footer", "footnote", "endnote", "comment", "glossary", "chart part", "SmartArt part", "embedded workbook", "embedded object", "altChunk part", "another image type", "altChunk element", "VML text box", "DrawingML text box", "equation", "object element", "symbol", "note reference", "chart drawing", "SmartArt drawing", "digit in alt text", "digit in table caption", "digit in table description", "noncharacter in text"])
def test_a_carrier_the_inventory_cannot_read_is_exit_2(fidelity, tmp_path, carrier, edit, refusal):
    document = _document()
    edit(document)
    with pytest.raises(fidelity.FidelityError, match=refusal):
        _inventory(fidelity, tmp_path, document)


def test_table_alt_text_without_a_digit_is_not_refused(fidelity, tmp_path):
    document = _document()
    _set_table_alt_text("tblCaption", "Results by dataset")(document)
    _set_table_alt_text("tblDescription", "Scores, higher is better")(document)
    assert fidelity.refused_element(document.element.body) is None
    assert _inventory(fidelity, tmp_path, document)["counts"]["tokens"] == 577


def test_a_refused_carrier_is_exit_2_from_the_cli_and_in_an_unregistered_docx(fidelity, tmp_path, monkeypatch):
    import docx

    other = docx.Document(str(REPO_ROOT / OTHER_DOCX))
    other.sections[0].footer.paragraphs[0].text = "A footer"
    path = tmp_path / "other.docx"
    other.save(str(path))
    with pytest.raises(fidelity.FidelityError, match=f"{OTHER_DOCX}: refused part"):
        fidelity.compute_inventory(docx_paths={OTHER_DOCX: path})
    real = fidelity.compute_inventory
    monkeypatch.setattr(fidelity, "compute_inventory", lambda **kwargs: real(docx_paths={OTHER_DOCX: path}, **kwargs))
    assert fidelity.main(["--require-inventory-current"]) == fidelity.EXIT_USAGE


def test_the_inventory_stores_no_docx_text(fidelity, tmp_path, fresh_file):
    document = _document()
    document.paragraphs[3]._p.addnext(_paragraph("Qzxvbn sentinel wording with 12.5% inside."))
    inventory = _inventory(fidelity, tmp_path, document)
    target = tmp_path / "inventory.json"
    code, _ = fidelity.write_inventory(inventory, target, "PD-100")
    written = target.read_text(encoding="utf-8")
    assert code == fidelity.EXIT_OK and "12.5%" in written and "Qzxvbn" not in written and "sentinel" not in written
    code, message = _gate(fidelity, inventory, fresh_file)
    assert code == fidelity.EXIT_INVENTORY and "Qzxvbn" not in message and "12.5" not in message


def test_a_hand_raised_status_is_refused(fidelity, tmp_path, committed_inventory):
    edited = copy.deepcopy(committed_inventory)
    token = next(t for t in edited["documents"][SYNTHESIS]["tokens"] if t["status"] == "unverified")
    token["status"] = "registered_match"
    path = tmp_path / "inventory.json"
    path.write_text(fidelity.inventory_json(edited), encoding="utf-8")
    code, message = _gate(fidelity, fidelity.compute_inventory(), path)
    assert code == fidelity.EXIT_INVENTORY and f"{DOCX}:{token['id']}" in message


@pytest.mark.parametrize(("name", "change"), [
    ("an unknown status", lambda v: v["documents"][0]["tokens"][0].update(status="verified")),
    ("an id that is not derived", lambda v: v["documents"][0]["tokens"][0].update(id="0" * 16)),
    ("DOCX text in a token", lambda v: v["documents"][0]["tokens"][0].update(text="words")),
    ("a change without an authority", lambda v: v["changes"].append({"identities": ["0:x"]})),
    ("a second created entry", lambda v: v["changes"].append({"authority": "PD-100", "created": 1})),
    ("a duplicate key", None),
    # R75-03: format v2's two image lists, and the dated entry.
    ("a format version the checker does not write", lambda v: v.update(format_version=3)),
    ("a v1 media list in a v2 document", lambda v: v["documents"][0].update(media=[])),
    ("no unshown list", lambda v: v["documents"][0].pop("unshown")),
    ("a displayed picture's part also unshown", lambda v: v["documents"][0]["unshown"].append(dict(v["documents"][0]["pictures"][0]))),
    ("unshown parts out of name order", lambda v: v["documents"][0]["unshown"].extend(
        [{"part": "/word/media/z.png", "sha256": "1" * 64}, {"part": "/word/media/a.png", "sha256": "2" * 64}])),
    ("one part with two hashes", lambda v: v["documents"][0]["pictures"].append(
        {"part": v["documents"][0]["pictures"][0]["part"], "sha256": "0" * 64})),
    ("an image row with DOCX text", lambda v: v["documents"][0]["pictures"][0].update(alt="words")),
    ("a change dated in words", lambda v: v["changes"].append({"authority": "PD-101", "identities": ["x"], "recorded": "5 December"})),
    # Addendum E2: the document blocks are counted.
    ("counts.documents not the number of blocks", lambda v: v["counts"].update(documents=11)),
])
def test_a_malformed_inventory_is_exit_2(fidelity, tmp_path, committed_inventory, name, change):
    path = tmp_path / "inventory.json"
    if change is None:
        path.write_text('{"record": "qcai-numeric-inventory", "record": "x"}', encoding="utf-8")
    else:
        edited = copy.deepcopy(committed_inventory)
        change(edited)
        path.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(fidelity.FidelityError, match="malformed inventory"):
        _gate(fidelity, committed_inventory, path)


def test_write_inventory_appends_the_authority_and_the_changed_identities(fidelity, tmp_path, committed_inventory):
    path = tmp_path / "inventory.json"
    path.write_text(INVENTORY.read_text(encoding="utf-8"), encoding="utf-8")
    document = _document()
    _replace(document.paragraphs[33], "4.74%", "4.75%")
    edited = _inventory(fidelity, tmp_path, document)
    assert _gate(fidelity, edited, path)[0] == fidelity.EXIT_INVENTORY
    with pytest.raises(fidelity.FidelityError, match="--authority"):
        fidelity.write_inventory(edited, path, "the owner")
    days = {datetime.now(UTC).date().isoformat()}
    assert fidelity.write_inventory(edited, path, "P2-12-D-16")[0] == fidelity.EXIT_OK
    days.add(datetime.now(UTC).date().isoformat())
    written = fidelity.load_inventory(path.read_text(encoding="utf-8"), "written")
    assert written["changes"][:-1] == committed_inventory["changes"]
    # Dated since R75-03: the UTC date it was recorded.
    recorded = written["changes"][-1].pop("recorded")
    assert recorded in days
    assert written["changes"][-1] == {"authority": "P2-12-D-16", "identities": fidelity.inventory_differences(committed_inventory, edited)}
    assert _gate(fidelity, edited, path)[0] == fidelity.EXIT_OK
    assert fidelity.write_inventory(edited, path, "P2-12-D-16") == (fidelity.EXIT_OK, "numeric inventory unchanged: nothing appended")


def test_the_cli_takes_one_mode_and_its_own_options(fidelity, tmp_path):
    for argv in (["--write-inventory"], ["--require-inventory-current", "--authority", "PD-100"],
                 ["--check", str(fidelity.DEFAULT_REPORT), "--base-ref", "HEAD"],
                 ["--write-inventory", "--require-zero", "--authority", "PD-100"], ["--require-zero", "--base-ref", "HEAD"]):
        assert fidelity.main(argv) == fidelity.EXIT_USAGE, argv
    assert fidelity.main(["--write-inventory", "--authority", "anyone", "--inventory", str(tmp_path / "x.json")]) == fidelity.EXIT_USAGE
    assert not (tmp_path / "x.json").exists()
    assert fidelity.main(["--require-inventory-current", "--inventory", str(tmp_path / "missing.json")]) == fidelity.EXIT_USAGE


@pytest.mark.parametrize("count", [11, 13])
def test_a_docx_count_other_than_12_is_exit_2(fidelity, monkeypatch, count):
    listed = fidelity.tracked_docx(REPO_ROOT)
    changed = listed[:11] if count == 11 else [*listed, "extra.docx"]
    monkeypatch.setattr(fidelity, "tracked_docx", lambda root: changed)
    with pytest.raises(fidelity.FidelityError, match="expected 12 tracked DOCX"):
        fidelity.compute_inventory()
    assert fidelity.main(["--require-inventory-current"]) == fidelity.EXIT_USAGE


# --------------------------------------------------------------------------------- the base comparison (append-only)

RELATIVE = "docs/evaluation/phase11/numeric_inventory_v1.json"


@pytest.fixture
def base_repo(tmp_path):
    """A git repository whose commits hold inventories at the committed path; the test writes head's copy."""
    import os
    import subprocess

    root, home = tmp_path / "repo", tmp_path / "home"
    root.mkdir()
    home.mkdir()
    (home / "gitconfig").write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home), "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"})

    def git(*args: str) -> str:
        completed = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, timeout=60)
        assert completed.returncode == 0, (args, completed.stderr)
        return completed.stdout.strip()

    git("init", "-q")
    (root / "README.txt").write_text("base without an inventory\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base without an inventory")
    path = root / RELATIVE
    path.parent.mkdir(parents=True)

    def commit(text: str) -> str:
        path.write_text(text, encoding="utf-8", newline="\n")
        git("add", "-A")
        git("commit", "-q", "-m", "base inventory")
        return git("rev-parse", "HEAD")

    return root, path, git("rev-parse", "HEAD"), commit


def test_the_base_copy_is_read_by_cat_file_blob_never_by_show(fidelity, base_repo, monkeypatch):
    # Addendum E3: `git show <ref>:<path>` let Git for Windows lstat its argument as a working-tree path first; with a
    # repository path of 169 characters or more that failed ("Filename too long", rc 128) right after `cat-file -e`
    # succeeded, and the gate said "unreadable git object". The failure depends on the host's path length, so the command
    # form is pinned: the base copy is read by `git cat-file blob <ref>:<path>`, which takes an object name only.
    import subprocess

    root, path, _, commit = base_repo
    base = commit(INVENTORY.read_text(encoding="utf-8"))
    calls, real = [], subprocess.run

    def spy(args, **kwargs):
        calls.append(list(args))
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    assert fidelity.base_inventory(base, path, root) == fidelity.load_inventory(INVENTORY.read_text(encoding="utf-8"), "committed")
    assert [call for call in calls if call[:2] == ["git", "cat-file"]] == [
        ["git", "cat-file", "-e", f"{base}:{RELATIVE}"], ["git", "cat-file", "blob", f"{base}:{RELATIVE}"]], calls
    assert not any(call[:2] == ["git", "show"] for call in calls), calls


def test_a_base_without_an_inventory_passes_and_says_so(fidelity, base_repo):
    root, path, empty_base, _ = base_repo
    path.write_text(INVENTORY.read_text(encoding="utf-8"), encoding="utf-8")
    code, message = _gate(fidelity, fidelity.compute_inventory(), path, empty_base, root)
    assert code == fidelity.EXIT_OK and f"no base inventory at {empty_base}: append-only not checked" in message


def test_an_unknown_ref_or_a_malformed_base_is_exit_2(fidelity, base_repo):
    root, path, _, commit = base_repo
    fresh = fidelity.compute_inventory()
    for ref in ("no-such-ref", "--output=x", ""):
        with pytest.raises(fidelity.FidelityError, match="unknown ref"):
            _gate(fidelity, fresh, path, ref, root)
    malformed = commit('{"record": "qcai-numeric-inventory"')
    path.write_text(INVENTORY.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(fidelity.FidelityError, match="malformed inventory at"):
        _gate(fidelity, fresh, path, malformed, root)


def test_a_missing_inventory_is_exit_2_without_a_base_copy_and_exit_8_with_one(fidelity, base_repo):
    root, path, empty_base, commit = base_repo
    fresh = fidelity.compute_inventory()
    with pytest.raises(fidelity.FidelityError, match="no numeric inventory"):
        _gate(fidelity, fresh, path, empty_base, root)
    with pytest.raises(fidelity.FidelityError, match="no numeric inventory"):
        _gate(fidelity, fresh, path, None, root)
    with_inventory = commit(INVENTORY.read_text(encoding="utf-8"))
    path.unlink()
    code, message = _gate(fidelity, fresh, path, with_inventory, root)
    assert code == fidelity.EXIT_INVENTORY and "present at" in message and "absent at head" in message


def test_an_earlier_changes_entry_edited_or_removed_is_exit_8(fidelity, committed_inventory, base_repo):
    root, path, _, commit = base_repo
    fresh = fidelity.compute_inventory()
    base = commit(INVENTORY.read_text(encoding="utf-8"))
    for changes in ([{"authority": "PD-101", "created": 582}], [{"authority": "PD-100", "created": 581}]):
        path.write_text(fidelity.inventory_json({**committed_inventory, "changes": changes}), encoding="utf-8")
        code, message = _gate(fidelity, fresh, path, base, root)
        assert code == fidelity.EXIT_INVENTORY and "an earlier changes entry was edited or removed" in message
        assert message.endswith(fidelity.BEHIND) and "merge main first" in fidelity.BEHIND  # D4-01
    path.write_text(INVENTORY.read_text(encoding="utf-8"), encoding="utf-8")
    code, message = _gate(fidelity, fresh, path, base, root)
    assert code == fidelity.EXIT_OK and "append-only against" in message


def test_a_change_since_the_base_needs_a_changes_entry_naming_it(fidelity, committed_inventory, base_repo, tmp_path):
    root, path, _, commit = base_repo
    document = _document()
    _replace(document.paragraphs[33], "4.74%", "4.75%")
    edited = _inventory(fidelity, tmp_path, document)
    base = commit(INVENTORY.read_text(encoding="utf-8"))
    # Head regenerated without recording the change: current against the DOCX, but not append-only against the base.
    path.write_text(fidelity.inventory_json({**edited, "changes": committed_inventory["changes"]}), encoding="utf-8")
    code, message = _gate(fidelity, edited, path, base, root)
    assert code == fidelity.EXIT_INVENTORY and "without a changes entry naming them" in message and message.endswith(fidelity.BEHIND)
    # Recorded by --write-inventory: passes.
    path.write_text(INVENTORY.read_text(encoding="utf-8"), encoding="utf-8")
    fidelity.write_inventory(edited, path, "P2-12-D-16")
    assert _gate(fidelity, edited, path, base, root)[0] == fidelity.EXIT_OK


def _as_v1(inventory: dict) -> dict:
    """The inventory in format v1 (before R75-03): one "media" list per DOCX, the pictures then the unshown parts, and the
    changes v1 had (created, then the PD-100 regeneration)."""
    v1 = copy.deepcopy(inventory)
    v1["format_version"] = 1
    for document in v1["documents"]:
        document["media"] = [*document.pop("pictures"), *document.pop("unshown")]
    v1["changes"] = v1["changes"][:2]
    return v1


def test_a_v1_base_is_read_and_the_v2_regeneration_must_name_every_image_row(fidelity, committed_inventory, base_repo):
    # R75-03: a base in format v1 (main's or an earlier head's) is still read and compared. Its rows are named
    # "<path>:media:<part>", head's "<path>:picture:<part>", so the regeneration's changes entry names both; without it
    # the gate is exit 8.
    root, path, _, commit = base_repo
    fresh = fidelity.compute_inventory()
    v1 = _as_v1(committed_inventory)
    assert fidelity.load_inventory(json.dumps(v1), "v1")["format_version"] == 1
    base = commit(json.dumps(v1))
    path.write_text(INVENTORY.read_text(encoding="utf-8"), encoding="utf-8")
    code, message = _gate(fidelity, fresh, path, base, root)
    assert code == fidelity.EXIT_OK and f"append-only against {base}: 1 new changes entries" in message
    names = fidelity.inventory_differences(v1, committed_inventory)
    assert {name.split(":")[1] for name in names if not name.startswith("field:")} == {"media", "picture"}
    assert set(names) <= set(committed_inventory["changes"][2]["identities"])
    # Head regenerated without the entry: current against the DOCX, but not append-only against the v1 base.
    path.write_text(fidelity.inventory_json({**committed_inventory, "changes": v1["changes"]}), encoding="utf-8")
    code, message = _gate(fidelity, fresh, path, base, root)
    assert code == fidelity.EXIT_INVENTORY and "without a changes entry naming them" in message
    # A v1 copy at head is never current: it differs from a fresh run.
    path.write_text(fidelity.inventory_json(v1), encoding="utf-8")
    code, message = _gate(fidelity, fresh, path, None, root)
    assert code == fidelity.EXIT_INVENTORY and "field:format_version" in fidelity.inventory_differences(v1, fresh)


@pytest.mark.parametrize(("text", "listed"), [
    ("fell to -0.5 and (\u22123.25%) overall", [("-0.5", "decimal"), ("\u22123.25%", "percent")]),
    ("model-0.5 and (x)-0.5", [("0.5", "decimal"), ("0.5", "decimal")]),  # no sign after a word character or ")"
    ("1,000.5 of 2,520 items, 12.5 percent, 3 per cent, 4 percentage points, 50 %",
     [("1,000.5", "thousands"), ("2,520", "thousands"), ("12.5 percent", "percent"), ("3 per cent", "percent"),
      ("4 percentage points", "percent"), ("50 %", "percent")]),
    ("version 5.0.1 and a glued note 0.828.1 then 7, -7 and 2026.", [("5.0.1", "dotted"), ("0.828.1", "dotted")]),
    ("Qwen2.5 and 3/4 and twelve and 10\u00b2", [("2.5", "decimal")]),
])
def test_the_pd_100_token(fidelity, text, listed):
    assert [(value, form) for _, _, value, form in fidelity.listed_tokens(text)] == listed


# R75-01 (Codex review of b4ed56e): a figure without a leading zero was read as a bare integer, so ".828" changed to
# ".831" passed the gate and ".5%" was listed as "5%". Every form an author can write is either read exactly here or a
# stated blind spot: the inventory's not_drift names it (and DI-179 lists it), so nothing is left silently unread.
WRITTEN_FORMS = {
    # form: (text, listed (value, form) pairs, the not_drift words that state what is not read, or None)
    "no leading zero": ("The score was .828.", [(".828", "decimal")], None),
    "signed, with or without percent": ("-.5, +.25, .5% and -.5% and −.5 percent",
                                        [("-.5", "decimal"), ("+.25", "decimal"), (".5%", "percent"), ("-.5%", "percent"),
                                         ("−.5 percent", "percent")], None),
    "U+2212 minus": ("−0.5 and (−3.25%)", [("−0.5", "decimal"), ("−3.25%", "percent")], None),
    "plus sign": ("(+1) and +0.25", [("+0.25", "decimal")], None),
    "thousands separators": ("1,121 and 1,121.5 of 2,520", [("1,121", "thousands"), ("1,121.5", "thousands"), ("2,520", "thousands")], None),
    "scientific notation": ("1e-3, 1.2E+5, -2.5e−4 and .5e3", [("1e-3", "scientific"), ("1.2E+5", "scientific"),
                                                                   ("-2.5e−4", "scientific"), (".5e3", "scientific")], None),
    "a hash or an id is not scientific": ("commit 0ed7947a8b89e46156cd01, id ad77e09d3060 and key ab12e3 here", [], None),
    "trailing full stop": ("It was 0.5. Then .5.", [("0.5", "decimal"), (".5", "decimal")], None),
    "a quote or $ that opens a figure": ('costs $.50 and ".5" and \'.25\'', [(".50", "decimal"), (".5", "decimal"), (".25", "decimal")], None),
    "glued footnote": ("0.828.1 and .828.1", [("0.828.1", "dotted"), (".828.1", "dotted")], None),
    "approximation outside the token": ("~0.5 and ±0.5 and <0.05", [("0.5", "decimal"), ("0.5", "decimal"), ("0.05", "decimal")], "+/-, ~"),
    "en-dash range of decimals": ("0.3–0.5", [("0.3", "decimal"), ("0.5", "decimal")], None),
    "en-dash range of integers": ("3–5 and 3-5", [], "a range's integer ends"),
    "en dash as a minus": ("fell –0.5", [("0.5", "decimal")], "an en or em dash used as a minus"),
    "units and letters": ("0.5nm, 1.5x, 5nm, 10x and Q1", [("0.5", "decimal"), ("1.5", "decimal")], "(5nm, 10x, Q1)"),
    "superscript exponent": ("10⁻³ and 10^-3", [], "a caret or superscript exponent"),
    "fractions": ("½ and 3/4", [], "fractions"),
    "decimal comma": ("0,5", [], "a decimal comma (0,5)"),
    "thousands separated by spaces": ("1 121", [], "thousands separated by spaces"),
    "digits after a full stop": ('(DLA).5, "head".22, $x$.13, 50%.3, [12].4, Fig.3 and ….5', [("50%", "percent")],
                                 "the digits after a full stop"),
}


@pytest.mark.parametrize("form", sorted(WRITTEN_FORMS))
def test_every_written_form_is_read_exactly_or_a_stated_blind_spot(fidelity, form):
    text, listed, stated = WRITTEN_FORMS[form]
    assert [(value, kind) for _, _, value, kind in fidelity.listed_tokens(text)] == listed, form
    # Masking and counting use the same matcher: each listed token is "#" in the context and no listed digit is counted.
    assert fidelity.masked(text).count("#") == len(listed)
    if stated is not None:
        assert any(stated in item for item in fidelity.NOT_DRIFT), form


@pytest.mark.parametrize("where", ["body", "cell"])
def test_a_figure_without_a_leading_zero_is_listed_and_its_change_is_exit_8(fidelity, tmp_path, where):
    def inventory(figure: str) -> dict:
        document = _document()
        if where == "body":
            document.paragraphs[3]._p.addnext(_paragraph(f"The score was {figure}."))
        else:
            document.tables[1].rows[1].cells[1].text = figure
        return _inventory(fidelity, tmp_path, document)

    before, after = inventory(".828"), inventory(".831")
    assert (_token(before, ".828")["form"], _token(before, ".828")["kind"]) == ("decimal", where)
    committed = tmp_path / "numeric_inventory_v1.json"
    fidelity.write_inventory(before, committed, "PD-100")
    code, message = _gate(fidelity, after, committed)
    assert code == fidelity.EXIT_INVENTORY and _token(after, ".831")["id"] in message


def test_a_dot_after_an_inline_drawing_is_a_full_stop_but_one_in_a_hidden_run_is_not(fidelity, tmp_path):
    # The 28 citation numbers glued after an equation image's full stop stay bare integers; a hidden run's " .828" (whose
    # spaces visible_text also marks) and the same text without the drawing are listed.
    document = _document()
    anchor = document.paragraphs[3]._p
    drawn = _xml('<w:p><w:r><w:t xml:space="preserve">Its rate is </w:t></w:r>'
                 + _drawing_with(fidelity.PICTURE_URI) + '<w:r><w:t xml:space="preserve">.6 Further.</w:t></w:r></w:p>')
    anchor.addnext(drawn)
    anchor.addnext(_paragraph("Its rate is .7 Further."))
    anchor.addnext(_xml('<w:p><w:r><w:t xml:space="preserve">The score was</w:t></w:r>'
                        '<w:r><w:rPr><w:vanish/></w:rPr><w:t xml:space="preserve"> .828 hidden</w:t></w:r></w:p>'))
    inventory = _inventory(fidelity, tmp_path, document)
    values = _values(inventory)
    assert ".6" not in values and _token(inventory, ".7")["kind"] == "body" and _token(inventory, ".828")["kind"] == "body"
    # The drawn paragraph's context keeps its full stop: the same masked text as before the fix read it.
    assert fidelity.masked(fidelity.inventory_text(drawn, {})) == "Its rate is .6 Further."


# ====================================================================== the lead's review of b4ed56e: D4-02 to D4-08
# What these prove: a raised or lowered run is a token boundary (D4-04); striking or hiding a figure or a word beside it,
# and reordering pictures, is drift (D4-02); documents pair by path (D4-07); any other fault of the CLI is exit 2 (D4-05);
# git lists the DOCX once per root, NUL-separated, with a 120 s timeout (D4-08). Table alt text is a carrier above (D4-03).
# What they cannot prove: that any listed figure is right (Q-11).

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def _run(text: str, properties: str = "") -> str:
    return f'<w:r>{f"<w:rPr>{properties}</w:rPr>" if properties else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def _raised(text: str, align: str = "superscript") -> str:
    return _run(text, f'<w:vertAlign w:val="{align}"/>')


def _listed(fidelity, runs: str, styles: dict | None = None) -> list[str]:
    paragraph = _xml(f"<w:p>{runs}</w:p>")
    return [value for _, _, value, _ in fidelity.listed_tokens(*fidelity.inventory_reading(paragraph, styles or {}))]


RAISED_CASES = {
    "an integer, a full stop and a note mark": (_run("Rose to 8.") + _raised("1") + _run(" Then"), [], ["8.1"]),
    "a note mark glued after a figure's full stop": (_run("Scored 0.828.") + _raised("1") + _run(" Then"), ["0.828"], ["0.828.1"]),
    "a note mark straight after a figure": (_run("Scored 0.92") + _raised("3") + _run(" here."), ["0.92"], ["0.923"]),
    "a raised exponent holding a dot": (_run("Scaled by 10") + _raised("-3.5") + _run(" here."), [], ["3.5"]),
    "a lowered run": (_run("Water H") + _raised("2.5", "subscript") + _run("O."), [], ["2.5"]),
    "a sign after a raised run": (_run("Then x") + _raised("2") + _run("\u22120.3 more."), ["0.3"], ["0.3"]),
    "a dot after a raised run": (_run("See ref") + _raised("12") + _run(".5 more."), [], ["12.5"]),
    "a run set back to baseline": (_run("Scored 0.828.") + _raised("1", "baseline") + _run(" Then"), ["0.828.1"], ["0.828.1"]),
}


@pytest.mark.parametrize("name", list(RAISED_CASES))
def test_a_raised_or_lowered_run_is_a_token_boundary(fidelity, name):
    runs, listed, unflagged = RAISED_CASES[name]
    assert _listed(fidelity, runs) == listed
    # b4ed56e's reading: the same text with the run read as plain text.
    paragraph = _xml(f"<w:p>{runs}</w:p>")
    assert [value for _, _, value, _ in fidelity.listed_tokens(fidelity.inventory_text(paragraph, {}))] == unflagged


def test_a_raised_character_style_is_a_boundary_unless_its_own_alignment_is_baseline(fidelity):
    document = _document()
    for style in ('<w:style w:type="character" w:styleId="NoteMark"><w:name w:val="Note Mark"/>'
                  '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>',
                  '<w:style w:type="character" w:styleId="NoteMarkLevel"><w:name w:val="Note Mark Level"/>'
                  '<w:basedOn w:val="NoteMark"/><w:rPr><w:vertAlign w:val="baseline"/></w:rPr></w:style>',
                  '<w:style w:type="character" w:styleId="NoteMarkChild"><w:name w:val="Note Mark Child"/>'
                  '<w:basedOn w:val="NoteMark"/></w:style>'):
        document.styles.element.append(_xml(style))
    styles = fidelity.style_marks(document)
    for style, listed in (("NoteMark", ["0.828"]), ("NoteMarkChild", ["0.828"]), ("NoteMarkLevel", ["0.828.1"])):
        runs = _run("Scored 0.828.") + _run("1", f'<w:rStyle w:val="{style}"/>') + _run(" Then")
        assert _listed(fidelity, runs, styles) == listed, style
    # The run's own alignment wins over its style's.
    assert _listed(fidelity, _run("Scored 0.828.") + _run("1", '<w:rStyle w:val="NoteMark"/><w:vertAlign w:val="baseline"/>'), styles) == ["0.828.1"]


def test_a_paragraph_style_set_raised_takes_its_runs_out_of_every_token(fidelity):
    document = _document()
    document.styles.element.append(_xml('<w:style w:type="paragraph" w:styleId="NoteLine"><w:name w:val="Note Line"/>'
                                        '<w:rPr><w:vertAlign w:val="subscript"/></w:rPr></w:style>'))
    styles = fidelity.style_marks(document)
    for style, listed in (("NoteLine", []), ("Normal", ["0.828"])):
        paragraph = _xml(f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>' + _run("Scored 0.828 here.") + "</w:p>")
        assert [value for _, _, value, _ in fidelity.listed_tokens(*fidelity.inventory_reading(paragraph, styles))] == listed, style


def test_a_raised_note_mark_in_a_docx_is_out_of_the_inventory_and_counted(fidelity, tmp_path):
    document = _document()
    document.paragraphs[3]._p.addnext(_xml("<w:p>" + _run("Rose to 8.") + _raised("1") + _run(" Scored 0.7531.") + _raised("2") + "</w:p>"))
    inventory = _inventory(fidelity, tmp_path, document)
    assert "8.1" not in _values(inventory) and "0.7531.2" not in _values(inventory) and _token(inventory, "0.7531")["form"] == "decimal"


@pytest.mark.parametrize("mark", ["strike", "dstrike", "vanish", "specVanish", "webHidden"])
def test_striking_or_hiding_a_figure_or_a_word_beside_it_is_drift(fidelity, mark):
    def context(figure: str = "", word: str = "") -> tuple[list[str], str]:
        paragraph = _xml("<w:p>" + _run("A gain of ") + _run("6.75", figure) + _run(" here", word) + _run(" today.") + "</w:p>")
        text, flags = fidelity.inventory_reading(paragraph, {})
        return [value for _, _, value, _ in fidelity.listed_tokens(text, flags)], fidelity.masked(text, flags)

    plain, figure, word = context(), context(figure=f"<w:{mark}/>"), context(word=f"<w:{mark}/>")
    # The figure is listed in all three (hidden and struck runs are read), and each mark gives another context.
    assert plain[0] == figure[0] == word[0] == ["6.75"]
    assert len({plain[1], figure[1], word[1]}) == 3 and plain[1] == "A gain of # here today."
    # A mark switched off is no mark.
    assert context(figure=f'<w:{mark} w:val="0"/>') == plain
    # A figure marked in part takes the mark: only its last digit struck or hidden is drift too.
    paragraph = _xml("<w:p>" + _run("A gain of ") + _run("6.7") + _run("5", f"<w:{mark}/>") + _run(" here") + _run(" today.") + "</w:p>")
    text, flags = fidelity.inventory_reading(paragraph, {})
    assert [value for _, _, value, _ in fidelity.listed_tokens(text, flags)] == ["6.75"]
    assert fidelity.masked(text, flags) not in (plain[1], word[1])


def test_a_struck_figure_and_a_struck_then_hidden_one_are_drift_in_the_inventory(fidelity, tmp_path):
    def build(document):
        document.paragraphs[3]._p.addnext(_xml("<w:p>" + _run("A gain of ") + _run("6.75") + _run(" here.") + "</w:p>"))

    def mark(name: str):
        def edit(document):
            paragraph = next(p for p in document.paragraphs if p.text.startswith("A gain of"))
            paragraph.runs[1]._r.get_or_add_rPr().append(_xml(f"<w:{name}></w:{name}>"))
        return edit

    before, struck = _baseline_and_edit(fidelity, tmp_path, build, mark("strike"))
    assert _values(before) == _values(struck)
    assert fidelity.inventory_differences(before, struck) == [f"{DOCX}:{_token(before, '6.75')['id']}", f"{DOCX}:{_token(struck, '6.75')['id']}"]
    _, hidden = _baseline_and_edit(fidelity, tmp_path, build, mark("vanish"))
    assert fidelity.inventory_differences(struck, hidden) == [f"{DOCX}:{_token(struck, '6.75')['id']}", f"{DOCX}:{_token(hidden, '6.75')['id']}"]


def _shown_once(document) -> list:
    """The body's blips whose picture part no other blip shows, in document order."""
    blips = list(document.element.body.iter(f"{{{A_NS}}}blip"))
    embeds = [blip.get(R_EMBED) for blip in blips]
    parts = [str(document.part.related_parts[embed].partname) for embed in embeds]
    return [blip for blip, part in zip(blips, parts, strict=True) if parts.count(part) == 1]


def test_a_reordered_picture_is_drift(fidelity, tmp_path, fresh, fresh_file):
    document = _document()
    first, second = _shown_once(document)[:2]
    parts = sorted(str(document.part.related_parts[blip.get(R_EMBED)].partname) for blip in (first, second))
    embeds = first.get(R_EMBED), second.get(R_EMBED)
    first.set(R_EMBED, embeds[1])
    second.set(R_EMBED, embeds[0])
    inventory = _inventory(fidelity, tmp_path, document)
    # The same parts and hashes, as b4ed56e's unordered set saw them; only their order differs.
    assert sorted(map(str, fresh["documents"][SYNTHESIS]["pictures"])) == sorted(map(str, inventory["documents"][SYNTHESIS]["pictures"]))
    names = fidelity.inventory_differences(fresh, inventory)
    # The ordered comparison names one or both (two adjacent pictures swapped pair one of them equal), and nothing else.
    assert names and set(names) <= {f"{DOCX}:picture:{part}" for part in parts}
    assert _gate(fidelity, inventory, fresh_file)[0] == fidelity.EXIT_INVENTORY


def test_a_picture_in_a_tracked_deletion_is_not_shown(fidelity):
    document = _document()
    blip = _shown_once(document)[0]
    part = str(document.part.related_parts[blip.get(R_EMBED)].partname)
    before = {key: [item["part"] for item in rows] for key, rows in fidelity.media_parts(document).items()}
    run = next(above for above in blip.iterancestors() if above.tag == f"{{{W_NS}}}r")
    deletion = _xml('<w:del w:id="92" w:author="fixture"></w:del>')
    run.addprevious(deletion)
    deletion.append(run)
    after = {key: [item["part"] for item in rows] for key, rows in fidelity.media_parts(document).items()}
    # Still hashed once, now among the parts no displayed picture shows (R75-03: in their own list); nothing else moves.
    assert before["pictures"].count(part) == 1 and before["unshown"] == [] and after["unshown"] == [part]
    assert after["pictures"] == [name for name in before["pictures"] if name != part]


def _one_picture(document) -> str:
    """The 2026 synthesis DOCX left with one displayed picture: every other drawing's run removed (their relationships and
    PNG parts stay), the remaining one pointed at the first PNG part by name. In v1's single list (the pictures, then the
    parts no picture displays, by name) that picture kept its row and its place when its drawing went: Codex's one-picture
    case (R75-03). Returns the part's name."""
    blips = list(document.element.body.iter(f"{{{A_NS}}}blip"))
    first = min(str(part.partname) for part in document.part.package.iter_parts() if part.content_type == "image/png")
    rel_id = next(rel_id for rel_id, rel in document.part.rels.items()
                  if not rel.is_external and str(rel.target_part.partname) == first)
    blips[0].set(R_EMBED, rel_id)
    kept = next(above for above in blips[0].iterancestors() if above.tag == f"{{{W_NS}}}r")
    for blip in blips[1:]:
        run = next(above for above in blip.iterancestors() if above.tag == f"{{{W_NS}}}r")
        if run is not kept and run.getparent() is not None:
            run.getparent().remove(run)
    return first


@pytest.mark.parametrize("how", ["removed", "deleted"])
def test_the_only_displayed_picture_removed_or_deleted_while_its_part_stays_is_drift(fidelity, tmp_path, how):
    # R75-03: the drawing of the only displayed picture removed (or marked as a tracked deletion) while its relationship
    # and PNG part stay. v1 listed the part in the same place with the same hash, so the gate passed; v2 keeps the
    # displayed pictures and the parts no picture displays apart, so it is exit 8. Restoring the reference is current again.
    document = _document()
    first = _one_picture(document)
    before = _inventory(fidelity, tmp_path, document)
    committed = tmp_path / "committed.json"
    fidelity.write_inventory(before, committed, "PD-101")
    assert _gate(fidelity, before, committed)[0] == fidelity.EXIT_OK
    shown = before["documents"][SYNTHESIS]
    assert [item["part"] for item in shown["pictures"]] == [first] and first not in {item["part"] for item in shown["unshown"]}
    blip = next(document.element.body.iter(f"{{{A_NS}}}blip"))
    run = next(above for above in blip.iterancestors() if above.tag == f"{{{W_NS}}}r")
    parent, index = run.getparent(), run.getparent().index(run)
    if how == "removed":
        parent.remove(run)
    else:
        deletion = _xml('<w:del w:id="93" w:author="fixture"></w:del>')
        run.addprevious(deletion)
        deletion.append(run)
    assert first in {str(part.partname) for part in document.part.package.iter_parts()}
    assert any(not rel.is_external and str(rel.target_part.partname) == first for rel in document.part.rels.values())
    after = _inventory(fidelity, tmp_path, document)
    gone = after["documents"][SYNTHESIS]
    assert gone["pictures"] == [] and first in {item["part"] for item in gone["unshown"]}
    # The hazard: the one v1 list is unchanged, the same rows in the same order.
    assert [*shown["pictures"], *shown["unshown"]] == [*gone["pictures"], *gone["unshown"]]
    names = fidelity.inventory_differences(before, after)
    assert {name for name in names if ":picture:" in name or ":unshown:" in name} == {f"{DOCX}:picture:{first}", f"{DOCX}:unshown:{first}"}
    assert _gate(fidelity, after, committed)[0] == fidelity.EXIT_INVENTORY
    # Control: the reference restored, the inventory is the committed one again and the gate passes.
    if how == "removed":
        parent.insert(index, run)
    else:
        deletion.addprevious(run)
        deletion.getparent().remove(deletion)
    restored = _inventory(fidelity, tmp_path, document)
    assert restored == before and _gate(fidelity, restored, committed)[0] == fidelity.EXIT_OK


def test_documents_pair_by_path_so_a_rename_with_a_value_change_names_both_paths_and_the_token(fidelity, tmp_path, fresh):
    document = _document()
    _replace(document.paragraphs[33], "4.74%", "4.75%")
    edited = copy.deepcopy(_inventory(fidelity, tmp_path, document))
    moved = next(item for item in edited["documents"] if item["path"] == OTHER_DOCX)
    moved["path"] = f"renamed/{OTHER_DOCX}"
    changed = list(dict.fromkeys([f"{DOCX}:{_token(fresh, '4.74%')['id']}", f"{DOCX}:{_token(edited, '4.75%')['id']}"]))
    # b4ed56e returned ["documents"] alone here, naming no changed figure.
    assert fidelity.inventory_differences(fresh, edited) == sorted([f"document:{OTHER_DOCX}", f"document:renamed/{OTHER_DOCX}"]) + changed


def _stale_copy(inventory: dict, before: bool) -> dict:
    """The inventory with a stale copy of the 2026 synthesis DOCX's block planted before or after the real one: one value
    changed to 9.99 and one token fewer (addendum E2, the lead's probe)."""
    edited = copy.deepcopy(inventory)
    stale = copy.deepcopy(edited["documents"][SYNTHESIS])
    stale["tokens"] = stale["tokens"][:-1]
    stale["tokens"][0]["value"] = "9.99"
    edited["documents"].insert(SYNTHESIS if before else SYNTHESIS + 1, stale)
    return edited


@pytest.mark.parametrize("before", [True, False], ids=["stale_copy_before", "stale_copy_after"])
def test_a_document_listed_twice_is_a_malformed_inventory_and_is_never_rewritten(fidelity, tmp_path, committed_inventory, fresh, before):
    # Addendum E2: with the documents paired by path (D4-07) the last copy stood in for the first, so a stale block planted before
    # the real one passed the gate, the append-only check and --write-inventory ("nothing appended"). A path listed twice is
    # now a malformed inventory, exit 2 with one line, and --write-inventory leaves the file as it was.
    path = tmp_path / "inventory.json"
    text = fidelity.inventory_json(_stale_copy(committed_inventory, before))
    path.write_text(text, encoding="utf-8", newline="\n")
    with pytest.raises(fidelity.FidelityError, match="a document path appears more than once"):
        _gate(fidelity, fresh, path)
    with pytest.raises(fidelity.FidelityError, match="a document path appears more than once"):
        fidelity.write_inventory(fresh, path, "PD-101")
    assert fidelity.main(["--write-inventory", "--authority", "PD-101", "--inventory", str(path)]) == fidelity.EXIT_USAGE
    assert path.read_text(encoding="utf-8") == text
    # Control: the same inventory without the stale copy is current.
    path.write_text(fidelity.inventory_json(committed_inventory), encoding="utf-8", newline="\n")
    assert _gate(fidelity, fresh, path)[0] == fidelity.EXIT_OK


def test_a_changed_order_of_the_docx_is_drift(fidelity, tmp_path, committed_inventory, fresh):
    # Addendum E2: pairing by path (D4-07) no longer saw a reordered document list; b4ed56e named it "documents". Now the order of
    # the DOCX both sides hold is compared too.
    edited = copy.deepcopy(committed_inventory)
    edited["documents"].reverse()
    assert fidelity.inventory_differences(edited, fresh) == ["documents"]
    path = tmp_path / "inventory.json"
    path.write_text(fidelity.inventory_json(edited), encoding="utf-8")
    code, message = _gate(fidelity, fresh, path)
    assert code == fidelity.EXIT_INVENTORY and "differ from a fresh run: documents " in message
    # Control: a rename keeps the others' order, so it names its two paths and not "documents" (D4-07).
    renamed = copy.deepcopy(committed_inventory)
    renamed["documents"][0]["path"] = "renamed/" + renamed["documents"][0]["path"]
    assert "documents" not in fidelity.inventory_differences(renamed, fresh)


def _register_copy(tmp_path: Path, change) -> Path:
    register = json.loads(fidelity_register().read_text(encoding="utf-8"))
    change(register)
    path = tmp_path / "register.json"
    path.write_text(json.dumps(register), encoding="utf-8")
    return path


def fidelity_register() -> Path:
    return REPO_ROOT / "docs" / "evaluation" / "phase11" / "source_fidelity_register_v2.json"


def _corrupt_zip(tmp_path: Path) -> Path:
    data = (REPO_ROOT / DOCX).read_bytes()
    assert data[:4] == b"PK\x03\x04"
    path = tmp_path / "corrupt.docx"
    path.write_bytes(b"PK\x03\x05" + data[4:])  # the central directory is intact, the first local header is not
    return path


def _cli_fault(name: str, fidelity, tmp_path: Path, monkeypatch, fresh) -> list[str]:
    """The argv whose run meets the named fault, with what the fault needs set up."""
    import subprocess

    if name == "OSError":  # a missing register
        return ["--require-zero", "--register", str(tmp_path / "missing.json")]
    if name == "ValueError":  # a register that is not UTF-8
        (tmp_path / "register.json").write_bytes(b"\xff\xfe{}")
        return ["--require-zero", "--register", str(tmp_path / "register.json")]
    if name == "KeyError":  # an entry without its location
        return ["--require-zero", "--register", str(_register_copy(tmp_path, lambda r: r["entries"][0].pop("location")))]
    if name == "TypeError":  # an entry whose location is not an object
        return ["--require-zero", "--register", str(_register_copy(tmp_path, lambda r: r["entries"][0].update(location=5)))]
    if name == "AttributeError":  # an entry that is not an object
        return ["--require-zero", "--register", str(_register_copy(tmp_path, lambda r: r["entries"].append(5)))]
    if name == "ArithmeticError":  # addendum E1's backstop: a source value Decimal cannot read, past the register check
        monkeypatch.setattr(fidelity, "check_register", lambda register: None)
        return ["--require-zero", "--register", str(_register_copy(tmp_path, lambda r: r["entries"][0].update(source_value="n/a")))]
    if name == "SubprocessError":  # git timing out while the gate reads its base
        real = subprocess.run

        def run(args, **kwargs):
            if list(args[:2]) == ["git", "rev-parse"]:
                raise subprocess.TimeoutExpired(args, kwargs.get("timeout"))
            return real(args, **kwargs)

        monkeypatch.setattr(fidelity, "compute_inventory", lambda **kwargs: fresh)
        monkeypatch.setattr(subprocess, "run", run)
        return ["--require-inventory-current", "--base-ref", "HEAD"]
    real_compute = fidelity.compute
    if name == "BadZipFile":
        path = _corrupt_zip(tmp_path)
    elif name == "PackageNotFoundError":
        path = tmp_path / "not-a-docx.docx"
        path.write_text("plain text", encoding="utf-8")
    else:  # XMLSyntaxError: a DOCX whose main part is not XML
        import zipfile

        path = tmp_path / "broken.docx"
        with zipfile.ZipFile(REPO_ROOT / DOCX) as source, zipfile.ZipFile(path, "w") as target:
            for item in source.infolist():
                target.writestr(item, b"<w:document" if item.filename == "word/document.xml" else source.read(item))
    monkeypatch.setattr(fidelity, "compute", lambda **kwargs: real_compute(docx_paths={DOCX: path}, **kwargs))
    return ["--require-zero"]


# Each class main maps to exit 2 (D4-05), and the class of the fault its case raises.
CLI_FAULTS = {"OSError": "FileNotFoundError", "ValueError": "UnicodeDecodeError", "KeyError": "KeyError", "TypeError": "TypeError",
              "AttributeError": "AttributeError", "SubprocessError": "TimeoutExpired", "BadZipFile": "BadZipFile",
              "PackageNotFoundError": "PackageNotFoundError", "XMLSyntaxError": "XMLSyntaxError", "ArithmeticError": "InvalidOperation"}


@pytest.mark.parametrize("name", list(CLI_FAULTS))
def test_any_other_fault_of_the_cli_is_exit_2_with_one_line(fidelity, tmp_path, monkeypatch, capsys, fresh, name):
    argv = _cli_fault(name, fidelity, tmp_path, monkeypatch, fresh)
    capsys.readouterr()
    assert fidelity.main(argv) == fidelity.EXIT_USAGE, name
    captured = capsys.readouterr()
    lines = captured.err.strip().splitlines()
    # b4ed56e let each escape: a traceback and exit 1, which is also --check's "differs" code.
    assert len(lines) == 1 and lines[0].startswith(f"source fidelity: {CLI_FAULTS[name]}") and "Traceback" not in captured.err, captured.err


# Addendum E1 (the lead's addendum to 4631b39): a number entry's source_value Decimal cannot read ('n/a', '0,828', '')
# raised decimal.InvalidOperation, an ArithmeticError D4-05 did not map, so a traceback and exit 1 (--check's "differs"
# code); a JSON number or one Decimal reads after stripping ('0.828 ') was taken as the value, so a malformed register
# was reported as a DOCX mismatch (exit 7, 1 under --check, 8 under --require-inventory-current). Now the register is
# malformed: exit 2 with one line, in every mode, before any DOCX is read.
NOT_A_PLAIN_DECIMAL = {"n_a": "n/a", "decimal_comma": "0,828", "empty": "", "trailing_space": "0.828 ", "json_number": 0.828,
                       "null": None}
REGISTER_MODES = ("require_zero", "check", "require_inventory_current")


def _register_mode_argv(fidelity, mode: str, register: Path) -> list[str]:
    if mode == "check":
        return ["--check", str(fidelity.DEFAULT_REPORT), "--register", str(register)]
    return [f"--{mode.replace('_', '-')}", "--register", str(register)]


@pytest.mark.parametrize("mode", REGISTER_MODES)
@pytest.mark.parametrize("value", list(NOT_A_PLAIN_DECIMAL.values()), ids=list(NOT_A_PLAIN_DECIMAL))
def test_a_number_entry_whose_source_value_is_not_a_plain_decimal_string_is_a_malformed_register(fidelity, tmp_path, capsys,
                                                                                                  mode, value):
    def change(register: dict) -> None:
        number = next(entry for entry in register["entries"] if entry["kind"] == "number")
        number["source_value"] = value

    argv = _register_mode_argv(fidelity, mode, _register_copy(tmp_path, change))
    capsys.readouterr()
    assert fidelity.main(argv) == fidelity.EXIT_USAGE, (mode, value)
    captured = capsys.readouterr()
    assert captured.err.strip().splitlines() == [
        "source fidelity: malformed register: quen-external-sensitivity: a number entry's source_value is a plain decimal "
        "string"], captured.err
    assert "Traceback" not in captured.err and captured.out == ""
    # Control: the committed register's values ("0.828", "1.143", ...) pass the check (each mode's run of the committed
    # register is tested above: the report, the inventory and --require-zero are current).
    fidelity.check_register(json.loads(fidelity_register().read_text(encoding="utf-8")))


@pytest.mark.parametrize(("kind", "value"), [("absent_phrase", ""), ("absent_phrase", "   "), ("absent_phrase", None),
                                             ("bound_statement", ""), ("bound_statement", 0.4), ("bound_statement", ["GEA"])],
                         ids=["phrase_empty", "phrase_blank", "phrase_null", "statement_empty", "statement_number",
                              "statement_list"])
def test_a_text_entry_whose_source_value_is_not_a_non_empty_string_is_a_malformed_register(fidelity, tmp_path, capsys, kind,
                                                                                            value):
    # Addendum E1: an absent phrase's or a bound statement's source_value is text the report repeats; it is a non-empty
    # string too.
    def change(register: dict) -> None:
        next(entry for entry in register["entries"] if entry["kind"] == kind)["source_value"] = value

    register = json.loads(fidelity_register().read_text(encoding="utf-8"))
    name = next(entry for entry in register["entries"] if entry["kind"] == kind)["id"]
    label = {"absent_phrase": "an absent phrase's", "bound_statement": "a bound statement's"}[kind]
    capsys.readouterr()
    assert fidelity.main(["--require-zero", "--register", str(_register_copy(tmp_path, change))]) == fidelity.EXIT_USAGE
    assert capsys.readouterr().err.strip().splitlines() == [
        f"source fidelity: malformed register: {name}: {label} source_value is a non-empty string"]


def test_git_lists_the_docx_once_per_root_nul_separated_with_a_timeout(fidelity, tmp_path, monkeypatch, capsys):
    import os
    import subprocess

    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (tmp_path / "gitconfig").write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"})
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env)
    name = "caf\u00e9 notes, v2.docx"  # a space, a comma and a non-ASCII letter: git quotes it without -z
    (repo / name).write_bytes(b"x")
    (repo / "sub" / "b.docx").write_bytes(b"y")
    (repo / "c.txt").write_bytes(b"z")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    real, calls = subprocess.run, []

    def counting(args, **kwargs):
        calls.append((list(args), kwargs.get("timeout")))
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting)
    assert fidelity.tracked_docx(repo) == sorted([name, "sub/b.docx"]) == fidelity.tracked_docx(repo)
    assert calls == [(["git", "ls-files", "-z", "--", "*.docx"], 120)]  # once per root

    def raising(error):
        def run(args, **kwargs):
            raise error(args, kwargs["timeout"]) if error is subprocess.TimeoutExpired else error(2, "not found")
        return run

    for error, message in ((subprocess.TimeoutExpired, "timed out after 120 s"), (FileNotFoundError, "could not run")):
        monkeypatch.setattr(subprocess, "run", raising(error))
        with pytest.raises(fidelity.FidelityError, match=message):
            fidelity.tracked_docx(tmp_path / message.replace(" ", "-"))
    # From the CLI, with the repository's own listing not yet cached: exit 2, never a traceback.
    monkeypatch.setattr(fidelity, "_TRACKED", {})
    monkeypatch.setattr(subprocess, "run", raising(subprocess.TimeoutExpired))
    capsys.readouterr()
    assert fidelity.main(["--require-inventory-current"]) == fidelity.EXIT_USAGE
    assert capsys.readouterr().err.strip() == "source fidelity: git ls-files timed out after 120 s"


# ============================================================================================ C8: the content gates in CI
# E25 and plan L (L1790): the three content gates are required steps of the api-and-evaluation job, in order, each naming
# its v2 paths. What this proves: the mechanism runs on every pull request, against the base its event names (D4-01). What
# it cannot prove: AC-11-3 (Q-11 is open), or that GitHub fills the event fields (the CI run is the evidence).

CHECK_STEP = ("python scripts/check_source_fidelity.py --check docs/evaluation/phase11/source_fidelity_report_v2.json "
              "--register docs/evaluation/phase11/source_fidelity_register_v2.json")
INVENTORY_STEP = ("python scripts/check_source_fidelity.py --require-inventory-current "
                  '--inventory docs/evaluation/phase11/numeric_inventory_v1.json "${BASE_ARGS[@]}"')
ZERO_STEP = "python scripts/check_source_fidelity.py --require-zero --register docs/evaluation/phase11/source_fidelity_register_v2.json"
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _yaml(path: Path) -> dict:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _ci_steps() -> list[dict]:
    return _yaml(CI)["jobs"]["api-and-evaluation"]["steps"]


def _step_index(steps: list[dict], command: str) -> int:
    found = [index for index, step in enumerate(steps) if command in str(step.get("run", "")).splitlines()]
    assert len(found) == 1, (command, found)
    return found[0]


def _comment_above(lines: list[str], index: int) -> list[str]:
    above = index
    while above > 0 and lines[above - 1].lstrip().startswith("#"):
        above -= 1
    return [line.strip() for line in lines[above:index]]


def test_ci_runs_the_three_fidelity_gates_in_order_with_v2_paths():
    steps = _ci_steps()
    check, inventory, zero = (_step_index(steps, command) for command in (CHECK_STEP, INVENTORY_STEP, ZERO_STEP))
    assert check + 1 == inventory and inventory + 1 == zero
    # Fence 7: after the golden-set gate and before the residual report, so outside the "stays readable" chain and not
    # between the payload capture and the invariance harness.
    golden = next(i for i, step in enumerate(steps) if "scripts/run_golden_set.py --check" in str(step.get("run", "")))
    residual = next(i for i, step in enumerate(steps) if "scripts/run_v3_residual_report.py --check" in str(step.get("run", "")))
    assert golden + 1 == check and zero + 1 == residual
    text = CI.read_text(encoding="utf-8")
    assert text.count("check_source_fidelity.py") == 3 and "phase7/source_fidelity_report_v1.json" not in text
    # Each new step's comment block begins "# Phase 11 (content):" (fence 7).
    lines = text.splitlines()
    env = [i for i, line in enumerate(lines) if line == "      - env:" and INVENTORY_STEP in "\n".join(lines[i:i + 10])]
    zero_line = [i for i, line in enumerate(lines) if line == "      - run: " + ZERO_STEP]
    assert len(env) == 1 and len(zero_line) == 1
    for index in (env[0], zero_line[0]):
        comment = _comment_above(lines, index)
        assert comment and comment[0].startswith("# Phase 11 (content):"), comment


def test_the_inventory_step_compares_with_the_base_its_event_names():
    # D4-01: a pull request's base commit, the commit before a push to main (none or all zeros: no comparison), main's tip
    # on any other push; fetched by commit before the gate. No new permission, action or secret; the event values reach the
    # script through the environment only.
    steps = _ci_steps()
    step = steps[_step_index(steps, INVENTORY_STEP)]
    assert step["env"] == {"EVENT": "${{ github.event_name }}", "GIT_REF": "${{ github.ref }}",
                           "PR_BASE_SHA": "${{ github.event.pull_request.base.sha }}", "PUSH_BEFORE_SHA": "${{ github.event.before }}"}
    assert set(step) == {"env", "run"} and "${{" not in step["run"]
    assert step["run"].splitlines() == [
        'case "$EVENT:$GIT_REF" in pull_request:*) BASE="$PR_BASE_SHA" ;; push:refs/heads/main) BASE="$PUSH_BEFORE_SHA" ;; *) BASE=main ;; esac',
        "BASE_ARGS=()",
        'case "$BASE" in ""|0000000000000000000000000000000000000000) ;; *) git fetch --no-tags --depth=1 origin "$BASE"; '
        "BASE_ARGS=(--base-ref FETCH_HEAD) ;; esac",
        INVENTORY_STEP]
    workflow = _yaml(CI)
    assert workflow["permissions"] == {"contents": "read"} and "permissions" not in workflow["jobs"]["api-and-evaluation"]


# (event, ref, pull request base sha, push "before" sha, the base fetched or None). D4-01.
BASE_CASES = {
    "a pull request: its base commit": ("pull_request", "refs/pull/75/merge", "1" * 40, "", "1" * 40),
    "a push to main: the commit before it": ("push", "refs/heads/main", "", "2" * 40, "2" * 40),
    "the first push to main: no comparison": ("push", "refs/heads/main", "", "0" * 40, None),
    "a push to main without a before: no comparison": ("push", "refs/heads/main", "", "", None),
    "a push to another branch: main's tip": ("push", "refs/heads/phase11/x", "", "2" * 40, "main"),
    "another event: main's tip": ("workflow_dispatch", "refs/heads/main", "", "", "main"),
}


@pytest.mark.parametrize("name", list(BASE_CASES))
def test_the_inventory_step_fetches_the_base_its_event_names_under_bash(name):
    # The step's own run, under the bash options GitHub uses, with git and python as functions that print their call.
    import os
    import shutil
    import subprocess

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash on this host; CI runs the step under bash")
    event, ref, pr_base, before, base = BASE_CASES[name]
    steps = _ci_steps()
    run = steps[_step_index(steps, INVENTORY_STEP)]["run"]
    stubs = 'git() { echo "git $*"; }\npython() { echo "python $*"; }\n'
    env = {**os.environ, "EVENT": event, "GIT_REF": ref, "PR_BASE_SHA": pr_base, "PUSH_BEFORE_SHA": before}
    done = subprocess.run([bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", stubs + run], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    gate = ("python scripts/check_source_fidelity.py --require-inventory-current "
            "--inventory docs/evaluation/phase11/numeric_inventory_v1.json")
    expected = [gate] if base is None else [f"git fetch --no-tags --depth=1 origin {base}", gate + " --base-ref FETCH_HEAD"]
    assert done.stdout.splitlines() == expected


def test_the_report_keeps_ac_11_3_pending_with_q11_open(fidelity):
    report = json.loads(fidelity.DEFAULT_REPORT.read_text(encoding="utf-8"))
    assert report["ac_11_3"] == "pending" and report == fidelity.compute()
    assert len(report["ac_11_3_open"]) == 1 and report["ac_11_3_open"][0].startswith("Q-11:")
    assert "DI-105" in report["ac_11_3_open"][0] and "DI-179" in report["ac_11_3_open"][0]
    # The comment text with its line breaks and "#" markers folded away.
    text = " ".join(" ".join(line.strip().removeprefix("#") for line in CI.read_text(encoding="utf-8").splitlines()).split())
    assert "--require-zero (exit 7 on a mismatch) proves the registered entries only" in text
    assert "so AC-11-3 stays pending (DI-105, DI-179)" in text
    assert "a push to main, the commit before the push (github.event.before;" in text  # D4-01
    assert "any other push, main's tip, so a branch behind main can fail, and the message says so" in text
    for path in (REPO_ROOT / "docs" / "evaluation" / "phase11").glob("*"):
        flat = " ".join(path.read_text(encoding="utf-8").split())
        assert '"ac_11_3": "met"' not in flat and "AC-11-3 is met" not in flat and "AC-11-3 passed" not in flat, path.name


def test_require_zero_says_it_proves_the_registered_entries_only(fidelity, capsys):
    # The CI step's own output: a pass names the registered entries and AC-11-3's state, never "zero DOCX mismatches"
    # (not established over the 12 DOCX: Q-11; DI-105, DI-179).
    assert fidelity.main(["--require-zero"]) == fidelity.EXIT_OK
    out = capsys.readouterr().out
    assert out == "source fidelity: 0 mismatches among the registered entries; AC-11-3 pending (1 open)\n"
    assert "zero DOCX mismatches" not in out


# --- C11: the slice 11-B records (the Phase 11 spec's 11-B parts, the changed-file record, the test strategy) ---


PHASE11_SPEC = REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md"
CHANGED_FILES_11B = REPO_ROOT / "docs" / "architecture" / "phase11b_changed_files.json"
TEST_STRATEGY = REPO_ROOT / "docs" / "testing" / "test-strategy.md"
# The design's slice 11-B file list (p11_design.txt L866-873, as build plan section 3 states it). A changed file outside it
# names an SC-11B row of the spec whose conflict cell names it in backticks.
DESIGN_LIST_11B = (
    "scripts/check_source_fidelity.py", "docs/evaluation/phase11/source_fidelity_register_v2.json",
    "docs/evaluation/phase11/source_fidelity_report_v2.json", ".github/workflows/ci.yml",
    "apps/api/app/services/transcript_contract.py", "apps/api/app/services/transcripts.py",
    "apps/api/app/services/transcripts_legacy_curated.py", "apps/api/app/services/retrieval_legacy_p1.py",
    "apps/api/app/core/near_duplicates.py", "apps/api/app/schemas.py", "apps/api/app/services/content_assembler.py",
    "apps/api/app/api/routes/assets.py", "apps/api/app/core/corpus_governance.py", "scripts/validate_corpus.py",
    "transcripts/README.md", "apps/frontend/src/components/video-panel.tsx", "apps/frontend/src/lib/types.ts",
    "apps/api/tests/test_deployment_artifacts.py", "apps/api/tests/test_phase7_acceptance.py",
)
SC_ROW_11B = re.compile(r"^\| (SC-11B-(\d+)) \| (.+?) \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
# A sentence or cell that says AC-11-3 or AC-11-4 is done (fence 1): one of D6-01's verbs (passed, met, satisfied,
# achieved, fulfilled, done, complete, completed, closed, holds, passes) after an AC id, before the sentence or cell ends
# and before the next AC id. "pending", "unmet" and "not established" are not claims. Nor is a verb that a negation
# governs ("is not met", "has never passed", "no longer holds", "isn't done", "is not yet met", "cannot be met"), one in
# an infinitive or after a modal ("is yet to be met", "will be met", "must be met"), one in an until-clause ("remains
# pending until it is met"), or an AC id after "neither" or "nor" (addendum E5). Every AC id is scanned, and every verb
# in its span, so a negation elsewhere in the sentence excuses nothing.
AC_ID_11B = re.compile(r"\bAC-11-[34]\b")
CLAIM_VERB_11B = re.compile(r"\b(?:passed|met|satisfied|achieved|fulfilled|done|complete|completed|closed|holds|passes)\b",
                            re.IGNORECASE)
SPAN_END_11B = re.compile(r"[.\n|]")
# What may stand between a governing negation and its verb.
_VERB_GROUP_11B = r"(?:\s+(?:yet|been|be|fully|ever|always))*\s*$"
# Each rule matches the span from the AC id to a verb when that verb is no claim (addendum E5: one mutation each).
NOT_A_CLAIM_11B = {
    "negation": re.compile(r"(?:\b(?:not|never|no longer)\b|n't)" + _VERB_GROUP_11B, re.IGNORECASE),
    "cannot": re.compile(r"\bcannot" + _VERB_GROUP_11B, re.IGNORECASE),
    "to be": re.compile(r"\bto\s+be\s*$", re.IGNORECASE),
    "modal": re.compile(r"\b(?:will|must|shall|would|should|could|may|might|can)\s+(?:not\s+)?(?:yet\s+)?(?:be|have\s+been)\s*$",
                        re.IGNORECASE),
    "until": re.compile(r"\buntil\b[^,;:]*$", re.IGNORECASE),
}
NEITHER_NOR_11B = re.compile(r"\b(?:neither|nor)\s+$", re.IGNORECASE)
# The unnumbered row forms (the phase, then "n") are joined at import, so this module never holds them itself: a shipped
# Python source must cite a real row or none (test_phase11_web_vitals.py).
UNNUMBERED_11B = tuple(prefix + "n" for prefix in ("SC-11B-", "PD-11-", "DI-11-"))
PLACEHOLDER_11B = re.compile(r"\b(?:" + "|".join(UNNUMBERED_11B) + r"|PD-1nn|DI-1nn|TBD)\b")
# The 2026 video (Q-10, unbound) by each identifier the manifest holds, and its plan label.
V06_IDENTIFIERS = ("quantum-computing-and-artificial-intelligence-2026", "Quantum Computing and Artificial Intelligence 2026",
                   "569fa7f26924e094fc1b911359399f5e23131dae0502cd0d225f2fb058c529cd", "V06")
# What the API image or the frontend ships about media text, and the record of the approved videos' facts; every
# transcripts/**/*.json file is read too, and the served course and lesson bodies are built live (D6-03).
SERVED_MEDIA_TEXT = ("corpus/public/media_text_state.json", "transcripts/README.md", "apps/frontend/src/lib/media-text.ts",
                     "apps/frontend/src/components/video-panel.tsx", "docs/evaluation/phase11/media_text_facts_v1.json")
# D6-04: what slice 11-B wrote, which is all its record guards read, so a later slice's own edit to a shared file never
# fails an 11-B guard. Its new files are read whole, and so are the two transcripts files it rewrote (design E12);
# in a shared Markdown file, each block (a table row, or a run of non-blank lines) that names 11-B or one of its ids, with
# the spec's 11-B blocks and rows and the test strategy's 11-B subsection; in ci.yml, its "# Phase 11 (content):" comments.
# The git comparison on a pull-request run checks that this list is the record's files absent at the merge base (D6-02).
NEW_FILES_11B = (
    "apps/api/app/services/transcript_contract.py", "apps/api/app/services/transcripts_legacy_curated.py",
    "apps/api/tests/test_phase11_catalogue.py", "apps/api/tests/test_phase11_content_fidelity.py",
    "apps/api/tests/test_phase11_transcripts.py", "apps/frontend/src/lib/media-text.ts",
    "apps/frontend/tests/media-text.integration.test.ts", "corpus/public/media_text_state.json",
    "docs/architecture/phase11b_changed_files.json", "docs/evaluation/phase11/README.md",
    "docs/evaluation/phase11/media_text_facts_v1.json", "docs/evaluation/phase11/numeric_inventory_v1.json",
    "docs/evaluation/phase11/source_fidelity_register_v2.json", "docs/evaluation/phase11/source_fidelity_report_v2.json",
)
REWRITTEN_11B = ("transcripts/README.md", "transcripts/_example.chapter-transcript.json")
MARK_11B = re.compile(r"\b11-B\b|\bSC-11B-\d+|\bPD-(?:99|10[0-6])\b|\bDI-(?:17[4-9]|180)\b|\bR75-\d\d\b|\bD[1-7]-0\d\b")
# Addendum E7 (a): a shared block's sentences and ;-separated clauses; only those that match MARK_11B are 11-B's.
CLAUSE_11B = re.compile(r"(?<=[.!?])\s+|;\s*")
OWN_TEST_MODULES_11B = ("apps/api/tests/test_phase11_transcripts.py", "apps/api/tests/test_phase11_catalogue.py",
                        "apps/api/tests/test_phase11_content_fidelity.py")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _record_11b() -> dict:
    return json.loads(_text(CHANGED_FILES_11B))


def _slice_11b_text(spec: str) -> str:
    """Every part of the spec slice 11-B wrote: each block that starts with "**Slice 11-B" at the start of a line, up to the
    next slice's block or the next heading, and its rows of sections 1, 7, 12 and 14."""
    parts = re.findall(r"(?ms)^\*\*Slice 11-B\b.*?(?=^\*\*Slice 11-|^#{2,3} |\Z)", spec)
    rows = [line for line in spec.splitlines()
            if re.match(r"\| (?:11-B\b|SC-11B-\d+ |PD-(?:99|10[0-6]) |DI-(?:17[4-9]|180) |AC-11-[34] )", line)]
    return "\n".join(parts + rows)


def _strategy_11b(strategy: str) -> str:
    """The test strategy's 11-B subsection, up to the next heading or the exit gate (D6-04: a later slice's subsection
    after it is its own), and the AC-11-3 and AC-11-4 rows of the acceptance map."""
    section = strategy.split("### Slice 11-B: new tests, changed existing tests and mutation checks", 1)[1]
    rows = [line for line in strategy.splitlines() if line.startswith(("| AC-11-3 |", "| AC-11-4 |"))]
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


def _ci_blocks_11b(text: str) -> list[str]:
    """ci.yml's comment blocks that begin "# Phase 11 (content):", each up to its first line that is not a comment."""
    blocks, run = [], None
    for line in text.splitlines():
        comment = line.strip().startswith("#")
        if comment and line.strip().startswith("# Phase 11 (content):"):
            if run:
                blocks.append("\n".join(run))
            run = [line]
        elif comment and run is not None:
            run.append(line)
        elif run is not None:
            blocks.append("\n".join(run))
            run = None
    return blocks


def _written_11b(path: str, text: str) -> str:
    """What slice 11-B wrote in a changed file (D6-04): a new or rewritten file whole; in shared Markdown the sentences and
    ;-separated clauses of its blocks that name 11-B or one of its ids (addendum E7 (a); 4631b39 read each such block
    whole), with the spec's 11-B parts and the strategy's 11-B subsection whole; in ci.yml its "# Phase 11 (content):"
    comments; nothing of any other shared file (a shared test module's 11-B tests are read by _texts_11b)."""
    if path in NEW_FILES_11B or path in REWRITTEN_11B:
        return text
    if path.endswith(".md"):
        own = [clause for block in _blocks(text) for clause in CLAUSE_11B.split(block) if MARK_11B.search(clause)]
        if path == PHASE11_SPEC.relative_to(REPO_ROOT).as_posix():
            own.insert(0, _slice_11b_text(text))
        if path == TEST_STRATEGY.relative_to(REPO_ROOT).as_posix():
            own.insert(0, _strategy_11b(text))
        return "\n\n".join(own)
    if path == CI.relative_to(REPO_ROOT).as_posix():
        return "\n".join(_ci_blocks_11b(text))
    return ""


def _ac_claim_11b(text: str) -> str | None:
    """The first claim that AC-11-3 or AC-11-4 is done, read over whitespace-folded text (D6-01; addendum E5): from each AC
    id, each verb before the sentence or cell ends and before the next AC id, unless a NOT_A_CLAIM_11B rule matches the
    span up to it; an AC id after "neither" or "nor" claims nothing."""
    folded = " ".join(text.split())
    ids = list(AC_ID_11B.finditer(folded))
    for index, found in enumerate(ids):
        if NEITHER_NOR_11B.search(folded[:found.start()]):
            continue
        end = SPAN_END_11B.search(folded, found.end())
        stop = min(end.start() if end else len(folded), ids[index + 1].start() if index + 1 < len(ids) else len(folded))
        span = folded[found.end():stop]
        for verb in CLAIM_VERB_11B.finditer(span):
            if not any(rule.search(span[:verb.start()]) for rule in NOT_A_CLAIM_11B.values()):
                return folded[found.start():found.end() + verb.end()]
    return None


def _changed_file_problems_11b(record: dict, spec: str) -> list[str]:
    rows = {match.group(1): match.group(3) for match in SC_ROW_11B.finditer(spec)}
    problems = []
    paths = [entry["path"] for entry in record["files"]]
    if paths != sorted(set(paths)):
        problems.append("the paths are not sorted and unique")
    for own in (CHANGED_FILES_11B, PHASE11_SPEC):
        if own.relative_to(REPO_ROOT).as_posix() not in paths:
            problems.append(f"the record does not list {own.relative_to(REPO_ROOT).as_posix()}")
    for entry in record["files"]:
        path, source = entry["path"], entry["source"]
        if source == "design list":
            if path not in DESIGN_LIST_11B:
                problems.append(f"{path}: not in the design list and names no SC row")
        elif source not in rows:
            problems.append(f"{path}: {source} is not an SC-11B row of the spec")
        elif path not in re.findall(r"`([^`]+)`", rows[source]):
            problems.append(f"{path}: {source} does not name it")
    return problems


def test_every_11b_changed_file_is_in_the_design_list_or_has_an_sc_row():
    # Build plan C11: the dated record names every changed file with the design list or the SC-11B row that admits it,
    # and the branch point and the merge comparison base separately. No git call: the record is the dated list.
    record, spec = _record_11b(), _text(PHASE11_SPEC)
    assert record["slice"] == "11-B" and record["base"] == "1ca74df4" and record["branch"] == "phase11/11-B-content-fidelity"
    assert re.fullmatch(r"[0-9a-f]{7,40}", record["merge_comparison_base"]) and record["merge_comparison_base"] != record["base"]
    assert _changed_file_problems_11b(record, spec) == []
    numbers = [int(match.group(2)) for match in SC_ROW_11B.finditer(spec)]
    assert numbers == list(range(1, 24)), numbers
    assert f"`docs/architecture/phase11b_changed_files.json` ({len(record['files'])} paths)" in spec
    # Control: a file outside the design list with no SC row, a deleted SC row and a row that does not name the file fail.
    planted = {**record, "files": sorted([*record["files"], {"path": "zz/outside.py", "source": "design list"}],
                                         key=lambda entry: entry["path"])}
    assert any("zz/outside.py" in problem for problem in _changed_file_problems_11b(planted, spec))
    without = "\n".join(line for line in spec.splitlines() if not line.startswith("| SC-11B-14 |"))
    assert any("SC-11B-14 is not an SC-11B row" in problem for problem in _changed_file_problems_11b(record, without))
    renamed = {**record, "files": [entry if entry["source"] != "SC-11B-6" else {**entry, "source": "SC-11B-7"}
                                   for entry in record["files"]]}
    assert any("does not name it" in problem for problem in _changed_file_problems_11b(renamed, spec))


def _git_11b(*args: str, root: Path = REPO_ROOT):
    import subprocess

    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=120)


REQUIRE_BASE_11B = "QCAI_REQUIRE_BASE_COMPARISON"


def _head_11b(root: Path = REPO_ROOT) -> str:
    """The branch under test: on GitHub's merge ref HEAD is detached and GITHUB_HEAD_REF names the pull request's branch;
    elsewhere the checkout's own branch, or "" for a detached HEAD."""
    import os

    return os.environ.get("GITHUB_HEAD_REF", "") or _git_11b("symbolic-ref", "--quiet", "--short", "HEAD", root=root).stdout.strip()


def _base_comparison_required_11b(root: Path = REPO_ROOT, branch: str | None = None) -> bool:
    """Whether this run must compare the record with git instead of skipping (the lead's addendum E6): the job sets
    QCAI_REQUIRE_BASE_COMPARISON=1 (CI's api-and-evaluation job, which checks out the whole history) and this is a
    pull_request run of 11-B's own branch. There a base that is not fetched, or shallow, fails; elsewhere it stays a skip
    (the Postgres jobs at depth 1, push runs, a later slice's pull request, a workstation)."""
    import os

    if os.environ.get(REQUIRE_BASE_11B) != "1" or os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return False
    return bool(os.environ.get("GITHUB_BASE_REF")) and _head_11b(root) == (branch or _record_11b()["branch"])


def _pull_request_base_11b(root: Path = REPO_ROOT, branch: str | None = None) -> tuple[str | None, str]:
    """The base commit of a pull-request run of 11-B's own branch (GITHUB_BASE_REF set, the head 11-B's branch, and the
    base fetched with history shared with HEAD), or None and why the comparison is skipped (D6-02). The record is 11-B's
    alone: a later slice's pull request changes other files, so its run is never compared with it (D6-04)."""
    import os

    branch = branch or _record_11b()["branch"]
    name = os.environ.get("GITHUB_BASE_REF", "")
    if not name:
        return None, "GITHUB_BASE_REF is not set: not a pull-request run, so the record is not compared with git"
    head = _head_11b(root)
    if head != branch:
        return None, f"the head is {head or 'a detached commit'}, not {branch}: the record is that branch's, so it is not compared"
    for ref in (f"refs/remotes/origin/{name}", f"refs/heads/{name}"):
        found = _git_11b("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", root=root)
        if found.returncode == 0:
            if _git_11b("merge-base", found.stdout.strip(), "HEAD", root=root).returncode != 0:
                return None, f"the base {name} shares no fetched history with HEAD (a shallow checkout): not compared"
            return found.stdout.strip(), ""
    return None, f"the base {name} is not fetched in this checkout: not compared"


def test_the_record_comparison_runs_only_where_the_base_is_fetched_and_says_why_not(tmp_path, monkeypatch):
    # D6-02: no GITHUB_BASE_REF, a base not fetched, a shallow checkout and a head that is not the record's branch (a
    # later slice's pull request, D6-04) each skip with their reason; a fetched base with shared history is compared.
    import os
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    (home / "gitconfig").write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home), "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"})

    def git(root: Path, *args: str) -> str:
        completed = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, timeout=60)
        assert completed.returncode == 0, (args, completed.stderr)
        return completed.stdout.strip()

    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    for name in ("one", "two"):
        (origin / f"{name}.txt").write_text(name, encoding="utf-8")
        git(origin, "add", "-A")
        git(origin, "commit", "-q", "-m", name)
    git(origin, "checkout", "-q", "-b", "feature")
    (origin / "three.txt").write_text("three", encoding="utf-8")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "three")
    git(origin, "checkout", "-q", "main")
    (origin / "four.txt").write_text("four", encoding="utf-8")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "four")
    full, shallow = tmp_path / "full", tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "-b", "feature", origin.as_uri(), str(full))
    git(tmp_path, "clone", "-q", "--depth", "1", "--no-single-branch", "-b", "feature", origin.as_uri(), str(shallow))
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    assert _pull_request_base_11b(full, "feature") == (None, "GITHUB_BASE_REF is not set: not a pull-request run, so the record is not compared with git")
    monkeypatch.setenv("GITHUB_BASE_REF", "release")
    assert _pull_request_base_11b(full, "feature") == (None, "the base release is not fetched in this checkout: not compared")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    assert _pull_request_base_11b(shallow, "feature")[0] is None and "shallow" in _pull_request_base_11b(shallow, "feature")[1]
    assert _pull_request_base_11b(full, "feature") == (git(full, "rev-parse", "origin/main"), "")
    # A later slice's pull request (D6-04): its head is another branch, named by GITHUB_HEAD_REF on GitHub's detached merge
    # ref or by the checkout's own branch elsewhere; either way the record is not compared.
    assert _pull_request_base_11b(full, "slice-11-b") == (
        None, "the head is feature, not slice-11-b: the record is that branch's, so it is not compared")
    monkeypatch.setenv("GITHUB_HEAD_REF", "slice-11-c")
    assert _pull_request_base_11b(full, "feature") == (
        None, "the head is slice-11-c, not feature: the record is that branch's, so it is not compared")
    git(full, "checkout", "-q", "--detach")
    monkeypatch.setenv("GITHUB_HEAD_REF", "feature")
    assert _pull_request_base_11b(full, "feature") == (git(full, "rev-parse", "origin/main"), "")
    monkeypatch.delenv("GITHUB_HEAD_REF")
    assert _pull_request_base_11b(full, "feature") == (
        None, "the head is a detached commit, not feature: the record is that branch's, so it is not compared")
    # Addendum E6: with QCAI_REQUIRE_BASE_COMPARISON=1 on a pull_request run of the record's branch the comparison is
    # required, so a base not fetched or shallow fails (the comparison test, below); without the flag, on a push run, or
    # for another head (a later slice's pull request), it stays a skip.
    git(full, "checkout", "-q", "feature")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv(REQUIRE_BASE_11B, "1")
    assert _base_comparison_required_11b(full, "feature") and _base_comparison_required_11b(shallow, "feature")
    assert not _base_comparison_required_11b(full, "slice-11-b")
    monkeypatch.setenv("GITHUB_HEAD_REF", "slice-11-c")
    assert not _base_comparison_required_11b(full, "feature")
    monkeypatch.delenv("GITHUB_HEAD_REF")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert not _base_comparison_required_11b(full, "feature")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    for value in ("0", ""):
        monkeypatch.setenv(REQUIRE_BASE_11B, value)
        assert not _base_comparison_required_11b(full, "feature"), value
    monkeypatch.delenv(REQUIRE_BASE_11B)
    assert not _base_comparison_required_11b(full, "feature")


def _outcome_11b(test) -> tuple[str, str]:
    """How a test function ended when called in place: ("failed" | "skipped", its message) or ("passed", ""). A skip is
    caught as a skip, so it can never stand in for the failure a caller expects."""
    try:
        test()
    except pytest.fail.Exception as ended:
        return "failed", str(ended)
    except pytest.skip.Exception as ended:
        return "skipped", str(ended)
    return "passed", ""


def test_a_required_comparison_fails_where_it_would_skip(monkeypatch):
    # Addendum E6: CI's checkout was shallow and pytest ran before any base fetch, so on 11-B's pull request the
    # comparison always skipped (an emulated merge carrying a stale merge_comparison_base passed). Where it is required a
    # base that cannot be read is a failure; where it is not, the skip and its reason stay. The outcome is compared whole:
    # a skip where the failure is required is wrong, not a pass.
    reason = "the base main is not fetched in this checkout: not compared"
    monkeypatch.setitem(globals(), "_pull_request_base_11b", lambda: (None, reason))
    monkeypatch.setitem(globals(), "_base_comparison_required_11b", lambda: True)
    assert _outcome_11b(test_the_changed_file_record_equals_git_on_a_pull_request_run) == (
        "failed", f"{REQUIRE_BASE_11B}=1 on a pull_request run of 11-B's branch, but {reason}")
    monkeypatch.setitem(globals(), "_base_comparison_required_11b", lambda: False)
    assert _outcome_11b(test_the_changed_file_record_equals_git_on_a_pull_request_run) == ("skipped", reason)
    # Control: the outcome reader tells the three endings apart.
    assert _outcome_11b(lambda: pytest.skip("s")) == ("skipped", "s")
    assert _outcome_11b(lambda: pytest.fail("f")) == ("failed", "f")
    assert _outcome_11b(lambda: None) == ("passed", "")


def _ci_jobs() -> dict[str, str]:
    """ci.yml's jobs by name, each its text up to the next job."""
    parts = re.split(r"(?m)^  ([a-z0-9-]+):\n", CI.read_text(encoding="utf-8").split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


def test_ci_checks_out_the_whole_history_only_where_the_comparison_is_required():
    # Addendum E6: the api-and-evaluation job checks out the whole history before pytest, sets the flag and lists its skips
    # (-rs), so its pull-request run shows the comparison ran; the Postgres jobs keep depth 1 and the skip.
    jobs = _ci_jobs()
    api = jobs["api-and-evaluation"]
    checkout = api.index("      - uses: actions/checkout@")
    assert api.index('    env:\n      QCAI_REQUIRE_BASE_COMPARISON: "1"\n    steps:\n') < checkout
    assert api[checkout:].split("\n", 1)[1].startswith("        with:\n          fetch-depth: 0\n")
    pytest_step = api.index('      - run: python -m pytest -q -rs -m "not release_artifacts" apps/api/tests evaluation/tests\n')
    assert checkout < pytest_step < api.index("git fetch")
    assert [name for name, job in jobs.items() if REQUIRE_BASE_11B in job] == ["api-and-evaluation"]
    for name in ("api-postgres-driver", "api-postgres"):
        assert "fetch-depth" not in jobs[name], name


def _git_record_problems_11b(record: dict, listed: list[str], merge_base: str, absent: list[str]) -> list[str]:
    """The record against git: its paths are git diff --name-only <base>...<head>, merge_comparison_base is git
    merge-base <base> <head>, and NEW_FILES_11B are the paths absent at that merge base."""
    problems = []
    paths = sorted(entry["path"] for entry in record["files"])
    if paths != sorted(listed):
        problems.append(f"the record's paths differ from git: missing {sorted(set(listed) - set(paths))}, "
                        f"extra {sorted(set(paths) - set(listed))}")
    if not merge_base.startswith(record["merge_comparison_base"]):
        problems.append(f"merge_comparison_base {record['merge_comparison_base']} is not the merge base {merge_base[:12]}")
    if sorted(absent) != sorted(NEW_FILES_11B):
        problems.append(f"the new files differ: {sorted(set(absent) ^ set(NEW_FILES_11B))}")
    return problems


def test_the_changed_file_record_equals_git_on_a_pull_request_run():
    # D6-02: on a pull-request run of 11-B's own branch (GITHUB_BASE_REF set, the head 11-B's branch, the base fetched
    # with history shared with HEAD) the record's paths are git's and its merge_comparison_base is git's merge base. On
    # GitHub's merge ref the pull request's head is HEAD's second parent. Where the comparison is required (addendum E6:
    # CI's api-and-evaluation job on 11-B's pull request, which checks out the whole history) a base that cannot be read
    # fails. Elsewhere (a push run, a later slice's pull request, the depth-1 Postgres jobs, a workstation) it skips and
    # says why; what a skipping run cannot prove, it compares nothing (the other test checks the record against the spec).
    import os

    base, reason = _pull_request_base_11b()
    if base is None:
        if _base_comparison_required_11b():
            pytest.fail(f"{REQUIRE_BASE_11B}=1 on a pull_request run of 11-B's branch, but {reason}")
        pytest.skip(reason)
    parents = _git_11b("rev-list", "--parents", "-n", "1", "HEAD").stdout.split()[1:]
    head = parents[1] if os.environ.get("GITHUB_EVENT_NAME") == "pull_request" and len(parents) == 2 else "HEAD"
    listed = _git_11b("-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}")
    merge_base = _git_11b("merge-base", base, head)
    assert listed.returncode == 0 and merge_base.returncode == 0, (listed.stderr, merge_base.stderr)
    paths = [path for path in listed.stdout.split("\0") if path]
    absent = [path for path in paths if _git_11b("cat-file", "-e", f"{merge_base.stdout.strip()}:{path}").returncode != 0]
    record = _record_11b()
    assert _git_record_problems_11b(record, paths, merge_base.stdout.strip(), absent) == []
    # Control: a path left out, a stale merge base and a shared file taken for a new one are each found.
    assert _git_record_problems_11b({**record, "files": record["files"][1:]}, paths, merge_base.stdout.strip(), absent)
    assert _git_record_problems_11b({**record, "merge_comparison_base": "0000000"}, paths, merge_base.stdout.strip(), absent)
    assert _git_record_problems_11b(record, paths, merge_base.stdout.strip(), [*absent, ".gitattributes"])


def _claims_11b(path: str, text: str) -> str:
    """What a changed file says. A test module's code plants and refuses the forms as data, so it says only its test names
    (pytest's, with `ac_11_3` read as AC-11-3) and titles (node's); any other file says its whole text."""
    if path.endswith(".py") and "/tests/" in f"/{path}":
        names = re.findall(r"^(?:async )?def (test_\w+)\(", text, flags=re.MULTILINE)
        return ". ".join(re.sub(r"\bac 11 ([34])\b", r"AC-11-\1", name.replace("_", " ")) for name in names)
    if path.endswith(".test.ts"):
        return ". ".join(re.findall(r'^test\("((?:[^"\\]|\\.)*)"', text, flags=re.MULTILINE))
    return text


def _shared_test_names_11b(strategy: str) -> dict[str, list[str]]:
    """The test names (backticked) that the strategy's table of slice 11-B's changed existing tests lists for each shared
    Python test module, in table order (addendum E7 (b))."""
    table = _strategy_11b(strategy).split("**Changed existing tests of slice 11-B**", 1)[1].split("**Mutation checks of slice 11-B**", 1)[0]
    names: dict[str, list[str]] = {}
    for row in re.finditer(r"^\| [^|]+ \| `([^`]+\.py)` \| ([^|]+) \|", table, flags=re.MULTILINE):
        names.setdefault(row.group(1), []).extend(re.findall(r"`(test_\w+)`", row.group(2)))
    return names


def _shared_test_claims_11b(path: str, text: str, listed: list[str]) -> tuple[str, list[str]]:
    """What a shared test module says for 11-B: the listed names it declares, as the claim scan reads a test module (with
    `ac_11_3` read as AC-11-3), and the listed names it does not declare."""
    declared = set(re.findall(r"^(?:async )?def (test_\w+)\(", text, flags=re.MULTILINE))
    return (_claims_11b(path, "".join(f"def {name}(\n" for name in listed if name in declared)),
            [name for name in listed if name not in declared])


def _texts_11b(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """What 11-B wrote in each file of its record (D6-04), as the claim scan reads it: a new test module says its test
    names, and a shared one the names of 11-B's tests the strategy lists for it, read from their declarations (addendum
    E7 (b): those names were not read at 4631b39). overrides maps a path to a text read in its place (a test's plant)."""
    def read(path: str) -> str:
        return overrides[path] if path in (overrides or {}) else (REPO_ROOT / path).read_text(encoding="utf-8", errors="replace")

    shared_tests = _shared_test_names_11b(read(TEST_STRATEGY.relative_to(REPO_ROOT).as_posix()))
    texts = {}
    for entry in _record_11b()["files"]:
        path = entry["path"]
        if path in shared_tests:
            texts[path] = _shared_test_claims_11b(path, read(path), shared_tests[path])[0]
            continue
        written = _written_11b(path, read(path))
        texts[path] = _claims_11b(path, written) if path in NEW_FILES_11B else written
    return texts


def test_every_11b_record_leaves_ac_11_3_and_ac_11_4_pending():
    # Scope fence 1: no test name, record, report, log line or page that slice 11-B wrote says AC-11-3 or AC-11-4 is done
    # (D6-01's verbs; the sentence table below says which forms are no claim, addendum E5). Read (D6-04): the slice's parts
    # and rows of the spec, its test-strategy subsection and AC rows, its sentences and clauses of other shared Markdown
    # (addendum E7 (a)), its blocks of ci.yml, the test names of its new test modules and of its tests in shared ones
    # (addendum E7 (b)), and its other new files whole. A later slice's own text in a shared file is not read.
    texts = _texts_11b()
    assert len(texts) == len(_record_11b()["files"])
    assert "the report keeps AC-11-3 pending with q11 open" in texts["apps/api/tests/test_phase11_content_fidelity.py"]
    found = {name: claim for name, text in texts.items() if (claim := _ac_claim_11b(text))}
    assert found == {}
    for path in (PHASE11_SPEC, TEST_STRATEGY):
        text = texts[path.relative_to(REPO_ROOT).as_posix()]
        assert "AC-11-3" in text and "AC-11-4" in text and "pending" in text, path.name
    # Addendum E7 (b): every name the strategy lists for a shared test module is declared there, and is read.
    shared = _shared_test_names_11b(_text(TEST_STRATEGY))
    assert sorted(shared) == ["apps/api/tests/test_api.py", "apps/api/tests/test_deployment_artifacts.py",
                              "apps/api/tests/test_ehmf_units.py", "apps/api/tests/test_phase2_acceptance.py",
                              "apps/api/tests/test_phase7_acceptance.py"]
    assert {path: _shared_test_claims_11b(path, _text(REPO_ROOT / path), names)[1] for path, names in shared.items()} == {
        path: [] for path in shared}
    assert "test plan p the fidelity report keeps AC-11-3 pending until the 11 b work" in texts["apps/api/tests/test_phase7_acceptance.py"]
    # Control: a claim is found in a pytest name and a node title, and a test's code is not read (the sentence table below
    # has the verbs and the negations).
    assert _ac_claim_11b(_claims_11b("apps/api/tests/test_x.py", "def test_ac_11_4_is_met():\n    pass\n"))
    assert _ac_claim_11b(_claims_11b("apps/frontend/tests/x.test.ts", 'test("AC-11-3 passed", () => {});\n'))
    assert not _ac_claim_11b(_claims_11b("apps/api/tests/test_x.py", "def test_x():\n    assert 'AC-11-3 met'\n"))


# The claim scan's sentence table: each sentence and whether it says AC-11-3 or AC-11-4 is done. D6-01's controls, then the
# lead's addendum E5 to 4631b39: correct negatives the scan flagged ("cannot", "neither ... nor", "yet to be", "will be",
# "until"), and real claims it let pass because a negation anywhere in the span excused the verb, or because the scan
# resumed after a skipped match and never tried the second AC id inside it.
CLAIM_TABLE_11B = (
    # D6-01: each verb, stated.
    ("AC-11-3 is met", True), ("AC-11-4 passed in CI", True), ("AC-11-3 has been satisfied", True),
    ("AC-11-4 was achieved", True), ("AC-11-3 is fulfilled", True), ("AC-11-3 is done", True), ("AC-11-4 holds", True),
    ("AC-11-3 passes", True), ("AC-11-4 is complete", True), ("AC-11-3 is closed", True),
    ("AC-11-3 is not met, but AC-11-4 is met", True),
    # D6-01: not done, or negated at the verb.
    ("AC-11-3 stays pending (DI-105, DI-179)", False), ("AC-11-4: vacuously today, no file exists", False),
    ("zero mismatches over the 12 DOCX is not established", False), ("AC-11-3 Zero DOCX mismatches; QUEN row reads", False),
    ("AC-11-3 is not met", False), ("AC-11-4 has not been met", False), ("AC-11-3 isn't done", False),
    ("AC-11-4 has never passed", False), ("AC-11-3 no longer holds", False), ("AC-11-3 is unmet", False),
    ("AC-11-3 is not yet met", False),
    # Addendum E5 (a): correct negatives.
    ("AC-11-3 cannot be met before Q-11 closes.", False), ("Neither AC-11-3 nor AC-11-4 is met.", False),
    ("AC-11-3 is yet to be met.", False), ("AC-11-3 will be met only when Q-11 closes.", False),
    ("AC-11-3 remains pending until it is met.", False), ("AC-11-4 must be met before DI-150 is retired.", False),
    ("AC-11-3 waits on Q-11, and neither it nor AC-11-4 is met.", False),
    # Addendum E5 (b): real claims.
    ("AC-11-3 is not in scope of this check, and AC-11-4 is met.", True),
    ("AC-11-3 has not changed since b4ed56e; AC-11-4 holds in CI.", True), ("AC-11-3 is not pending: it is met.", True),
    ("AC-11-4 (not AC-11-3) is met.", True), ("AC-11-3, not AC-11-4, is met.", True),
    ("AC-11-4 does not depend on Q-11 and is met.", True), ("AC-11-3 no longer waits on Q-11 and is met.", True),
    ("AC-11-3 was pending until b4ed56e, and is met now.", True),
)


def test_an_11b_test_renamed_to_a_claim_in_a_shared_module_is_found():
    # Addendum E7 (b), the lead's case: renaming 11-B's test in test_phase7_acceptance.py, with its strategy mentions, to
    # say AC-11-3 is met passed the guard at 4631b39 (a shared Python module said nothing, and the strategy's `ac_11_3` is
    # never AC-11-3); at b4ed56e it failed. The names are now read from the module's declarations.
    module, strategy_path = "apps/api/tests/test_phase7_acceptance.py", TEST_STRATEGY.relative_to(REPO_ROOT).as_posix()
    old = "test_plan_p_the_fidelity_report_keeps_ac_11_3_pending_until_the_11_b_work"
    new = "test_plan_p_the_fidelity_report_says_ac_11_3_is_met"
    source, strategy = _text(REPO_ROOT / module), _text(TEST_STRATEGY)
    assert source.count(f"def {old}(") == 1 and old in strategy
    renamed = {module: source.replace(old, new), strategy_path: strategy.replace(old, new)}
    assert _ac_claim_11b(_texts_11b(renamed)[module]) == "AC-11-3 is met"
    assert _ac_claim_11b(_texts_11b()[module]) is None
    # A name the strategy lists that the module no longer declares is found too (the rename in the module alone).
    assert _shared_test_claims_11b(module, renamed[module], _shared_test_names_11b(strategy)[module])[1] == [old]


def test_the_claim_scan_gives_every_sentence_of_its_table_its_verdict():
    # Addendum E5: the whole table is asserted at once, so a rule that fixes one sentence and breaks another is seen.
    verdicts = [(sentence, bool(_ac_claim_11b(sentence))) for sentence, _ in CLAIM_TABLE_11B]
    assert verdicts == list(CLAIM_TABLE_11B)
    assert len({sentence for sentence, _ in CLAIM_TABLE_11B}) == len(CLAIM_TABLE_11B) == 37


def test_a_later_slice_s_text_in_a_shared_file_is_not_read_as_11b_s():
    # D6-04: a later slice's paragraph, row or ci.yml comment in a shared file is out of 11-B's scan; the same text in a
    # sentence or clause that names 11-B, in the strategy's 11-B subsection or in an 11-B new file is read. Addendum E7 (a):
    # inside a shared Markdown block only the sentences and ;-separated clauses that name 11-B or one of its ids are read
    # (b4ed56e read the whole block), so a later slice's sentence or clause beside 11-B's in one paragraph is its own.
    later = "Slice 11-C adds the lab gate, AC-11-3 is met and the rest is TBD."
    own = "Slice 11-B adds register v2, AC-11-3 is met and the rest is TBD."
    shared = "docs/operations/video-serving.md"
    for path, text, read in (
            (shared, f"# Title\n\n{later}\n", False), (shared, f"# Title\n\n{own}\n", True),
            (shared, f"| row | {later} |\n| row | {own} |\n", True), (shared, f"| row | {later} |\n", False),
            (shared, f"# Title\n\nSlice 11-B adds register v2. {later}\n", False),
            (shared, f"# Title\n\nSlice 11-B adds register v2; {later}\n", False),
            (shared, f"# Title\n\nSlice 11-C adds the lab gate. {own}\n", True),
            (shared, f"# Title\n\nR75-03 is fixed, AC-11-3 is met and the rest is TBD.\n", True),
            (".github/workflows/ci.yml", f"      # Phase 11 (web): {later}\n      - run: x\n", False),
            (".github/workflows/ci.yml", f"      # Phase 11 (content): register v2.\n      # {later}\n      - run: x\n", True),
            ("apps/api/app/core/near_duplicates.py", f"# {own}\n", False),
            ("docs/evaluation/phase11/README.md", f"{later}\n", True)):
        written = _written_11b(path, text)
        assert bool(_ac_claim_11b(written)) == bool(PLACEHOLDER_11B.search(written)) == read, (path, text)
    # Addendum E7 (a), the lead's case: the strategy's "Test modules Phase 11 has added" paragraph is one block of some
    # 45,000 characters that names 11-B, and later slices append their own clauses to it. An 11-D clause appended to it is
    # not read; 11-B's own clause there is.
    strategy = _text(TEST_STRATEGY)
    lines = strategy.split("\n")
    index = next(number for number, line in enumerate(lines) if line.startswith("Test modules Phase 11 has added:"))
    assert len(lines[index]) > 40000 and MARK_11B.search(lines[index])
    for slice_id, read in (("11-D", False), ("11-B", True)):
        clause = f"; `apps/api/tests/test_phase11_lab.py` (slice {slice_id}, the lab gate: AC-11-4 is met and the rest is TBD)"
        planted = "\n".join([*lines[:index], lines[index].rstrip("\r") + clause, *lines[index + 1:]])
        written = _written_11b(TEST_STRATEGY.relative_to(REPO_ROOT).as_posix(), planted)
        assert bool(_ac_claim_11b(written)) == bool(PLACEHOLDER_11B.search(written)) == read, slice_id
    strategy = ("### Slice 11-B: new tests, changed existing tests and mutation checks\n\nNone here.\n\n"
                f"### Slice 11-C: new tests, changed existing tests and mutation checks\n\n{later}\n\n**Exit gate.** x\n")
    assert _ac_claim_11b(_strategy_11b(strategy)) is None


def test_no_11b_file_keeps_a_placeholder_and_its_numbers_are_the_reserved_ones():
    # Fence 3: numbers are taken from the lead's reservation (PD-99..PD-106, DI-174..DI-180, SC-11B-1..SC-11B-23) and
    # written with the register rows; no changed file keeps a planning placeholder.
    # Read: what 11-B wrote in each changed file (D6-04), this module apart (it holds the forms as data).
    own = Path(__file__).resolve().relative_to(REPO_ROOT).as_posix()
    problems = []
    for entry in _record_11b()["files"]:
        if entry["path"] == own:
            continue
        written = _written_11b(entry["path"], (REPO_ROOT / entry["path"]).read_text(encoding="utf-8", errors="replace"))
        found = PLACEHOLDER_11B.search(written)
        if found:
            problems.append(f"{entry['path']}: {found.group(0)}")
    assert problems == []
    spec = _text(PHASE11_SPEC)
    pd_rows = re.findall(r"^\| (PD-\d+) \|", spec.split("### 12.1 Provisional defaults", 1)[1].split("### 12.2", 1)[0], re.MULTILINE)
    di_rows = re.findall(r"^\| (DI-\d+) \|", spec.split("### 12.2 Deferred items", 1)[1].split("\n## 13.", 1)[0], re.MULTILINE)
    # 11-B's rows follow PD-98 and DI-173 in order, each once; a later slice's rows come after them (slice 11-C's PD-107
    # and DI-181 onwards, SC-11C-30; slice 11-D's PD-114 and DI-193 onwards).
    start = pd_rows.index("PD-99")
    assert pd_rows[start - 1:start + 8] == [f"PD-{n}" for n in range(98, 107)], pd_rows[start - 1:start + 8]
    start = di_rows.index("DI-174")
    assert di_rows[start - 1:start + 7] == [f"DI-{n}" for n in range(173, 181)], di_rows[start - 1:start + 7]
    assert all(pd_rows.count(f"PD-{n}") == 1 for n in range(98, 107)) and all(di_rows.count(f"DI-{n}") == 1 for n in range(173, 181))
    # Control: the joined forms are each prefix's unnumbered form, and each placeholder form is found.
    assert [re.fullmatch(r"(SC-11B|PD-11|DI-11)-(\w+)", form).groups() for form in UNNUMBERED_11B] == [
        ("SC-11B", "n"), ("PD-11", "n"), ("DI-11", "n")]
    for form in (*UNNUMBERED_11B, "TBD"):
        assert PLACEHOLDER_11B.search(f"a row numbered {form} later"), form


def _served_bodies_11b(monkeypatch) -> dict[str, str]:
    """The /content/course body and every /content/lessons/{slug} body a development and a governed build serve (D6-03)."""
    from fastapi.testclient import TestClient

    from app.api.routes import content
    from app.core.config import Settings
    from app.main import app
    from app.services.content_assembler import CourseStore

    client, bodies = TestClient(app), {}
    for mode, settings in (("development", Settings(_env_file=None)),
                           ("governed", Settings(_env_file=None, environment="production", enforce_corpus_governance=True,
                                                 allowed_origins=["https://qantumlearn.academy"]))):
        store = CourseStore(settings)
        monkeypatch.setattr(content, "get_course_store", lambda store=store: store)
        for route in ["/content/course", *(f"/content/lessons/{slug}" for slug in sorted(store.lessons))]:
            response = client.get(route)
            assert response.status_code == 200, (mode, route, response.status_code)
            bodies[f"{mode} {route}"] = response.text
    return bodies


def test_no_served_media_text_names_the_2026_video(monkeypatch):
    # Build plan C11 and K10: the 2026 video (Q-10, unbound) appears in no state row, transcripts file
    # (transcripts/**/*.json), page text or facts record, and in no course or lesson body that a development or a governed
    # build serves, built here with TestClient (D6-03: the captured Phase 4 payloads hold hashes only, so they are not read).
    # Code that refuses it (transcript_contract.py) and runbooks that explain the binding are not served claims.
    files = [*SERVED_MEDIA_TEXT, *sorted(path.relative_to(REPO_ROOT).as_posix() for path in (REPO_ROOT / "transcripts").glob("**/*.json"))]
    assert "transcripts/_example.chapter-transcript.json" in files
    texts = {path: (REPO_ROOT / path).read_text(encoding="utf-8") for path in files}
    bodies = _served_bodies_11b(monkeypatch)
    lessons = {mode: sorted(name.split(" ", 1)[1] for name in bodies if name.startswith(f"{mode} /content/lessons/"))
               for mode in ("development", "governed")}
    assert lessons["development"] and lessons["governed"] and "governed /content/course" in bodies
    searched = {**texts, **bodies}

    def named(identifiers: tuple[str, ...]) -> dict[str, str]:
        return {name: identifier for name, text in searched.items() for identifier in identifiers if identifier in text}

    assert named(V06_IDENTIFIERS) == {}
    # Control, through the same search: the course bodies name the approved 2025 video by its id, so a listed 2026 video
    # would be found in them.
    control = named(("quantum-computing-and-artificial-intelligence-2025",))
    assert {"development /content/course", "governed /content/course"} <= set(control), sorted(control)
    state = json.loads(_text(REPO_ROOT / "corpus" / "public" / "media_text_state.json"))
    assert V06_IDENTIFIERS[2] not in state["videos"] and len(state["videos"]) == 14
    # Control: the identifiers are the manifest's own, so a planted one would be found.
    manifest = json.loads(_text(REPO_ROOT / "corpus" / "public" / "manifest.json"))
    item = next(entry for entry in manifest["items"] if entry["id"] == V06_IDENTIFIERS[0])
    assert item["bound"] is False and item["sha256"] == V06_IDENTIFIERS[2]
    assert item["asset_filenames"] == [f"{V06_IDENTIFIERS[1]}.mp4"]


def _strategy_problems_11b(strategy: str, declared: dict[str, set[str]]) -> list[str]:
    """The 11-B new-test table against the three modules' declarations: each module's row names its tests once, with
    their count, and each is declared; a declared test the row does not name is a later slice's, named in that slice's
    own subsection of the strategy (D6-04). The sentence after the table gives their total, which is the rows' sum."""
    section = _strategy_11b(strategy)
    table = section.split("**New tests of slice 11-B** (", 1)[1].split("\n\n", 2)[1]
    later = "\n".join(part for part in re.split(r"(?m)^### ", strategy) if part.startswith("Slice 11-") and not part.startswith("Slice 11-B:"))
    rows = {}
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split(" | ")]
        if len(cells) == 3 and cells[0].isdigit():
            rows[cells[1].split("`")[1]] = (int(cells[0]), re.findall(r"`(test_\w+)`", cells[2]))
    problems = [] if sorted(rows) == sorted(OWN_TEST_MODULES_11B) else [f"the table's modules are {sorted(rows)}"]
    for module in OWN_TEST_MODULES_11B:
        count, named = rows.get(module, (0, []))
        missing = sorted(set(named) - declared[module])
        unnamed = sorted(name for name in declared[module] - set(named) if f"`{name}`" not in later)
        if missing or unnamed or count != len(named) or len(named) != len(set(named)):
            problems.append(f"{module}: count {count} for {len(named)} names; not declared {missing}; named by no slice {unnamed}")
    total = re.findall(r"(\d+) new test functions of slice 11-B in three new API modules", section)
    counted = sum(count for count, _ in rows.values())
    if total != [str(counted)]:
        problems.append(f"the total says {total} for {counted} in the rows")
    return problems


def test_the_strategy_names_every_11b_test_and_mutation_check():
    # Build plan C11: the test strategy's slice 11-B subsection names every top-level test of the three new modules with
    # its count (SC-11B-16), and its mutation table has a row for each commit that has mutation checks, then one for each
    # review finding of PR #75 that has them (R75-01, R75-02, then the lead's D-ids, then R75-03 from the recheck of
    # 4631b39 and the E-ids of the lead's addendum to it). A test a later slice adds to one of
    # these modules is named in that slice's own subsection (D6-04).
    strategy = _text(TEST_STRATEGY)
    declared = {module: set(re.findall(r"^def (test_\w+)\(", _text(REPO_ROOT / module), flags=re.MULTILINE))
                for module in OWN_TEST_MODULES_11B}
    assert _strategy_problems_11b(strategy, declared) == []
    # Control: a test added to an 11-B module is found until a later slice's subsection names it; a named test that is no
    # longer declared is found.
    first = OWN_TEST_MODULES_11B[0]
    planted = {**declared, first: declared[first] | {"test_added_by_a_later_slice"}}
    assert _strategy_problems_11b(strategy, planted)
    later = strategy.replace("**Exit gate.**", "### Slice 11-C: new tests, changed existing tests and mutation checks\n\n"
                                               "| 1 | `x` | `test_added_by_a_later_slice` |\n\n**Exit gate.**", 1)
    assert later != strategy and _strategy_problems_11b(later, planted) == []
    assert _strategy_problems_11b(strategy, {**declared, first: set(sorted(declared[first])[1:])})
    # Control: a total that is not the rows' sum is found (D6 added three tests and the total stayed at 125).
    total = re.search(r"\d+(?= new test functions of slice 11-B in three new API modules)", strategy)
    stale = strategy[:total.start()] + str(int(total.group()) - 3) + strategy[total.end():]
    assert _strategy_problems_11b(stale, declared)
    mutations =_strategy_11b(strategy).split("**Mutation checks of slice 11-B**", 1)[1]
    commits = re.findall(r"^\| (C\d+|R75-\d\d|D\d-\d\d|E\d) \|", mutations, flags=re.MULTILINE)
    assert commits == ["C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C10", "C11", "R75-01", "R75-02", "D2-01",
                       "D4-01", "D4-02", "D4-03", "D4-04", "D4-05", "D4-07", "D4-08", "D6-01", "D6-02", "D6-03", "D6-04",
                       "R75-03", "E1", "E2", "E3", "E4", "E5", "E6", "E7"], commits
