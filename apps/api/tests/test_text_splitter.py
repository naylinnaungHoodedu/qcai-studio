"""The vendored span splitter gives langchain-text-splitters 1.1.2's chunks (P2-12-D-46).

app.services.text_splitter replaced the package so that the API no longer installs langchain-core, langsmith or orjson.
Span ids hash each chunk, so its output must not move. tests/data/text_splitter_langchain_1_1_2.json was recorded by
scripts/record_text_splitter_fixture.py --record from the package itself (and written only because the vendored copy gave
the same chunks for all 626 inputs); these tests compare the copy with it on every text the API splits and on synthetic
edge cases, with controls that plant each break the comparison exists to find. Where the package release is installed
(a workstation interpreter that still has it), one more test compares the two splitters directly.
"""

from __future__ import annotations

import copy
from functools import lru_cache
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from app.core.config import Settings
from app.core.config_package import get_config_package
from app.services import text_splitter
from app.services.text_splitter import RecursiveCharacterTextSplitter

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("record_text_splitter_fixture",
                                               REPO_ROOT / "scripts" / "record_text_splitter_fixture.py")
recorder = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("record_text_splitter_fixture", recorder)
_spec.loader.exec_module(recorder)

FIXTURE = json.loads(recorder.FIXTURE.read_text(encoding="utf-8"))
SYNTHETIC_CASES = len(recorder.synthetic_texts()) * len(recorder.SYNTHETIC_SIZES)


@lru_cache(maxsize=1)
def _current() -> tuple[dict[str, str], tuple, tuple]:
    sources, cases, missing = recorder.all_cases(Settings())
    return sources, tuple(cases), tuple(missing)


def _compare(fixture: dict = FIXTURE) -> tuple[list[str], dict[str, int]]:
    sources, cases, _ = _current()
    return recorder.compare(fixture, sources, list(cases))


def test_the_vendored_splitter_reproduces_every_recorded_chunk():
    problems, counts = _compare()
    assert problems == [] and _current()[2] == ()  # every configured source document is on disk
    # The synthetic set is always compared in full, and the corpus adds its unchanged sources' inputs.
    assert counts["compared"] > SYNTHETIC_CASES and counts["unchanged_sources"] >= 1
    assert sum(entry["source"] == recorder.SYNTHETIC for entry in FIXTURE["cases"]) == SYNTHETIC_CASES == 304


def test_the_fixture_is_of_the_release_and_sizes_the_api_splits_with():
    assert tuple(FIXTURE["upstream"][key] for key in ("library", "version", "class")) == text_splitter.UPSTREAM
    package = get_config_package(Settings())
    assert dict(package.splitter) == {"library": "langchain-text-splitters", "version": "1.1.2",
                                      "class": "RecursiveCharacterTextSplitter", "chunk_size": 700, "chunk_overlap": 120}
    corpus = [entry for entry in FIXTURE["cases"] if entry["source"] != recorder.SYNTHETIC]
    assert corpus and {(entry["chunk_size"], entry["chunk_overlap"]) for entry in corpus} == {(700, 120)}
    # The frozen AC-2-5 search splits the same section bodies and authored lesson texts at the same literal sizes.
    legacy = (REPO_ROOT / "apps" / "api" / "app" / "services" / "retrieval_legacy_p1.py").read_text(encoding="utf-8")
    assert legacy.count("RecursiveCharacterTextSplitter(chunk_size=700, chunk_overlap=120)") == 1
    assert {entry["source"] for entry in corpus} == {path.name for path in Settings().source_documents} | {"authored-curriculum"}


def _installed_release() -> str | None:
    try:
        return importlib.metadata.version(text_splitter.UPSTREAM[0])
    except importlib.metadata.PackageNotFoundError:
        return None


@pytest.mark.skipif(_installed_release() != text_splitter.UPSTREAM[1],
                    reason="langchain-text-splitters 1.1.2 is not installed (the lock has not carried it since "
                           "P2-12-D-46); the fixture tests above compare the vendored splitter instead")
def test_the_vendored_splitter_equals_the_installed_release_chunk_for_chunk():
    _, cases, _ = _current()
    assert recorder.upstream_differences(cases, recorder.upstream_splitter_class()) == []


def test_a_changed_splitter_is_found(monkeypatch):
    monkeypatch.setattr(RecursiveCharacterTextSplitter, "_join_docs", staticmethod(lambda docs: "".join(docs) or None))
    problems, _ = _compare()
    assert any(problem.startswith("synthetic text ") for problem in problems)
    assert any(problem.startswith("authored-curriculum section ") for problem in problems)
    assert any(".docx section " in problem for problem in problems)


def test_a_changed_record_input_or_source_is_found(tmp_path, capsys):
    def planted(change) -> tuple[list[str], dict[str, int]]:
        fixture = copy.deepcopy(FIXTURE)
        change(fixture)
        return _compare(fixture)

    first = next(entry for entry in FIXTURE["cases"] if entry["source"].endswith(".docx"))

    def chunk_record(fixture):
        next(entry for entry in fixture["cases"] if entry["label"] == first["label"])["chunks"]["sha256"] = "0" * 64

    problems, _ = planted(chunk_record)
    assert len(problems) == 1 and problems[0].startswith(f"{first['label']}: ")

    def input_of_an_unchanged_source(fixture):
        next(entry for entry in fixture["cases"] if entry["label"] == first["label"])["input_sha256"] = "0" * 64

    assert planted(input_of_an_unchanged_source)[0] == [
        f"{first['source']}: unchanged since the record, but its inputs are not the recorded ones"]

    def changed_source(fixture):  # a re-approved document: compared on the inputs it still shares with the record
        fixture["sources"][first["source"]] = "0" * 64

    problems, counts = planted(changed_source)
    _, baseline = _compare()
    assert problems == [] and counts["changed_sources"] == baseline["changed_sources"] + 1
    assert counts["compared"] == baseline["compared"]
    assert counts["changed_sources_sharing_no_input"] == baseline["changed_sources_sharing_no_input"]

    def changed_source_sharing_no_input(fixture):  # every recorded input rewritten too: nothing of it is compared
        changed_source(fixture)
        for entry in fixture["cases"]:
            if entry["source"] == first["source"]:
                entry["input_sha256"] = "0" * 64

    problems, counts = planted(changed_source_sharing_no_input)
    shared = sum(entry["source"] == first["source"] for entry in FIXTURE["cases"])
    assert problems == [] and counts["compared"] == baseline["compared"] - shared
    assert counts["changed_sources_sharing_no_input"] == baseline["changed_sources_sharing_no_input"] + 1
    # The check says so, so that no compared input is mistaken for a verification of the new content.
    path = tmp_path / "changed.json"
    fixture = copy.deepcopy(FIXTURE)
    changed_source_sharing_no_input(fixture)
    path.write_text(json.dumps(fixture), encoding="utf-8")
    capsys.readouterr()
    assert recorder.main(["--check", "--fixture", str(path)]) == 0
    assert "1 changed sources (1 of them sharing no input with the record, so not verified)" in capsys.readouterr().out

    def generator(fixture):
        fixture["sources"][recorder.SYNTHETIC] = "0" * 64

    assert planted(generator)[0] == ["the synthetic inputs are not the recorded ones (the generator changed)"]

    def release(fixture):
        fixture["upstream"]["version"] = "1.1.1"

    assert planted(release)[0][0].startswith("the fixture records")


class _OneChunk:
    def __init__(self, chunk_size: int, chunk_overlap: int) -> None:
        pass

    def split_text(self, text: str) -> list[str]:
        return [text]


def test_record_needs_the_release_and_writes_only_identical_chunks(tmp_path, capsys, monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    with pytest.raises(LookupError, match="langchain-text-splitters is not installed"):
        recorder.upstream_splitter_class(version_of=missing)
    with pytest.raises(LookupError, match="langchain-text-splitters 1.1.1 is installed"):
        recorder.upstream_splitter_class(version_of=lambda name: "1.1.1")
    # A refused or disagreeing record leaves an existing file as it was.
    output = tmp_path / "fixture.json"
    output.write_text("existing", encoding="utf-8")
    assert recorder.record(output, Settings(), upstream_class=_OneChunk) == 1
    assert "nothing written" in capsys.readouterr().out and output.read_text(encoding="utf-8") == "existing"
    with monkeypatch.context() as patched:
        patched.setattr(recorder.importlib.metadata, "version", missing)
        assert recorder.record(output, Settings()) == 2
    assert "refused: langchain-text-splitters is not installed" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == "existing"
    # With an upstream that agrees, the script writes exactly the committed cases: the fixture is its output.
    assert recorder.record(output, Settings(), upstream_class=RecursiveCharacterTextSplitter) == 0
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written["cases"] == FIXTURE["cases"] and written["sources"] == FIXTURE["sources"]
    assert recorder.render(written) == output.read_text(encoding="utf-8")
    assert recorder.main(["--check"]) == 0
    assert capsys.readouterr().out.strip().endswith("0 problem(s)")
    planted = tmp_path / "planted.json"
    broken = copy.deepcopy(FIXTURE)
    broken["cases"][0]["chunks"]["count"] += 1
    planted.write_text(json.dumps(broken), encoding="utf-8")
    assert recorder.main(["--check", "--fixture", str(planted)]) == 1


def test_an_incomplete_record_fails_the_check(tmp_path, capsys):
    document = next(entry["source"] for entry in FIXTURE["cases"] if entry["source"].endswith(".docx"))

    def check(change) -> int:
        fixture = copy.deepcopy(FIXTURE)
        change(fixture)
        path = tmp_path / "planted.json"
        path.write_text(json.dumps(fixture), encoding="utf-8")
        return recorder.main(["--check", "--fixture", str(path)])

    def no_cases(fixture):
        fixture["cases"] = []

    def no_synthetic_group(fixture):
        fixture["cases"] = [entry for entry in fixture["cases"] if entry["source"] != recorder.SYNTHETIC]

    def no_document_group(fixture):
        fixture["cases"] = [entry for entry in fixture["cases"] if entry["source"] != document]

    def no_document(fixture):  # its cases and its source entry both gone, while the corpus still has it
        no_document_group(fixture)
        del fixture["sources"][document]

    assert check(lambda fixture: None) == 0  # the committed record, every source present
    capsys.readouterr()
    for change, message in ((no_cases, "the fixture is not whole: sources with no case"),
                            (no_synthetic_group, "the fixture has no synthetic cases"),
                            (no_document_group, f"sources with no case ['{document}']"),
                            (no_document, f"{document}: in the corpus, but not recorded")):
        assert check(change) == 1, change.__name__
        assert message in capsys.readouterr().out, change.__name__


def test_a_document_absent_from_disk_fails_the_check_and_refuses_the_record(tmp_path, monkeypatch, capsys):
    configured = Settings().source_documents
    dropped = configured[0].name
    monkeypatch.setattr(Settings, "source_documents", property(lambda self: [path for path in configured if path.name != dropped]))
    sources, cases, missing = recorder.all_cases(Settings())
    assert missing == [dropped] and dropped not in sources and not any(case.source == dropped for case in cases)
    problems, counts = recorder.compare(FIXTURE, sources, cases)
    assert problems == [f"{dropped}: recorded, but not in the corpus now (absent, not changed); its inputs are not compared"]
    # A record that lacks the same document (its source entry and its cases) agrees with the incomplete corpus, so the
    # comparison alone accepts it; the check fails on the missing document whatever the record names (ORJ-01).
    truncated = copy.deepcopy(FIXTURE)
    del truncated["sources"][dropped]
    truncated["cases"] = [entry for entry in truncated["cases"] if entry["source"] != dropped]
    assert recorder.compare(truncated, sources, cases)[0] == []
    absent = f"{dropped}: a configured source document, not on disk; the corpus is not whole"
    capsys.readouterr()
    for name, fixture in (("complete.json", FIXTURE), ("truncated.json", truncated)):
        path = tmp_path / name
        path.write_text(json.dumps(fixture), encoding="utf-8")
        assert recorder.main(["--check", "--fixture", str(path)]) == 1, name
        assert absent in capsys.readouterr().out.splitlines(), name
    output = tmp_path / "fixture.json"
    output.write_text("existing", encoding="utf-8")
    assert recorder.record(output, Settings(), upstream_class=RecursiveCharacterTextSplitter) == 2
    assert "not on disk, so the corpus is not whole" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == "existing"


@pytest.mark.parametrize(("size", "overlap", "message"), [
    (0, 0, "chunk_size must be > 0, got 0"),
    (10, -1, "chunk_overlap must be >= 0, got -1"),
    (10, 11, "Got a larger chunk overlap (11) than chunk size (10), should be smaller."),
])
def test_the_constructor_refuses_what_the_release_refuses(size, overlap, message):
    with pytest.raises(ValueError) as refused:
        RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=overlap)
    assert str(refused.value) == message


def test_the_vendored_module_keeps_the_mit_notice_and_imports_only_the_standard_library():
    source = Path(text_splitter.__file__).read_text(encoding="utf-8")
    assert "MIT License" in source and "Copyright (c) LangChain, Inc." in source
    assert "The above copyright notice and this permission notice shall be included in all\ncopies or substantial" in (
        source.replace("\r\n", "\n"))
    assert [line for line in source.splitlines() if line.startswith(("import ", "from "))] == [
        "from __future__ import annotations", "import re"]
