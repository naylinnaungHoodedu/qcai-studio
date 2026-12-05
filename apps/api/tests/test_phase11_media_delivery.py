"""Phase 11 slice 11-D: media delivery, withdrawals and the media store (design E14, E14e, E15; PD-116, PD-117;
SC-11D-6, SC-11D-24, SC-11D-28). Mechanism only: no test here is evidence that AC-11-5 or plan H is met.

C3: the committed withdrawals list and its one parser, app.core.withdrawals (standard library only), read from a
code-relative path and refused on any shape but PD-116's.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

from app.core import withdrawals as withdrawals_module
from app.core.withdrawals import EMPTY_FILE_TEXT, WithdrawalsError, is_listed, load_withdrawals_file, parse_withdrawals

REPO_ROOT = Path(__file__).resolve().parents[3]
COMMITTED = REPO_ROOT / "corpus" / "public" / "withdrawals.json"
SHA_A = "a" * 64
SHA_B = "b" * 64


def _entry(**changes) -> dict:
    entry = {"item_id": "lesson-one-video", "sha256": SHA_A, "basis": "D-16(b)", "withdrawn_on": "2026-12-05"}
    entry.update(changes)
    return entry


def _document(*entries: dict, version: str = "1.0") -> dict:
    return {"schema_version": version, "withdrawals": list(entries)}


# --- C3: the file and its parser (PD-116) ---


def test_the_committed_withdrawals_file_is_valid_and_empty():
    assert COMMITTED.is_file()
    # The repository stores it LF; a Windows checkout may hold CRLF, so the text is compared with its line ends undone.
    assert COMMITTED.read_text(encoding="utf-8").replace("\r\n", "\n") == EMPTY_FILE_TEXT
    assert load_withdrawals_file(COMMITTED) == []
    assert json.loads(EMPTY_FILE_TEXT) == {"schema_version": "1.0", "withdrawals": []} and EMPTY_FILE_TEXT.endswith("}\n")


def test_a_valid_entry_parses_and_an_item_is_listed_by_its_id_or_its_sha256():
    entries = parse_withdrawals(_document(_entry(), _entry(item_id="lesson-two-video", sha256=SHA_B,
                                                          basis="license-register:lesson-two-video", withdrawn_on="2026-01-31")))
    assert [entry["item_id"] for entry in entries] == ["lesson-one-video", "lesson-two-video"]
    assert is_listed("lesson-one-video", None, entries) and is_listed("renamed-item", SHA_B, entries)
    assert is_listed(None, SHA_A, entries) and not is_listed("other", "c" * 64, entries)
    assert not is_listed(None, None, entries) and not is_listed("", "", entries)
    for basis in ("P2-12-D-14", "OD-1", "Q-20", "D-16(b)", "license-register:a-b_c.1"):
        assert parse_withdrawals(_document(_entry(basis=basis)))[0]["basis"] == basis
    # A later 1.x schema is read; the parser hands back copies, never the caller's objects.
    document = _document(_entry(), version="1.1")
    parsed = parse_withdrawals(document)
    parsed[0]["item_id"] = "changed"
    assert document["withdrawals"][0]["item_id"] == "lesson-one-video"


def _without(key: str) -> dict:
    entry = _entry()
    del entry[key]
    return entry


BROKEN = {
    "a bare list": [_entry()],
    "a missing schema_version": {"withdrawals": []},
    "an extra top-level key": {**_document(), "note": "x"},
    "schema 2.0": _document(_entry(), version="2.0"),
    "schema 1": _document(version="1"),
    "withdrawals not a list": {"schema_version": "1.0", "withdrawals": {"item_id": "x"}},
    "an entry not an object": _document("lesson-one-video"),
    "a missing item_id": _document(_without("item_id")),
    "a missing sha256 (the old one-key form)": _document({"item_id": "lesson-one-video"}),
    "a missing basis": _document(_without("basis")),
    "a missing withdrawn_on": _document(_without("withdrawn_on")),
    "an extra field": _document(_entry(reason="D-16(b)")),
    "an empty item_id": _document(_entry(item_id="")),
    "an item_id with spaces around it": _document(_entry(item_id=" lesson-one-video")),
    "an upper-case sha256": _document(_entry(sha256="A" * 64)),
    "a 63-character sha256": _document(_entry(sha256="a" * 63)),
    "a prefixed sha256": _document(_entry(sha256="sha256:" + "a" * 57)),
    "a basis that is a name": _document(_entry(basis="Jane Doe")),
    "an empty basis": _document(_entry(basis="")),
    "a date that is not a date": _document(_entry(withdrawn_on="2026-13-01")),
    "a timestamp for a date": _document(_entry(withdrawn_on="2026-12-05T00:00:00Z")),
    "a duplicate item_id": _document(_entry(), _entry(sha256=SHA_B)),
    "a duplicate sha256": _document(_entry(), _entry(item_id="lesson-two-video")),
}


@pytest.mark.parametrize("case", sorted(BROKEN))
def test_each_schema_case_is_refused_never_read_as_empty(case, tmp_path):
    with pytest.raises(WithdrawalsError):
        parse_withdrawals(copy.deepcopy(BROKEN[case]))
    path = tmp_path / "withdrawals.json"
    path.write_text(json.dumps(BROKEN[case]), encoding="utf-8")
    with pytest.raises(WithdrawalsError):
        load_withdrawals_file(path)


def test_a_missing_or_unreadable_file_is_refused(tmp_path):
    with pytest.raises(WithdrawalsError, match="missing"):
        load_withdrawals_file(tmp_path / "withdrawals.json")
    (tmp_path / "withdrawals.json").mkdir()
    with pytest.raises(WithdrawalsError, match="missing"):
        load_withdrawals_file(tmp_path / "withdrawals.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(WithdrawalsError, match="cannot be read"):
        load_withdrawals_file(broken)
    broken.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(WithdrawalsError, match="cannot be read"):
        load_withdrawals_file(broken)


def test_withdrawals_path_is_code_relative_in_a_checkout_and_in_the_image_layout(tmp_path):
    # A checkout: the repository's corpus/public file, whatever the working directory (SC-11D-28).
    assert withdrawals_module.withdrawals_path() == COMMITTED
    # The image layout (apps/api/Dockerfile: the app at /app/app, corpus/public at /app/corpus/public): parents[2].
    image = tmp_path / "image" / "app"
    (image / "app" / "core").mkdir(parents=True)
    (image / "corpus" / "public").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "apps" / "api" / "app" / "core" / "withdrawals.py", image / "app" / "core" / "withdrawals.py")
    (image / "corpus" / "public" / "withdrawals.json").write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("phase11_image_layout_withdrawals", image / "app" / "core" / "withdrawals.py")
    copied = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copied)
    assert copied.withdrawals_path() == image / "corpus" / "public" / "withdrawals.json"
    # With the file absent, the path still names the place it belongs (the loader then refuses).
    (image / "corpus" / "public" / "withdrawals.json").unlink()
    assert copied.withdrawals_path().name == "withdrawals.json"
    with pytest.raises(copied.WithdrawalsError):
        copied.load_withdrawals_file(copied.withdrawals_path())


def test_the_parser_uses_the_standard_library_only():
    # The stdlib-only planner and the plan-only scripts import it; the cloud-write gate follows imports into the app.
    tree = ast.parse((REPO_ROOT / "apps" / "api" / "app" / "core" / "withdrawals.py").read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert imported == {"__future__", "datetime", "json", "pathlib", "re"}
