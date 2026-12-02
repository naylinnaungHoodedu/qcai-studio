"""Tutor-only excerpts of the three owner-approved, page-aligned ebook extractions.

The raw books live outside the checkout. Only public bibliographic locators leave
this module for display or persistence. Excerpt text goes to the grounded gateway.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
import json
import logging
import math
from pathlib import Path
import re

from app.core.tutor_ebook_policy import BOOKS, Book, ClearedPages
from app.gateway.claude_tutor import MAX_PASSAGE_CHARS, MAX_PASSAGES, source_text_is_safe
from app.services.spans import content_hash, span_id_for
from app.services.tutor_passages import FRAME_TERMS, learner_questions, terms

LOGGER = logging.getLogger(__name__)


SOURCE_WORDS = set(terms("paper papers book books ebook volume workshop proceedings industry source author authors "
                         "attribute report describe according 2025 2026 study research")) | FRAME_TERMS
SOURCE_REQUEST = re.compile(
    r"\b(?:the|this|that|which|workshop|research|industry|2025|2026)\s+(?:papers?|books?|ebooks?|workshops?|volumes?|proceedings)\b"
    r"|\b(?:industry use cases|workshop proceedings)\b", re.I)
QUBIT_COUNT = re.compile(r"\b\d[\d,]*[\s-]*(?:qubits?\b|q\s*\))", re.I)
VOLUME_CUE = re.compile(r"\b(?:qc\s*\+\s*ai|industr(?:y|ial)\s+(?:use|volume)|paper|proceedings|workshop|volume|books?)\b", re.I)
DEPENDENT_QUESTION = re.compile(r"\b(?:it|its|they|their|those|these|that study|that approach)\b|^\s*(?:and|why|how so)\b", re.I)
TECHNICAL_NAME = re.compile(r"\b(?:[A-Z]{3,}[\w-]*|[A-Z][a-z]+[A-Z][A-Za-z]*)\b")
DATE_PHRASE = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}\b", re.I)
PDF_PAGES = re.compile(r"\bPDF\s+pp?\.\s*(\d+(?:\s*(?:,|and|[–-])\s*\d+)*)", re.I)
EXPLICIT_PAGE = re.compile(r"\bPDF\s+(?:p\.\s*|page\s+)(\d+)\b", re.I)


@dataclass(frozen=True)
class Excerpt:
    book: Book
    page: int
    start: int
    text: str
    span_id: str
    digest: str
    words: frozenset[str]
    paper_title: str = ""

    @property
    def item_id(self) -> str:
        return f"ebook-{self.book.identity}-p{self.page}"

    @property
    def locator(self) -> str:
        return f"{self.book.title}, PDF p. {self.page}"

    def matches(self, citation) -> bool:
        return (citation.source_kind == "approved_ebook" and citation.span_id == self.span_id
                and citation.content_hash == self.digest and citation.item_id == self.item_id
                and citation.item_version == self.book.digest and citation.start == self.start
                and citation.end == self.start + len(self.text))


def _excerpts(book: Book, page: int, raw: str):
    # Offsets always refer to the original page text in the pinned JSONL.
    # Start a paper at its abstract, past the author and affiliation block.
    abstract = re.search(r"(?mi)^\s*Abstract\s*[.:]", raw)
    header = re.match(r"[^\S\n]*(?:\d{1,3}\s{2,}[^\n]*|[^\n]+\s{2,}\d{1,3})\n", raw)
    start = abstract.end() if abstract else (header.end() if header else 0)
    # Check the entire candidate range before chunking, so even an identifier
    # that straddles two excerpts cannot leave in pieces.
    candidate = raw[start:]
    if not source_text_is_safe(candidate, publication_ids=book.publication_ids):
        # Recover complete, isolated prose paragraphs on mixed pages. An
        # unsafe paragraph and its immediate neighbours stay out, including
        # a byline or contact detail wrapped across a paragraph boundary.
        blocks = list(re.finditer(r"\S[^\n]*(?:\n(?![ \t]*\n)[^\n]*)*", candidate))
        bad = {i for i, m in enumerate(blocks)
               if not source_text_is_safe(m.group(), publication_ids=book.publication_ids)}
        if bad:
            for i, m in enumerate(blocks):
                if any(j in bad for j in (i-1, i, i+1)):
                    continue
                if 80 <= len(m.group()) <= MAX_PASSAGE_CHARS and re.search(r"[.!?]\s*$", m.group()):
                    yield _excerpt(book, page, start + m.start(), m.group())
        for m in re.finditer(r"(?mi)^[ \t]*(?:ISBN|ISSN)\b[^\n]*", candidate):
            line = m.group()
            if (any(identifier in line for identifier in book.publication_ids)
                    and len(line) <= MAX_PASSAGE_CHARS and source_text_is_safe(line, publication_ids=book.publication_ids)):
                yield _excerpt(book, page, start + m.start(), line)
        return
    while start < len(raw):
        hard_end = min(start + MAX_PASSAGE_CHARS, len(raw))
        stop = min(start + 1050, hard_end)
        if stop < len(raw):
            # Keep a numerical list or explanation together when its sentence
            # ends within the gateway bound. Offsets still name the exact text.
            ending = re.search(r"[.!?](?=\s|$)|\n\s*\n", raw[stop:hard_end])
            if ending:
                stop += ending.end()
            elif hard_end == len(raw):
                stop = hard_end
            else:
                boundary = raw.rfind(" ", stop, hard_end)
                stop = boundary if boundary >= 0 else hard_end
        text = raw[start:stop]
        if text.strip():
            yield _excerpt(book, page, start, text)
        start = stop


def _excerpt(book: Book, page: int, start: int, text: str) -> Excerpt:
    digest = content_hash(text)
    span_id = span_id_for(f"ebook-{book.identity}-p{page}", start, start + len(text), digest)
    words = set(_search_terms(text))
    if DATE_PHRASE.search(text):
        words.add("eventdate")
    if QUBIT_COUNT.search(text):
        words.update(("qubit", "count"))
    return Excerpt(book, page, start, text, span_id, digest, frozenset(words))


def _search_terms(text: str) -> list[str]:
    text = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=[a-z])", "", text)
    text = re.sub(r"\beds?\.(?=\s|$)|\b(?:editors?|edited)\b", " editor ", text, flags=re.I)
    return terms(text)


def _paper_title(raw: str) -> str:
    """The first heading on a paper opening page, ahead of its byline."""
    if not re.search(r"(?mi)^\s*Abstract\s*[.:]", raw):
        return ""
    heading = re.split(r"\n[ \t]*\n", raw.strip(), maxsplit=1)[0]
    title = " ".join(heading.split())
    if 8 <= len(title) <= 240 and "@" not in title:
        return title
    return ""


class EbookIndex:
    def __init__(self, excerpts: list[Excerpt]):
        self.by_id = {entry.span_id: entry for entry in excerpts}
        freq = Counter(term for entry in excerpts for term in entry.words)
        self.idf = {term: math.log((len(excerpts) + 1) / count) for term, count in freq.items()}
        self.pairs = {}
        self.tf = {}
        self.title_terms = {entry.paper_title: frozenset(_search_terms(entry.paper_title))
                            for entry in excerpts if entry.paper_title}
        self.title_terms[""] = frozenset()
        for entry in excerpts:
            tokens = _search_terms(entry.text)
            self.tf[entry.span_id] = Counter(tokens)
            self.pairs[entry.span_id] = set(zip(tokens, tokens[1:]))

    def _source_scope(self, text: str) -> tuple[set[str], bool]:
        named = {book.identity for book in BOOKS if re.search(book.cue, text, re.I)}
        if re.search(r"\b(?:both|the two)\s+(?:workshop\s+)?(?:proceedings|workshops)\b", text, re.I):
            named.update(book.identity for book in BOOKS if "workshop" in book.title.lower())
        topic = any(self.idf.get(term, 0) >= 2.5 for name in TECHNICAL_NAME.findall(text) for term in terms(name))
        if not topic:
            words = set(_search_terms(text)) - SOURCE_WORDS
            topic = any(len(words & title) >= 3 and any(self.idf.get(w, 0) >= 3 for w in words & title)
                        for title in self.title_terms.values())
        section = re.search(r"\b(?:chapter|section|table|figure)\s+\d+[A-Za-z]?\b", text, re.I)
        return named, bool(SOURCE_REQUEST.search(text) or (named and (VOLUME_CUE.search(text) or section
                                                                     or EXPLICIT_PAGE.search(text))) or topic)

    def passage_limit(self, question: str) -> int:
        current, _ = learner_questions(question)
        named, _ = self._source_scope(current)
        return MAX_PASSAGES if len(named) > 1 else MAX_PASSAGES - 1

    def _referenced_note(self, lessons, named: set[str], query: set[str]):
        """The strongest relevant public lesson note that names primary pages."""
        notes = []
        for lesson in lessons:
            for line in lesson.text.splitlines():
                if not line.startswith(("Key note:", "Key idea:")):
                    continue
                references = PDF_PAGES.findall(line)
                if not references:
                    continue
                sources = {b.identity for b in BOOKS if re.search(b.cue, line, re.I)}
                if len(sources) != 1 or (named and sources.isdisjoint(named)):
                    continue
                words = set(_search_terms(line)) - SOURCE_WORDS
                hits = words & query
                if len(hits) >= 2 and any(self.idf.get(w, 0) >= 2 for w in hits):
                    score = sum(self.idf.get(w, 0) for w in sorted(hits))
                    pages = [int(n) for ref in references for n in re.findall(r"\d+", ref)]
                    notes.append((score, sources.pop(), pages, words, line.partition(":")[2].strip()))
        return max(notes, key=lambda note: note[0]) if notes else None

    def _lesson_references(self, lessons, named: set[str], query: set[str], ranked):
        ref = self._referenced_note(lessons, named, query)
        if ref is None:
            return []
        _, book, pages, words, _ = ref
        preferred = []
        for page in dict.fromkeys(pages):
            candidates = [pair for pair in ranked if pair[1].book.identity == book and pair[1].page == page]
            if candidates:
                preferred.append(max(candidates, key=lambda pair: pair[0] + sum(
                    self.idf[w] for w in sorted(words & pair[1].words))))
        return preferred

    def comparison_note(self, question: str, lessons, cited_ids: tuple[str, ...]) -> tuple[str, str] | None:
        """An authored comparison beside an answer citing one of its primary pages."""
        current, _ = learner_questions(question)
        named, _ = self._source_scope(current)
        if len(named) != 1:
            return None
        ref = self._referenced_note(lessons, named, set(_search_terms(current)) - SOURCE_WORDS)
        if ref is None:
            return None
        _, book_id, pages, _, note = ref
        if len(set(pages)) < 2 or not note or len(note) > 1000:
            return None
        for span_id in cited_ids:
            part = self.by_id.get(span_id)
            if part and part.book.identity == book_id and part.page in pages:
                return span_id, note
        return None

    def select(self, question: str, limit: int, prior_questions: tuple[str, ...] = (), *, lessons=()) -> list[Excerpt]:
        current, previous = learner_questions(question)
        named, scoped = self._source_scope(current)
        context_terms = set()
        if not named and previous and DEPENDENT_QUESTION.search(current):
            for prior in (previous, *reversed(prior_questions)):
                prior_named, prior_scoped = self._source_scope(prior)
                if prior_scoped:
                    named, scoped = prior_named, True
                    context_terms = set(_search_terms(prior)) - SOURCE_WORDS
                    break
        if limit <= 0 or not scoped:
            return []
        limit = min(limit, MAX_PASSAGES)
        sequence = [term for term in _search_terms(current) if term not in SOURCE_WORDS]
        if re.search(r"\b(?:when|date|dates)\b", current, re.I):
            sequence.append("eventdate")
        query = set(sequence)
        exact_pages = {int(n) for n in EXPLICIT_PAGE.findall(current)} if len(named) == 1 else set()
        if not query:
            query = context_terms
        if not query:
            return []
        ranked = []
        for excerpt in self.by_id.values():
            if named and excerpt.book.identity not in named:
                continue
            if exact_pages and excerpt.page not in exact_pages:
                continue
            title_hits = query & self.title_terms[excerpt.paper_title]
            hits = query & excerpt.words
            contextual_hit = bool(hits and context_terms & excerpt.words)
            if not hits and not exact_pages:
                continue
            if (len(hits | title_hits) < min(2, len(query)) and not contextual_hit
                    and not exact_pages and not (named and "eventdate" in hits)):
                continue
            if not named and not any(self.idf[word] >= 1.5 for word in hits):
                continue
            tf = self.tf[excerpt.span_id]
            score = sum(self.idf[word] * (1 + 0.25 * math.log(max(tf[word], 1))) for word in sorted(hits))
            if len(title_hits) >= 2:
                score += sum(0.7 * self.idf.get(word, 0) for word in sorted(title_hits))
            for pair in zip(sequence, sequence[1:]):
                if pair in self.pairs[excerpt.span_id]:
                    score += 0.5 * (self.idf[pair[0]] + self.idf[pair[1]])
            score += sum(0.35 * self.idf[word] for word in sorted(context_terms & excerpt.words))
            # A venue/date or editorial-credit query concerns a publication.
            # Keep a term in the body of a cited reference from outranking
            # the same metadata in the publication's opening pages.
            if named and query & {"eventdate", "editor", "isbn", "issn", "publish"}:
                score *= 1.0 + 1.0 / math.sqrt(excerpt.page)
            ranked.append((score, excerpt))
        selected = []
        pages = set()
        ordered = sorted(ranked, key=lambda pair: -pair[0])
        # A comparison needs evidence from each explicitly named volume.
        if len(named) > 1:
            by_book = {}
            for pair in ordered:
                candidates = by_book.setdefault(pair[1].book.identity, {})
                candidates.setdefault(pair[1].page, pair)
            # Allocate distinct pages round-robin so a populous volume cannot
            # consume all remaining evidence slots in a comparison.
            lists = [list(candidates.values())[:limit] for candidates in by_book.values()]
            ordered = [items[i] for i in range(limit) for items in lists if i < len(items)]
        elif len(ordered) > 1:
            # Independent subquestions can require different pages of one book.
            # Use each explicit subquestion as a retrieval query before filling
            # the remaining slots from the whole-question ranking.
            clauses = re.split(r"[;?]\s+|\s+and\s+(?=what\b|how\b|which\b|why\b|when\b|where\b)", current, flags=re.I)
            if len(clauses) > 1:
                leaders = []
                for clause in clauses:
                    focus = set(_search_terms(clause)) - SOURCE_WORDS
                    if len(focus) < 2:
                        continue
                    leader = max(ordered, key=lambda pair: sum(self.idf[w] for w in sorted(focus & pair[1].words)))
                    if len(focus & leader[1].words) >= 2:
                        leaders.append(leader)
                ordered = [*leaders, *ordered]
        if len(named) == 1 and lessons:
            ordered = [*self._lesson_references(lessons, named, query, ranked), *ordered]
        for _, item in ordered:
            if (item.book.identity, item.page) in pages:
                continue
            pages.add((item.book.identity, item.page))
            selected.append(item)
            if len(selected) == limit:
                break
        return selected


@lru_cache(maxsize=2)
def load_index(directory: str, disabled_ebooks: frozenset[str] = frozenset()) -> EbookIndex:
    entries = []
    for book in BOOKS:
        if book.identity in disabled_ebooks or not book.cleared_pages:
            continue
        try:
            data = (Path(directory) / book.name).read_bytes()
            if hashlib.sha256(data).hexdigest() != book.digest:
                raise ValueError("digest mismatch")
            rows = data.splitlines()
            if len(rows) != book.pages:
                raise ValueError("page count mismatch")
            checked = []
            title = ""
            for page, row in enumerate(rows, 1):
                record = json.loads(row)
                if (record["book_id"], record["page"], record["n_pages"]) != (book.identity, page, book.pages):
                    raise ValueError("invalid page identity")
                if any(grant.covers(page, book.pages) for grant in book.cleared_pages):
                    title = _paper_title(record["text"]) or title
                    checked.extend(replace(part, paper_title=title) for part in _excerpts(book, page, record["text"]))
                else:
                    title = ""
            entries.extend(checked)
        except (OSError, ValueError, KeyError) as exc:
            LOGGER.warning("Approved tutor ebook unavailable: %s (%s)", book.identity, type(exc).__name__)
    return EbookIndex(entries)
