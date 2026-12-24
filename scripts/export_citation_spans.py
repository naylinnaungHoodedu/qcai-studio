"""Export the stored citations and the registered spans (AC-12-6, PD-263, DI-410), read only.

Run from a checkout of the serving commit:
  python scripts/export_citation_spans.py --environment E [--output NEW_FILE]

It prints one JSON object, `qcai-citation-span-export`, that scripts/check_citations_resolvable.py and
scripts/corpus_refresh.py read. The object holds span ids, corpus item ids and versions, text hashes, positions and
counts. It never holds a row, turn or account id, a time of a citation, a question, an answer, an excerpt or a title.
An item id is checked by its form only (lower-case letters, digits and . _ -), so a stored word of that form is copied.

  citations         equal citations added together, sorted by place, span, item, version and hash. A claim holds only
                    span ids, so its three other fields are null
  not_checked       for each place: legacy_unresolved, a stored citation that is not schema 2 with resolution
                    `resolved`, or a claim's reference to such a citation of the same turn; unreadable, a stored value
                    that is no citation
  registered_spans  every row of corpus_spans in the order of registration, which decides between two versions of a span
The places are qa_interactions.citations, tutor_turns.citations and tutor_turns.claims. Four other stores hold span ids
and are not read: response_ledger.entry, v3_gold_labels.entry, tutor_turn_idempotency.response_body and
evidential_cache_entries.value. Run the citation migration first: it decides which old citations have a span.

The database is read in one read-only transaction with one snapshot (scripts/read_only_export.py).
Exit codes: 0 the whole object was written; 1 the database was read and cannot give the export (export_too_large,
stored_value_refused); 2 wrong arguments, or nothing could be judged (database_not_named, other_environment,
settings_refused, database_not_found, database_uri_refused, database_not_read_only, database_failed, output_exists, output_not_allowed,
output_failed, failed). A refusal prints its code on standard error and nothing on standard output, except
output_failed, which can leave a part of the object there: use the exit code or --output.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
import json
from pathlib import Path
import re
import sys
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "apps" / "api"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts import read_only_export as shared  # noqa: E402
from scripts.read_only_export import Refused, Rows, seconds  # noqa: E402

REPORT, FORMAT_VERSION = "qcai-citation-span-export", 1
PLACES = ("qa_interactions.citations", "tutor_turns.citations", "tutor_turns.claims")
REFUSALS = dict(shared.COMMON_REFUSALS)
# A stored value is copied only when it has the form of its field, so no text with a space or a capital letter leaves.
SPAN_ID = re.compile(r"span-[0-9a-f]{64}")
ITEM_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,254}")
ITEM_VERSION = re.compile(r"sha256:[0-9a-f]{16}")
HASH = re.compile(r"[0-9a-f]{64}")
WORD = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
# A distinct citation takes at least this many bytes in the export, which bounds how many of them are held in memory.
MIN_CITATION_BYTES = 170


def _has(form: re.Pattern, value: Any) -> bool:
    return isinstance(value, str) and form.fullmatch(value) is not None


def _stored_list(raw: str | None) -> list | None:
    """The stored JSON array; an absent value is an empty one; None for a value that is no array."""
    if raw is None or raw.strip() in ("", "null"):
        return []
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


class Tally:
    """The citations of the three places, added together."""

    def __init__(self) -> None:
        self.counts: Counter = Counter()
        self.not_checked = {place: {"legacy_unresolved": 0, "unreadable": 0} for place in PLACES}

    def _add(self, place: str, *citation: str | None) -> None:
        self.counts[(PLACES.index(place), *citation)] += 1
        if len(self.counts) * MIN_CITATION_BYTES > shared.MAX_BYTES:
            raise Refused("export_too_large")

    def citations(self, place: str, raw: str | None) -> set[str]:
        """Counts one stored array; returns the ids that only a legacy citation of this row has."""
        values, legacy, resolved = _stored_list(raw), set(), set()
        if values is None:
            self.not_checked[place]["unreadable"] += 1
            return legacy
        for value in values:
            if not isinstance(value, dict):
                self.not_checked[place]["unreadable"] += 1
            elif type(value.get("citation_schema")) is int and value["citation_schema"] == 2 and value.get("resolution") == "resolved":
                span_id = value.get("span_id") or value.get("chunk_id")
                fields = (value.get("item_id"), value.get("item_version"), value.get("content_hash"))
                if _has(SPAN_ID, span_id) and all(_has(form, field) for form, field in zip((ITEM_ID, ITEM_VERSION, HASH), fields, strict=True)):
                    self._add(place, span_id, *fields)
                    resolved.add(span_id)
                else:
                    self.not_checked[place]["unreadable"] += 1
            elif isinstance(value.get("chunk_id"), str) or value.get("resolution") == "legacy_unresolved":
                self.not_checked[place]["legacy_unresolved"] += 1
                names = (value.get(name) for name in ("span_id", "chunk_id", "legacy_span_id", "legacy_chunk_id"))
                legacy.update(name for name in names if isinstance(name, str) and name)
            else:
                self.not_checked[place]["unreadable"] += 1
        return legacy - resolved

    def claims(self, place: str, raw: str | None, legacy: set[str]) -> None:
        values = _stored_list(raw)
        for claim in [None] if values is None else values:
            ids = claim.get("cited_span_ids") if isinstance(claim, dict) else None
            for span_id in ids if isinstance(ids, list) else [None]:
                if isinstance(span_id, str) and span_id in legacy:
                    self.not_checked[place]["legacy_unresolved"] += 1
                elif _has(SPAN_ID, span_id):
                    self._add(place, span_id, None, None, None)
                else:
                    self.not_checked[place]["unreadable"] += 1

    def rows(self) -> Iterator[dict]:
        for key in sorted(self.counts, key=lambda key: (key[0], *(part or "" for part in key[1:]))):
            place, span_id, item_id, item_version, content_hash = key
            yield {"place": PLACES[place], "span_id": span_id, "item_id": item_id, "item_version": item_version, "content_hash": content_hash,
                   "count": self.counts[key]}


def _stored(db: Any, model: Any, *columns: str) -> Iterator[Any]:
    """The named JSON columns of every row as their stored text, in batches by primary key."""
    from sqlalchemy import Text, cast, select

    after = None
    while True:
        query = select(model.id, *(cast(getattr(model, name), Text).label(name) for name in columns)).order_by(model.id).limit(shared.BATCH)
        rows = db.execute(query if after is None else query.where(model.id > after)).all()
        if not rows:
            return
        yield from rows
        after = rows[-1].id


def tally(db: Any) -> Tally:
    from app.db_models import QAInteraction, TutorTurn

    result = Tally()
    for row in _stored(db, QAInteraction, "citations"):
        result.citations("qa_interactions.citations", row.citations)
    for row in _stored(db, TutorTurn, "citations", "claims"):
        legacy = result.citations("tutor_turns.citations", row.citations)
        result.claims("tutor_turns.claims", row.claims, legacy)
    return result


def registered_spans(db: Any, target: Rows) -> None:
    from sqlalchemy import select

    from app.db_models import CorpusSpan

    forms = {"span_id": SPAN_ID, "scheme": WORD, "item_id": ITEM_ID, "item_version": ITEM_VERSION, "item_kind": WORD, "plane": WORD,
             "section_ordinal": None, "char_start": None, "char_end": None, "content_hash": HASH, "corpus_version_first_seen": WORD}
    after = None
    while True:
        query = select(CorpusSpan.id, *(getattr(CorpusSpan, name) for name in forms)).order_by(CorpusSpan.id).limit(shared.BATCH)
        rows = db.execute(query if after is None else query.where(CorpusSpan.id > after)).all()
        if not rows:
            return
        for row in rows:
            values = {name: getattr(row, name) for name in forms}
            if any(type(values[name]) is not int if form is None else not _has(form, values[name]) for name, form in forms.items()):
                raise Refused("stored_value_refused")
            target.add(values)
        after = rows[-1].id


def build(db: Any, target: IO[bytes], *, environment: str) -> None:
    now = shared.clock()
    stored = tally(db)
    with Rows() as citations, Rows() as spans:
        for row in stored.rows():
            citations.add(row)
        registered_spans(db, spans)
        shared.compose([("report", REPORT), ("format_version", FORMAT_VERSION), ("environment", environment), ("exported_utc", seconds(now)),
                        ("citations", citations), ("not_checked", stored.not_checked), ("registered_spans", spans)], target)


def main(argv: list[str] | None = None, *, engine: Any = None, stdout: IO[bytes] | None = None) -> int:
    args = shared.base_parser(__doc__).parse_args(argv)
    return shared.run(args, lambda db, target: build(db, target, environment=args.environment), refusals=REFUSALS,
                      engine=engine, stdout=stdout)


if __name__ == "__main__":
    sys.exit(main())
