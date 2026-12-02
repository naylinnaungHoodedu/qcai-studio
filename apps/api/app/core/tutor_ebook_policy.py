"""Approved editions and page-specific egress permissions for the Claude tutor."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class ClearedPages:
    """Inclusive PDF pages covered by an Anthropic-use grant and a privacy review."""
    first: int
    last: int
    licence_reference: str
    privacy_reference: str

    def covers(self, page: int, page_count: int) -> bool:
        return (1 <= self.first <= page <= self.last <= page_count
                and bool(self.licence_reference.strip()) and bool(self.privacy_reference.strip()))


@dataclass(frozen=True)
class Book:
    name: str
    title: str
    identity: str
    pages: int
    digest: str
    cue: str
    cleared_pages: tuple[ClearedPages, ...]
    publication_ids: tuple[str, ...]


POLICY = Path(__file__).resolve().parents[1] / "services" / "approved_tutor_ebooks.json"
def _book(entry: dict) -> Book:
    pages = tuple(ClearedPages(**grant) for grant in entry["cleared_pages"])
    return Book(**{**entry, "cleared_pages": pages, "publication_ids": tuple(entry["publication_ids"])})


BOOKS = tuple(_book(entry) for entry in json.loads(POLICY.read_text(encoding="utf-8")))
PUBLIC_IDS_BY_TITLE = {book.title: book.publication_ids for book in BOOKS}
