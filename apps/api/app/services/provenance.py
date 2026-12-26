"""Citation provenance over span identity (plan Phase 2 tasks 2.2-2.4, G; Phase 2 spec 2.3, 3.9, 4.15).

A native citation (schema 2) names a span record: span_id (also chunk_id), item id and version, offsets and the
sha256 of the full span text; corpus_version is a field, never an id input. Phase 1's evidence_provenance, which
hashed the corpus version into the id (E-45), is gone.

Reading a stored citation (AC-2-3 reading, spec 0.3): a v0, v1 or unresolved v2 citation reads back as
legacy_unresolved, provisional and labelled "unverified historical reference", never as resolved; a resolved v2
citation is re-verified against the resolver and downgraded if it no longer resolves. In a governed build a
citation of an item the manifest does not approve is withheld ([R13]).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.corpus_governance import AUTHORED_ITEM_ID, CorpusRegistry
from app.core.structured_logging import FIELDS
from app.schemas import Citation, LabelledSource, SearchResult, StoredCitation, StoredSource, WithheldSource

if TYPE_CHECKING:  # pragma: no cover
    from app.services.span_resolver import SpanResolver

LOGGER = logging.getLogger("qcai.citations")
UNRESOLVED_LABEL = "unverified historical reference"
CITATION_SCHEMA = 2


def provisional_flag(resolution: str, settings: Settings) -> bool:
    """AC-1-13 until lifted: only a resolved citation, and only with CITATION_PROVISIONAL_LIFT_ENABLED (plan G)."""
    return not (bool(settings.citation_provisional_lift_enabled) and resolution == "resolved")


def native_citation(result: SearchResult, *, corpus_version: str, settings: Settings) -> Citation:
    return Citation(
        chunk_id=result.span_id or result.chunk_id,
        span_id=result.span_id or result.chunk_id,
        corpus_version=corpus_version,
        content_hash=result.content_hash,
        source_title=result.source_title,
        source_kind=result.source_kind,
        section_title=result.title,
        excerpt=result.excerpt,
        timestamp_label=None,
        source_filename=result.source_filename,
        provisional=provisional_flag("resolved", settings),
        citation_schema=CITATION_SCHEMA,
        item_id=result.item_id,
        item_version=result.item_version,
        start=result.start,
        end=result.end,
        resolution="resolved",
        migration_status="native",
        near_floor=result.near_floor,
    )


def _unresolved(citation: Citation, reason: str | None, settings: Settings) -> Citation:
    return citation.model_copy(
        update={
            "resolution": "legacy_unresolved",
            "unresolved_reason": reason or citation.unresolved_reason,
            "label": UNRESOLVED_LABEL,
            "provisional": provisional_flag("legacy_unresolved", settings),
        }
    )


def _approved(citation: Citation, registry: CorpusRegistry, settings: Settings) -> bool:
    """Check both identities. A stale filename must not substitute for an item that lost approval."""
    item, filename = citation.item_id, citation.source_filename
    if item and registry.is_private_item(item):
        return False
    if filename:
        if citation.citation_schema == CITATION_SCHEMA and citation.resolution == "resolved" and not item:
            return False
        return (registry.is_servable_asset(filename)
                and (not item or registry.span_item_id(filename) == item))
    if item == AUTHORED_ITEM_ID and citation.source_kind == "lesson":
        # Public authored lessons have no file and do not use the document public_service flag.
        authored = registry.authored_item
        if authored is None:
            return not settings.enforce_corpus_governance
        return authored.plane == "public" and registry._item_bound(authored) and not registry._withdrawn(authored)
    # Pre-migration, unidentified references may be displayed as unverified in development only.
    return (not settings.enforce_corpus_governance and not item
            and (citation.citation_schema < CITATION_SCHEMA or citation.resolution == "legacy_unresolved"))


def _validated(raw: Any) -> Citation | None:
    """Validate the wire representation too. A damaged string must never break an entire response."""
    if not isinstance(raw, dict):
        return None
    try:
        citation = Citation.model_validate(raw, strict=True)
        citation.model_dump_json()
    except (ValidationError, PydanticSerializationError):
        return None
    return citation if citation.citation_schema in (0, 1, CITATION_SCHEMA) else None


def _report_unresolved() -> None:
    LOGGER.warning("A stored citation no longer resolves", extra={FIELDS: {"event": "citations.unresolved_on_read"}})


def _misidentified(citation: Citation, registry: CorpusRegistry) -> bool:
    item, filename = citation.item_id, citation.source_filename
    return bool(citation.citation_schema == CITATION_SCHEMA and citation.resolution == "resolved"
                and item and filename and not registry.is_private_item(item)
                and registry.is_servable_asset(filename) and registry.span_item_id(filename) != item)


def label_stored_citation(
    raw: Any,
    *,
    resolver: "SpanResolver",
    db: Session | None,
    settings: Settings,
    registry: CorpusRegistry,
) -> Citation | None:
    """A stored citation as a learner may see it, or None when it is withheld."""
    citation = _validated(raw)
    if citation is None:
        return None
    if not _approved(citation, registry, settings):
        # Loss of approval is not a verification failure. A false item ID on a still-servable
        # file, however, must not suppress the existing canary stop when verification fails.
        if _misidentified(citation, registry) and resolver.verify(citation, db) is None:
            _report_unresolved()
        return None

    expected = citation.item_id
    if not expected and citation.source_filename:
        expected = registry.span_item_id(citation.source_filename)
    conflict = False
    for identifier in {citation.span_id, citation.chunk_id}:
        if identifier:
            items = resolver.known_items(identifier, db)
            if any(registry.is_private_item(item) for item in items) or (expected and items and expected not in items):
                conflict = True
                break
    if citation.citation_schema != CITATION_SCHEMA or citation.resolution != "resolved":
        return None if conflict else _unresolved(citation, citation.unresolved_reason, settings)
    if resolver.verify(citation, db) is None:
        _report_unresolved()
        return None if conflict else _unresolved(citation, "not_resolvable_on_read", settings)
    if conflict:
        return None
    return citation.model_copy(update={"provisional": provisional_flag("resolved", settings), "label": None})


def stored_sources(
    stored: object, *, resolver: "SpanResolver", db: Session, settings: Settings, registry: CorpusRegistry,
) -> list[StoredSource]:
    """The position in the original list is the number in the answer, including holes and duplicates."""
    sources: list[StoredSource] = []
    if not isinstance(stored, list):
        return sources
    for number, raw in enumerate(stored, 1):
        citation = label_stored_citation(raw, resolver=resolver, db=db, settings=settings, registry=registry)
        if citation is None:
            sources.append(WithheldSource(number=number, state="withheld"))
        else:
            state = "unresolved" if citation.resolution == "legacy_unresolved" else "shown"
            sources.append(LabelledSource(number=number, state=state, citation=StoredCitation(**citation.model_dump())))
    return sources


def is_withheld_unapproved(raw: Any, *, settings: Settings, registry: CorpusRegistry) -> bool:
    """Count lost approval in governed reads. Malformed entries and unknown schemas do not count."""
    if not settings.enforce_corpus_governance:
        return False
    citation = _validated(raw)
    return citation is not None and not _approved(citation, registry, settings)
