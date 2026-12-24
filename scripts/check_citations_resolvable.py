"""Check that every stored citation still resolves to its original span version (AC-12-6, PD-263, DI-410).

Run it in the checkout whose build it judges, with the export of scripts/export_citation_spans.py on standard input:
  python scripts/check_citations_resolvable.py --environment E < export.json

It reads no database, changes nothing and sends nothing. It builds the spans that a governed build of this checkout
serves, puts the exported span table into an SQLite database in memory and asks the application's own resolver
(app/services/span_resolver.py) for each citation. A claim holds a span id only, so it is resolved by its id. For a
citation the triple of span id, item version and text hash must also stand in the exported table or in the build: the
resolver alone accepts a span whose earlier version was replaced.

It prints one JSON object, `qcai-citation-resolution`, with counts only and no span id:
  stored = resolved_current + resolved_registered + unresolved
  withheld           resolved, but the build does not serve this document or video; no problem by itself
  legacy_unresolved  stored citations without a resolved span of schema 2, as the export counts them; no problem
  not_covered        four stores that also hold span ids and are not in the export

Codes in `problems`:
  time_in_the_future                the export is from after the clock
  build_differs_from_its_manifest   an item's version, span count or span_set_digest differs from the manifest
  unresolved                        a citation or claim does not resolve
  original_version_missing          a citation resolves, but its triple is neither in the table nor in the build
  unreadable                        the export counts a stored value that is no citation
  no_stored_citation                stored is 0
Exit codes: 0 every checked citation resolves; 1 a code in `problems`; 2 wrong arguments, unreadable input
(`input: <part>.<field>`; an export of another environment is `input: export.environment`, a variable of this process
that the application's settings refuse is `input: environment`) or closed output. No environment is refused.
The ROLLOUT_* variables of this process are not read.
The check cannot see an export that is false in itself.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from pydantic import ValidationError

from app.core.config_package import canonical_sha256
from app.core.corpus_governance import AUTHORED_ITEM_ID, CorpusGovernanceError, CorpusRegistry

if __package__:
    from . import phase12_packet as strict, rollback_by_digest as rollback
else:
    import phase12_packet as strict
    import rollback_by_digest as rollback

MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"
EXPORT, REPORT = "qcai-citation-span-export", "qcai-citation-resolution"
ENVIRONMENTS = ("development", "staging", "preview", "production")
PLACES = ("qa_interactions.citations", "tutor_turns.citations", "tutor_turns.claims")
CLAIMS = PLACES[2]
# These three counts are codes too: each one above 0 is a problem.
UNRESOLVED, ORIGINAL_MISSING, UNREADABLE = LOST = ("unresolved", "original_version_missing", "unreadable")
NOT_CHECKED = ("legacy_unresolved", UNREADABLE)
COUNTERS = ("stored", "resolved_current", "resolved_registered", "withheld", UNRESOLVED, ORIGINAL_MISSING, *NOT_CHECKED)
NOT_COVERED = ("response_ledger.entry", "v3_gold_labels.entry", "tutor_turn_idempotency.response_body", "evidential_cache_entries.value")

# The forms in which scripts/export_citation_spans.py copies a stored value.
SPAN_ID = re.compile(r"span-[0-9a-f]{64}")
ITEM_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,254}")
ITEM_VERSION = re.compile(r"sha256:[0-9a-f]{16}")
CORPUS_VERSION = re.compile(r"corpus-[0-9a-f]{16}")
WORD = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CITATION = {"item_id": ITEM_ID, "item_version": ITEM_VERSION, "content_hash": strict.SHA256}
SPAN = {"span_id": SPAN_ID, "scheme": WORD, "item_id": ITEM_ID, "item_version": ITEM_VERSION, "item_kind": WORD, "plane": re.compile("public"),
        "section_ordinal": None, "char_start": None, "char_end": None, "content_hash": strict.SHA256, "corpus_version_first_seen": WORD}
# The table has four more hash columns. The resolver does not read them and the export does not hold them.
NOT_EXPORTED = dict.fromkeys(("source_title_hash", "section_title_hash", "legacy_key_lexical", "legacy_key_semantic"), "0" * 64)
INTEGER = 2**31 - 1


# ----------------------------------------------------------------------------------------------------------- input


def read_export(data: bytes) -> dict[str, Any]:
    value = strict.envelope(strict.decode(data, "export"), EXPORT,
                            ("environment", "exported_utc", "citations", "not_checked", "registered_spans"), "export")
    strict.word(value["environment"], ENVIRONMENTS, "export.environment")
    strict.moment(value["exported_utc"], "export.exported_utc")
    part = "export.citations"
    for row in strict.items(value["citations"], part):
        strict.keys(row, ("place", "span_id", *CITATION, "count"), part)
        strict.word(row["place"], PLACES, f"{part}.place")
        strict.text(row["span_id"], SPAN_ID, f"{part}.span_id")
        for name, form in CITATION.items():
            if row["place"] == CLAIMS:
                strict.need(row[name] is None, f"{part}.{name}")
            else:
                strict.text(row[name], form, f"{part}.{name}")
        strict.count(row["count"], f"{part}.count", minimum=1)
    part = "export.not_checked"
    for place, counts in strict.keys(value["not_checked"], PLACES, part).items():
        strict.keys(counts, NOT_CHECKED, f"{part}.{place}")
        for name in NOT_CHECKED:
            strict.count(counts[name], f"{part}.{place}.{name}")
    part, seen = "export.registered_spans", set()
    for row in strict.items(value["registered_spans"], part):
        strict.keys(row, SPAN, part)
        for name, form in SPAN.items():
            if form is None:
                strict.need(strict.count(row[name], f"{part}.{name}") <= INTEGER, f"{part}.{name}")
            else:
                strict.text(row[name], form, f"{part}.{name}")
        # The table holds one row for each span id and item version.
        key = (row["span_id"], row["item_version"])
        strict.need(key not in seen, f"{part}.item_version")
        seen.add(key)
    return value


def read_resolution(value: Any, part: str) -> dict[str, Any]:
    """An object that this program printed, as corpus_refresh.py receives it."""
    strict.envelope(value, REPORT, ("environment", "exported_utc", "export_sha256", "build", *COUNTERS, "by_place", "not_covered", "problems"), part)
    strict.word(value["environment"], ENVIRONMENTS, f"{part}.environment")
    strict.moment(value["exported_utc"], f"{part}.exported_utc")
    strict.text(value["export_sha256"], strict.SHA256, f"{part}.export_sha256")
    build = strict.keys(value["build"], ("manifest_sha256", "corpus_version", "spans"), f"{part}.build")
    strict.text(build["manifest_sha256"], strict.SHA256, f"{part}.build.manifest_sha256")
    strict.text(build["corpus_version"], CORPUS_VERSION, f"{part}.build.corpus_version")
    strict.count(build["spans"], f"{part}.build.spans")
    places = strict.keys(value["by_place"], PLACES, f"{part}.by_place")
    for where, counts in ((part, value), *((f"{part}.by_place.{place}", strict.keys(places[place], COUNTERS, f"{part}.by_place.{place}")) for place in PLACES)):
        for name in COUNTERS:
            strict.count(counts[name], f"{where}.{name}")
    strict.need(value["not_covered"] == list(NOT_COVERED), f"{part}.not_covered")
    for code in strict.items(value["problems"], f"{part}.problems"):
        strict.text(code, strict.CODE, f"{part}.problems")
    return value


@contextmanager
def without_rollout() -> Iterator[None]:
    """Hide the ROLLOUT_* variables: the application's settings refuse them before the exit, and the exit needs these tools."""
    hidden = {name: os.environ.pop(name) for name in list(os.environ) if name.upper().startswith("ROLLOUT_")}
    try:
        yield
    finally:
        os.environ.update(hidden)


def governed(path: Path) -> CorpusRegistry:
    """The manifest as a governed build reads it (rollback_by_digest.governed_registry)."""
    try:
        return rollback.governed_registry(path)
    except ValidationError:
        # A variable of this process that the application refuses. The error's text would hold its value.
        raise strict.Unreadable("environment") from None


# ------------------------------------------------------------------------------------------------------- judgement


def _differs(registry: CorpusRegistry, spans: Any, items: dict[str, Any]) -> bool:
    from app.services.spans import span_set_digest

    ids: dict[str, list[str]] = {item_id: [] for item_id in items}
    for record in spans.records:
        ids[record.item_id].append(record.span_id)
    built = {item_id: (item.item_version, len(ids[item_id]), span_set_digest(ids[item_id])) for item_id, item in items.items()}
    return built != {item.item_id: (item.version, item.spans_count, item.spans_set_sha256) for item in registry.built_items if item.kind != "video"}


def _resolve(export: dict[str, Any], registry: CorpusRegistry, settings: Any, spans: Any) -> dict[str, Counter]:
    """The counts of each place, from the application's resolver over an own database in memory."""
    # These modules make the application's engine when they are imported.
    from sqlalchemy import create_engine, insert
    from sqlalchemy.orm import Session

    from app.db_models import CorpusSpan
    from app.schemas import Citation
    from app.services.span_resolver import SpanResolver

    table = export["registered_spans"]
    originals = {(row["span_id"], row["item_version"], row["content_hash"]) for row in table}
    originals.update((record.span_id, record.item_version, record.content_hash) for record in spans.records)
    served = {item.item_id for item in registry.approved_items} - {item.item_id for item in registry.withdrawn_approved()}
    by_place = {place: Counter(export["not_checked"][place]) for place in PLACES}
    resolver = SpanResolver(SimpleNamespace(settings=settings, span_registry=spans, corpus_version=registry.corpus_version))
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.connect() as connection, Session(bind=connection) as db:
            CorpusSpan.__table__.create(connection)
            if table:
                db.execute(insert(CorpusSpan), [{**row, **NOT_EXPORTED, "registered_by": "export"} for row in table])
            for row in export["citations"]:
                counts, count, span_id = by_place[row["place"]], row["count"], row["span_id"]
                counts["stored"] += count
                if row["place"] == CLAIMS:
                    found = resolver.resolve(span_id, db)
                else:
                    found = resolver.verify(Citation(chunk_id=span_id, span_id=span_id, item_id=row["item_id"], item_version=row["item_version"],
                                                     content_hash=row["content_hash"], source_title="", source_kind="", section_title="", excerpt=""), db)
                if found is None:
                    counts[UNRESOLVED] += count
                    continue
                counts["resolved_current" if found.current else "resolved_registered"] += count
                if row["place"] != CLAIMS and (span_id, row["item_version"], row["content_hash"]) not in originals:
                    counts[ORIGINAL_MISSING] += count
                if found.item_id != AUTHORED_ITEM_ID and found.item_id not in served:
                    counts["withheld"] += count
    finally:
        engine.dispose()
    return by_place


def check(export: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from app.services.spans import build_identity_registry

    try:
        registry = governed(MANIFEST)
    except CorpusGovernanceError:
        raise strict.Unreadable("manifest") from None
    settings = registry.settings.model_copy(update={"source_assets_root": str(REPO_ROOT)})
    spans, items = build_identity_registry(settings, include_unapproved=False)
    by_place = _resolve(export, registry, settings, spans)
    totals = {name: sum(counts[name] for counts in by_place.values()) for name in COUNTERS}
    judged = (
        ("time_in_the_future", strict.moment(export["exported_utc"], "export.exported_utc") > strict.now()),
        ("build_differs_from_its_manifest", _differs(registry, spans, items)),
        *((name, totals[name] > 0) for name in LOST),
        ("no_stored_citation", totals["stored"] == 0),
    )
    problems = [code for code, found in judged if found]
    return int(bool(problems)), {
        "report": REPORT, "format_version": 1, "environment": export["environment"], "exported_utc": export["exported_utc"],
        "export_sha256": canonical_sha256(export),
        "build": {"manifest_sha256": registry.manifest_sha256, "corpus_version": registry.corpus_version, "spans": len(spans)},
        **totals, "by_place": {place: {name: counts[name] for name in COUNTERS} for place, counts in by_place.items()},
        "not_covered": list(NOT_COVERED), "problems": problems}


def main(argv: list[str] | None = None) -> int:
    parser = strict.Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--environment", required=True, choices=ENVIRONMENTS, help="the environment that the export names")
    args = parser.parse_args(argv)

    @without_rollout()
    def work() -> tuple[int, dict[str, Any]]:
        export = read_export(strict.read_stdin("export"))
        strict.need(export["environment"] == args.environment, "export.environment")
        return check(export)

    head = {"report": REPORT, "format_version": 1, "environment": args.environment, "state": "refused"}
    return strict.finish(work, head=head, unreadable=2)


if __name__ == "__main__":
    raise SystemExit(main())
