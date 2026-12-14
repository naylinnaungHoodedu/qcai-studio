"""Record, or check, the chunks of langchain-text-splitters 1.1.2 that the vendored splitter must reproduce (P2-12-D-46).

app.services.text_splitter is a copy of langchain-text-splitters 1.1.2's RecursiveCharacterTextSplitter, so the API no
longer installs the package (and, through langchain-core and langsmith, orjson). Span ids hash each chunk's offsets and
text, so the copy must give exactly the package's chunks. This script splits two sets of inputs:

  corpus     every section body of every source document on disk (parse_docx_sections) and every section body of the
             authored item (spans.canonical_authored: the lessons and their readings), at the config package's
             chunk_size and chunk_overlap. These are all the texts spans.build_spans and the frozen AC-2-5 search
             (retrieval_legacy_p1, the same bodies at the same 700/120) split.
  synthetic  handwritten edge cases and seeded random texts (separators of every kind, words longer than a chunk, text
             with no separator, non-ASCII whitespace) at several chunk sizes and overlaps, generated here, not stored.

  --record   needs langchain-text-splitters 1.1.2 installed (a virtual environment from a lock before P2-12-D-46's end,
             e.g. main at 8b4dae5). It splits every input with the package and with the vendored copy, and writes the
             fixture only when every chunk of every input is identical (exit 1 and nothing written otherwise).
  --check    needs no LangChain package: the vendored copy against the fixture (exit 1 on a difference).

The fixture holds no source text: each input is its sha256 and length, and its chunks their count and the sha256 of the
chunk list. Each source (a document file, the authored item) carries the sha256 it had when recorded. While a source is
unchanged its inputs must be exactly the recorded ones and every one is compared; a source that has since changed is
compared on the inputs it still shares with the record. The synthetic inputs are always compared in full.

Run: python scripts/record_text_splitter_fixture.py --record     (writes apps/api/tests/data/text_splitter_langchain_1_1_2.json)
     python scripts/record_text_splitter_fixture.py --check
Exit 0 on success, 1 on a difference, 2 when --record cannot reach the package release. No network, no subprocess.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import random
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
for path in (REPO_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.core.config_package import get_config_package  # noqa: E402
from app.services.content_assembler import MODULE_BLUEPRINTS  # noqa: E402
from app.services.docx_parser import parse_docx_sections  # noqa: E402
from app.services.spans import AUTHORED_ITEM_ID, canonical_authored  # noqa: E402
from app.services.text_splitter import UPSTREAM, RecursiveCharacterTextSplitter  # noqa: E402

FIXTURE = API_ROOT / "tests" / "data" / "text_splitter_langchain_1_1_2.json"
SYNTHETIC = "synthetic"
SYNTHETIC_SIZES = ((700, 120), (200, 0), (60, 15), (25, 0), (12, 11), (7, 3), (3, 3), (1, 0))
SYNTHETIC_SEED = 20261214
HANDWRITTEN = (
    "",
    " ",
    "\n",
    "\n\n\n\n",
    "a",
    "ab cd",
    "  leading and trailing whitespace  ",
    "word " * 300,
    "x" * 2500,
    "line one\nline two\n\nparagraph two\n\n\nparagraph three after three newlines\n",
    "tabs\tand no-break em spaces\r\nwindows line\r\n\r\nends\r\n",
    "量子計算と人工知能" * 60,
    "emoji \U0001f9ea test " * 80,
    ("Key idea: a qubit budget bounds the circuit width.\nKey note: routing adds swaps.\n\n" * 12)
    + "Learner question: " + "why " * 150,
)
RANDOM_TEXTS = 24
RANDOM_SEPARATORS = (" ", "  ", "\n", "\n\n", "\n\n\n", "\t", " \n", "\n ", " ", "\r\n")
RANDOM_LETTERS = "abcdefghijklmnopqrstuvwxyzQ-.,é"


@dataclass(frozen=True)
class Case:
    label: str
    source: str
    text: str
    chunk_size: int
    chunk_overlap: int

    def key(self) -> tuple[str, int, int]:
        return sha256_text(self.text), self.chunk_size, self.chunk_overlap


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def synthetic_texts() -> list[str]:
    texts = list(HANDWRITTEN)
    rng = random.Random(SYNTHETIC_SEED)
    for _ in range(RANDOM_TEXTS):
        target = rng.randrange(50, 4000)
        parts: list[str] = []
        size = 0
        while size < target:
            length = rng.choice((1, 2, 3, 5, 8, 13, 21, 34)) if rng.random() < 0.97 else rng.randrange(100, 900)
            parts.append("".join(rng.choice(RANDOM_LETTERS) for _ in range(length)))
            parts.append(rng.choice(RANDOM_SEPARATORS))
            size += len(parts[-2]) + len(parts[-1])
        texts.append("".join(parts))
    return texts


def synthetic_cases() -> list[Case]:
    return [Case(f"synthetic text {index} at {size}/{overlap}", SYNTHETIC, text, size, overlap)
            for index, text in enumerate(synthetic_texts()) for size, overlap in SYNTHETIC_SIZES]


def corpus_cases(settings: Settings) -> tuple[dict[str, str], list[Case]]:
    """The sha256 of each source and every text the API splits, at the config package's sizes."""
    package = get_config_package(settings)
    size, overlap = int(package.splitter["chunk_size"]), int(package.splitter["chunk_overlap"])
    sources: dict[str, str] = {}
    cases: list[Case] = []
    for path in settings.source_documents:
        if not path.exists():
            continue
        sources[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        cases.extend(Case(f"{path.name} section {ordinal}", path.name, record.body, size, overlap)
                     for ordinal, record in enumerate(parse_docx_sections(path)))
    authored = canonical_authored(MODULE_BLUEPRINTS, item_version="text-splitter-fixture")
    sources[AUTHORED_ITEM_ID] = sha256_text(authored.text)
    cases.extend(Case(f"{AUTHORED_ITEM_ID} section {section.ordinal}", AUTHORED_ITEM_ID, section.body, size, overlap)
                 for section in authored.sections)
    return sources, cases


def chunk_record(chunks: list[str]) -> dict:
    encoded = json.dumps(chunks, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"count": len(chunks), "sha256": hashlib.sha256(encoded).hexdigest()}


def vendored_split(case: Case) -> list[str]:
    return RecursiveCharacterTextSplitter(chunk_size=case.chunk_size, chunk_overlap=case.chunk_overlap).split_text(case.text)


def case_entry(case: Case, chunks: list[str]) -> dict:
    return {"label": case.label, "source": case.source, "chunk_size": case.chunk_size, "chunk_overlap": case.chunk_overlap,
            "input_sha256": sha256_text(case.text), "input_length": len(case.text), "chunks": chunk_record(chunks)}


def upstream_splitter_class(version_of: Callable[[str], str] = importlib.metadata.version):
    """The package's RecursiveCharacterTextSplitter at the release UPSTREAM names; raises LookupError otherwise."""
    library, version, class_name = UPSTREAM
    try:
        installed = version_of(library)
    except importlib.metadata.PackageNotFoundError as error:
        raise LookupError(f"{library} is not installed; --record needs {library}=={version}") from error
    if installed != version:
        raise LookupError(f"{library} {installed} is installed; --record needs {library}=={version}")
    module = __import__("langchain_text_splitters", fromlist=[class_name])
    return getattr(module, class_name)


def upstream_differences(cases: Iterable[Case], upstream_class) -> list[str]:
    """Every case whose chunks from the package differ from the vendored copy's, chunk by chunk."""
    problems = []
    for case in cases:
        expected = upstream_class(chunk_size=case.chunk_size, chunk_overlap=case.chunk_overlap).split_text(case.text)
        actual = vendored_split(case)
        if actual != expected:
            first = next((index for index, (a, b) in enumerate(zip(actual, expected)) if a != b), min(len(actual), len(expected)))
            problems.append(f"{case.label}: the vendored copy gives {len(actual)} chunks, the package {len(expected)}; "
                            f"first difference at chunk {first}")
    return problems


def build_fixture(sources: dict[str, str], cases: list[Case], recorded_with: dict[str, str]) -> dict:
    return {
        "about": ("The chunks of langchain-text-splitters 1.1.2's RecursiveCharacterTextSplitter over every text the API "
                  "splits and over synthetic cases (P2-12-D-46). Written by scripts/record_text_splitter_fixture.py "
                  "--record only when the vendored app.services.text_splitter gave the same chunks for every input; "
                  "never edited by hand. No source text: inputs and chunk lists are sha256 digests."),
        "upstream": dict(zip(("library", "version", "class"), UPSTREAM, strict=True)),
        "recorded_with": recorded_with,
        "sources": {**sources, SYNTHETIC: synthetic_digest(case for case in cases if case.source == SYNTHETIC)},
        "cases": [case_entry(case, vendored_split(case)) for case in cases],
    }


def synthetic_digest(cases: Iterable[Case]) -> str:
    return sha256_text("\n".join(f"{case.label}|{sha256_text(case.text)}" for case in cases))


def render(fixture: dict) -> str:
    """Two-space JSON with one case per line, LF line ends."""
    head = {key: value for key, value in fixture.items() if key != "cases"}
    text = json.dumps(head, indent=2, ensure_ascii=False)[:-2]
    lines = [json.dumps(case, ensure_ascii=False, separators=(", ", ": ")) for case in fixture["cases"]]
    return text + ',\n  "cases": [\n    ' + ",\n    ".join(lines) + "\n  ]\n}\n"


def compare(fixture: dict, sources: dict[str, str], cases: list[Case]) -> tuple[list[str], dict[str, int]]:
    """The differences between the vendored copy's chunks and the fixture, and how many inputs were compared.

    An unchanged source (and the synthetic set, always) must split exactly the recorded inputs, every one compared; a
    changed source is compared on the inputs it still shares with the record (by digest and sizes)."""
    problems: list[str] = []
    if tuple(fixture["upstream"][key] for key in ("library", "version", "class")) != UPSTREAM:
        problems.append(f"the fixture records {fixture['upstream']}, the vendored copy reproduces {UPSTREAM}")
    current_sources = {**sources, SYNTHETIC: synthetic_digest(case for case in cases if case.source == SYNTHETIC)}
    recorded_by_source: dict[str, list[dict]] = {}
    for entry in fixture["cases"]:
        recorded_by_source.setdefault(entry["source"], []).append(entry)
    current_by_source: dict[str, list[Case]] = {}
    for case in cases:
        current_by_source.setdefault(case.source, []).append(case)
    counts = {"compared": 0, "unchanged_sources": 0, "changed_sources": 0}
    for source, recorded in recorded_by_source.items():
        current = current_by_source.get(source, [])
        if current_sources.get(source) == fixture["sources"].get(source):
            counts["unchanged_sources"] += 1
            if [(entry["label"], entry["input_sha256"], entry["chunk_size"], entry["chunk_overlap"]) for entry in recorded] != [
                    (case.label, *case.key()) for case in current]:
                problems.append(f"{source}: unchanged since the record, but its inputs are not the recorded ones")
                continue
            pairs = list(zip(recorded, current, strict=True))
        else:
            if source == SYNTHETIC:
                problems.append("the synthetic inputs are not the recorded ones (the generator changed)")
                continue
            counts["changed_sources"] += 1
            by_key = {case.key(): case for case in current}
            pairs = [(entry, by_key[key]) for entry in recorded
                     if (key := (entry["input_sha256"], entry["chunk_size"], entry["chunk_overlap"])) in by_key]
        for entry, case in pairs:
            counts["compared"] += 1
            actual = chunk_record(vendored_split(case))
            if actual != entry["chunks"]:
                problems.append(f"{case.label}: {actual['count']} chunks ({actual['sha256'][:12]}), recorded "
                                f"{entry['chunks']['count']} ({entry['chunks']['sha256'][:12]})")
    return problems, counts


def all_cases(settings: Settings) -> tuple[dict[str, str], list[Case]]:
    sources, cases = corpus_cases(settings)
    return sources, cases + synthetic_cases()


def record(output: Path, settings: Settings, upstream_class=None) -> int:
    try:
        upstream_class = upstream_class or upstream_splitter_class()
    except LookupError as error:
        print(f"refused: {error}")
        return 2
    sources, cases = all_cases(settings)
    problems = upstream_differences(cases, upstream_class)
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} input(s) differ; nothing written")
        return 1
    recorded_with = {"python": platform.python_version(), UPSTREAM[0]: UPSTREAM[1]}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(render(build_fixture(sources, cases, recorded_with)).encode("utf-8"))
    print(f"{len(cases)} inputs identical to {UPSTREAM[0]} {UPSTREAM[1]}; wrote {output}")
    return 0


def check(fixture_path: Path, settings: Settings) -> int:
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    problems, counts = compare(fixture, *all_cases(settings))
    for problem in problems:
        print(problem)
    print(f"text splitter fixture: {counts['compared']} inputs compared, {counts['unchanged_sources']} unchanged and "
          f"{counts['changed_sources']} changed sources, {len(problems)} problem(s)")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--record", action="store_true", help="split with the package and the copy; write when identical")
    action.add_argument("--check", action="store_true", help="the vendored copy against the fixture; writes nothing")
    parser.add_argument("--fixture", type=Path, default=FIXTURE, help="the fixture to write or check")
    args = parser.parse_args(argv)
    settings = Settings()
    return record(args.fixture, settings) if args.record else check(args.fixture, settings)


if __name__ == "__main__":
    sys.exit(main())
