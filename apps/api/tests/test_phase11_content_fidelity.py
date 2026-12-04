"""Phase 11 slice 11-B: register v2 with label and anchor locations (C6), and the numeric inventory gate (C7).

Design E11 (task 3, AC-11-3; PD-99..PD-101). What these tests prove: register v2 finds its tables by their whole header and
key cells and its paragraphs by a unique anchor, so an insertion or a move elsewhere is not a moved location; a relabelled,
added, removed, hidden or duplicated row, column, table or anchor is exit 2; a changed registered value is exit 7; DI-105's
two candidates are located and counted, never valued. What they cannot prove: that any figure outside the register is
right (Q-11), nor that "zero DOCX mismatches" holds over the 12 DOCX. No test says AC-11-3 passed; the report keeps
"ac_11_3": "pending".
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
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
