"""Which authored lesson passages the grounded Claude tutor reads (P2-12-D-18).

The quotation path (contained answers) quotes the spans the retrieval gate returns, and that gate is tuned for verbatim
quotation: span-level, a floor of six whole-word hits (P1-D-04) and a module-index boost. For a model that may explain
and is free to abstain, that gate sends the wrong evidence: a one-term concept question ("What is a barren plateau?")
never reaches the floor, the module boost ranks a later module's span above the lesson that answers, a "Learner
question:" line (a question, not evidence) outranks the lesson's summary, and a passage is a fragment of a lesson.

This selector ranks lessons instead, over the authored lesson spans only (never a document span or a video chapter):

  * terms: the question's words minus stopwords, lightly stemmed (plural, -ing, -ed, -ation), matched as whole words
    against each lesson's title and authored text; "Learner question:" lines do not count, and no module boost;
  * weight: each matched term counts its inverse document frequency over the lessons (a word every lesson uses counts
    almost nothing), a little more when the lesson repeats it, and twice in the lesson's title;
  * floor: a lesson qualifies only with a summed weight of at least MIN_LESSON_SCORE, so an off-topic question (no
    course word, or only words every lesson uses) qualifies no lesson and makes no call;
  * scope: the lesson the learner is on comes first whenever it qualifies;
  * cut: at most claude_tutor.MAX_PASSAGES lessons, and only those scoring at least RELATIVE_CUT of the best one.

Each selected lesson is sent as one passage: its authored text, rebuilt from its span registry records in order
(overlaps merged, never a character that is not in a verified span), each record checked first (public plane, authored
item, an index entry of kind lesson, its content hash recomputed). A lesson longer than claude_tutor.MAX_PASSAGE_CHARS
keeps the whole spans that fit. The passage names every span it holds (EvidencePassage.span_ids), so an answer citing
it cites exactly the text it was given.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
import threading
from typing import Any
import weakref

from app.gateway import claude_tutor
from app.services.retrieval_p1 import QUERY_STOPWORDS
from app.services.spans import content_hash

# The least summed term weight that makes a lesson worth sending (about one distinctive course word).
MIN_LESSON_SCORE = 0.9
# A selected lesson scores at least this share of the best lesson's score.
RELATIVE_CUT = 0.3
LEARNER_QUESTION_PREFIX = "Learner question:"
# Short function words QUERY_STOPWORDS does not list (it drops nothing under three letters).
_SHORT_STOPWORDS = frozenset("a an as at be by do if in is it me my of on or so to up us we".split())
_WORD = re.compile(r"[a-z0-9]+")
_SUFFIXES = (("abilities", "abl"), ("ability", "abl"), ("ations", "at"), ("ation", "at"), ("ings", ""), ("ing", ""), ("ies", "y"), ("es", ""), ("ed", ""), ("s", ""))


def stem(word: str) -> str:
    """A light stem: one plural, -ing, -ed or -ation suffix off a word of five or more letters, then a final e (route
    and routing, plateau and plateaus, reformulation and reformulated meet)."""
    for suffix, replacement in _SUFFIXES:
        if len(word) >= 5 and word.endswith(suffix) and not word.endswith("ss"):
            word = word[: -len(suffix)] + replacement
            break
    return word[:-1] if len(word) >= 5 and word.endswith("e") else word


def terms(text: str) -> list[str]:
    """The stemmed words of a text, stopwords and single characters dropped."""
    return [stem(word) for word in _WORD.findall(text.lower())
            if len(word) >= 2 and word not in QUERY_STOPWORDS and word not in _SHORT_STOPWORDS]


@dataclass(frozen=True)
class LessonPassage:
    """One lesson's authored text as it may be sent: the verified records it is built from, in order, and the text."""

    lesson_slug: str
    title: str
    records: tuple[Any, ...]
    text: str
    title_terms: Counter
    body_terms: Counter
    body_pairs: frozenset


def _merged_text(records: list[Any]) -> tuple[str, list[Any]]:
    """The text of consecutive spans of one item, overlaps merged, at most MAX_PASSAGE_CHARS: whole spans only, in order,
    joined by a blank line where two spans do not touch. Returns the text and the records it holds."""
    text, end, kept = "", None, []
    for record in records:
        if end is None:
            piece = record.text
        elif record.start < end:
            piece = record.text[end - record.start:]
        else:
            piece = ("\n\n" if record.start > end else "") + record.text
        if len(text) + len(piece) > claude_tutor.MAX_PASSAGE_CHARS:
            break
        text += piece
        end = record.end if end is None else max(end, record.end)
        kept.append(record)
    return text, kept


def _scoring_text(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith(LEARNER_QUESTION_PREFIX))


class LessonPassageIndex:
    """The authored lessons of one course store, ready to rank."""

    def __init__(self, store: Any) -> None:
        groups: dict[tuple[str, int], list[Any]] = {}
        slugs: dict[tuple[str, int], str] = {}
        for record in store.span_registry.records:
            entry = store.entry(record.span_id)
            if (entry is None or entry.source_kind != "lesson" or not entry.lesson_slugs or record.plane != "public"
                    or record.item_kind != "authored" or not record.text.strip() or content_hash(record.text) != record.content_hash
                    or entry.content_hash != record.content_hash):
                continue
            key = (record.item_id, record.section_ordinal)
            groups.setdefault(key, []).append(record)
            slugs.setdefault(key, entry.lesson_slugs[0])
        lessons = []
        for key, records in groups.items():
            records.sort(key=lambda record: (record.start, record.end))
            text, kept = _merged_text(records)
            if not kept:
                continue
            title = kept[0].section_title
            body = terms(_scoring_text(text))
            lessons.append(LessonPassage(slugs[key], title, tuple(kept), text, Counter(terms(title)), Counter(body),
                                         frozenset(zip(body, body[1:]))))
        self.lessons = tuple(lessons)
        count = len(self.lessons)
        frequency = Counter(term for lesson in self.lessons for term in set(lesson.title_terms) | set(lesson.body_terms))
        # BM25's smoothed inverse document frequency: positive, and near zero for a word every lesson uses.
        self.idf = {term: math.log(1 + (count - seen + 0.5) / (seen + 0.5)) for term, seen in frequency.items()}

    def score(self, lesson: LessonPassage, question: str) -> float:
        """The lesson's weight for a question: each query word it holds (more if repeated, double in its title), plus
        each pair of consecutive query words it holds in the same order ("parameter shift", "barren plateau")."""
        sequence = terms(question)
        total = 0.0
        for pair in set(zip(sequence, sequence[1:])):
            if pair in lesson.body_pairs:
                total += self.idf.get(pair[0], 0.0) + self.idf.get(pair[1], 0.0)
        for term in set(sequence):
            weight = self.idf.get(term, 0.0)
            in_body = lesson.body_terms.get(term, 0)
            if in_body:
                total += weight * (1 + math.log(in_body))
            if lesson.title_terms.get(term):
                total += weight
        return total

    def select(self, question: str, lesson_slug: str | None = None, limit: int = claude_tutor.MAX_PASSAGES) -> list[LessonPassage]:
        scored = [(self.score(lesson, question), index, lesson) for index, lesson in enumerate(self.lessons)]
        qualified = [(score, index, lesson) for score, index, lesson in scored if score >= MIN_LESSON_SCORE]
        if not qualified:
            return []
        best = max(score for score, _, _ in qualified)
        ranked = sorted(((score, index, lesson) for score, index, lesson in qualified if score >= RELATIVE_CUT * best),
                        key=lambda item: (item[2].lesson_slug != lesson_slug, -item[0], item[1]))
        return [lesson for _, _, lesson in ranked[: max(min(limit, claude_tutor.MAX_PASSAGES), 0)]]


_lock = threading.Lock()
_indexes: "weakref.WeakKeyDictionary[Any, LessonPassageIndex]" = weakref.WeakKeyDictionary()


def lesson_index(store: Any) -> LessonPassageIndex:
    """The lesson index of a course store, built once per store (a rebuilt store gets its own)."""
    with _lock:
        index = _indexes.get(store)
        if index is None:
            index = LessonPassageIndex(store)
            _indexes[store] = index
        return index
