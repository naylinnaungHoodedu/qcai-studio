"""Which authored lesson passages the grounded Claude tutor reads (P2-12-D-18).

The quotation path (contained answers) quotes the spans the retrieval gate returns, and that gate is tuned for verbatim
quotation: span-level, a floor of six whole-word hits (P1-D-04) and a module-index boost. For a model that may explain
and is free to abstain, that gate sends the wrong evidence: a one-term concept question ("What is a barren plateau?")
never reaches the floor, the module boost ranks a later module's span above the lesson that answers, a "Learner
question:" line (a question, not evidence) outranks the lesson's summary, and a passage is a fragment of a lesson.

This selector ranks lessons instead, over the authored lesson spans only (never a document span or a video chapter):

  * terms: the question's words minus stopwords, lightly stemmed (singular and plural, -ing, -ed, -ation, -ise and
    -ize spellings meet), matched as whole words against each lesson's title and authored text; "Learner question:"
    lines do not count, and no module boost;
  * weight: each matched term counts its inverse document frequency over the lessons (a word every lesson uses counts
    almost nothing), a little more when the lesson repeats it, and twice in the lesson's title;
  * learner words only: a follow-up the orchestrator frames ("Previous question: ...", "Follow-up question: ...") is
    decided on its own words, never the framing. It is scored with the previous question only when its own words
    only frame it ("why?", "give an example") or it is a course question on its own words whose distinctive words a
    lesson the previous question selects holds ("what about noise?"); otherwise it is a new question, scored alone. So
    an off-topic follow-up selects nothing after an on-topic question too, even sharing a course word with some lesson;
  * course question: a question selects anything only when one lesson holds at least two of its distinctive words
    (its only one, when it has one), or when every distinctive word is a course word and a lesson's title holds one of
    them ("Why is routing hard?"). A word that (almost) every lesson uses ("quantum"), the course's subject
    ("computing", when the question has another distinctive word), a word that only frames a question ("stand for",
    "define", "example") and an everyday word the lessons use only in passing ("time", "best") are not distinctive; a
    word no lesson uses is. So a question with no course word, or sharing only one course word with any lesson ("a joke
    about finance", "the noise of a jet engine"), selects nothing and makes no call; an off-topic one that shares two
    may still make one, and the prompt then makes Claude abstain;
  * floor: in a course question, a lesson qualifies with a summed weight of at least MIN_LESSON_SCORE and at least one
    of the question's distinctive words (the routing lesson holds "routing", not "qubit", and answers "What is qubit
    routing?");
  * scope: the lesson the learner is on comes first when it qualifies and is a strong match (among the best
    MAX_PASSAGES by score, or at least PROMOTE_SHARE of the best score); a weak one keeps its place in score order;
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
# A course question has a lesson that holds at least this many of its distinctive words (its only one, when it has one).
MIN_MATCHED_TERMS = 2
# A word whose inverse document frequency is below this is used by (almost) every lesson: not distinctive.
UBIQUITOUS_IDF = 0.15
# The current lesson comes first when it scores at least this share of the best (or is among the best by score).
PROMOTE_SHARE = 0.5
# The orchestrator's framing of a follow-up (TutorOrchestrator._resolve_query); its labels are never scored.
PREVIOUS_LABEL = "Previous question: "
FOLLOW_UP_LABEL = "\nFollow-up question: "
LEARNER_QUESTION_PREFIX = "Learner question:"
# Short function words QUERY_STOPWORDS does not list (it drops nothing under three letters).
_SHORT_STOPWORDS = frozenset("a an as at be by do if in is it me my of on or so to up us we".split())
_WORD = re.compile(r"[a-z0-9]+")
_SUFFIXES = (("isations", "is"), ("isation", "is"), ("isers", "is"), ("iser", "is"), ("abilities", "abl"),
             ("ability", "abl"), ("ations", "at"), ("ation", "at"), ("ings", ""), ("ing", ""), ("ies", "y"), ("es", ""),
             ("ed", ""), ("s", ""))
# A plural "-es" whose "e" belongs to the plural, not the word (processes, approaches, boxes); any other "-es" loses only
# its s (gates, cases, routes).
_ES_PLURAL = ("sses", "shes", "ches", "xes", "zes")
_VOWELS = frozenset("aeiou")


def stem(word: str) -> str:
    """A light stem: -ize spelt -ise, then one plural, -ing, -ed, -ation or -isation suffix off a word of five or more
    letters (a plural s off a four-letter word ending in a consonant and s: vqcs), then a final e. Route, routes and
    routing; gate and gates; plateau and plateaus; reformulation and reformulated; optimize, optimise and optimisation
    meet."""
    word = word.replace("iz", "is")
    if len(word) == 4 and word.endswith("s") and word[2] not in _VOWELS and word[2] != "s":
        return word[:-1]
    for suffix, replacement in _SUFFIXES:
        if len(word) >= 5 and word.endswith(suffix) and not word.endswith("ss"):
            if suffix == "es" and not word.endswith(_ES_PLURAL):
                suffix, replacement = "s", ""
            word = word[: -len(suffix)] + replacement
            break
    return word[:-1] if len(word) >= 5 and word.endswith("e") else word


# Words that frame a question rather than name its subject ("What does NISQ stand for?", "Define decoherence", "Give an
# example of ..."): still scored, never counted as one of the question's distinctive words.
FRAME_TERMS = frozenset(stem(word) for word in """
    affect affects answer basic basically briefly call called concept context define defined definition detail details
    difference differences example examples happen happens idea important meaning matter overview purpose refer refers
    practice role simple simply stand stands summarise summarize summary term terms word words
    """.split())
# Everyday words the lessons use only in passing ("coherence time", "is best interpreted"): still scored, never
# distinctive, and a follow-up that names one is not a continuation of the previous question ("What time is it?").
EVERYDAY_TERMS = frozenset(stem(word) for word in "best better time times".split())
# The course's subject ("quantum computing"): distinctive only when a question has no other distinctive word ("What is
# quantum computing?"); else it would make "How is quantum computing used in finance?" need a lesson that says both.
SUBJECT_TERMS = frozenset(stem(word) for word in "computing computer computers".split())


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


def learner_questions(question: str) -> tuple[str, str | None]:
    """(the learner's question, the previous question or None): the orchestrator's follow-up framing taken apart, its
    labels dropped; any other text is the learner's question as it is."""
    if question.startswith(PREVIOUS_LABEL) and FOLLOW_UP_LABEL in question:
        previous, _, follow_up = question[len(PREVIOUS_LABEL):].rpartition(FOLLOW_UP_LABEL)
        return follow_up, previous
    return question, None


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
        return self._score(lesson, terms(question))

    def _score(self, lesson: LessonPassage, sequence: list[str], ignore: frozenset = frozenset()) -> float:
        total = 0.0
        for pair in set(zip(sequence, sequence[1:])):
            if pair in lesson.body_pairs and not ignore.intersection(pair):
                total += self.idf.get(pair[0], 0.0) + self.idf.get(pair[1], 0.0)
        for term in set(sequence) - ignore:
            weight = self.idf.get(term, 0.0)
            in_body = lesson.body_terms.get(term, 0)
            if in_body:
                total += weight * (1 + math.log(in_body))
            if lesson.title_terms.get(term):
                total += weight
        return total

    def distinctive(self, sequence: list[str]) -> set[str]:
        """The distinctive words of a question: every word but those (almost) every lesson uses, those that only frame a
        question, everyday words and, when another word is left, the course's subject; a word no lesson uses is
        distinctive (it is what makes "the noise of a jet engine" not a course question)."""
        words = {term for term in sequence
                 if term not in FRAME_TERMS and term not in EVERYDAY_TERMS
                 and (term not in self.idf or self.idf[term] >= UBIQUITOUS_IDF)}
        return words - SUBJECT_TERMS if words - SUBJECT_TERMS else words

    @staticmethod
    def _holds(lesson: LessonPassage, term: str) -> bool:
        return bool(lesson.body_terms.get(term) or lesson.title_terms.get(term))

    def is_course_question(self, sequence: list[str]) -> bool:
        """Whether one lesson holds at least MIN_MATCHED_TERMS of the question's distinctive words (its only one, when
        it has one), or every distinctive word is a course word and a lesson's title holds one of them ("Why is routing
        hard?"): one shared course word beside a word no lesson uses ("a joke about finance") is not a course
        question."""
        words = self.distinctive(sequence)
        if not words:
            return False
        need = min(MIN_MATCHED_TERMS, len(words))
        if any(sum(1 for term in words if self._holds(lesson, term)) >= need for lesson in self.lessons):
            return True
        return all(term in self.idf for term in words) and any(
            lesson.title_terms.get(term) for lesson in self.lessons for term in words)

    def _sequence(self, question: str) -> list[str]:
        """The words to score: the learner's own question. A framed follow-up is decided on its own words: it is scored
        with the previous question (the previous question's words, then its own) when its words only frame it ("why?",
        "explain more", "give an example"), or when it is a course question on its own words and a lesson the previous
        question selects holds one of its distinctive words ("and what about noise?"). Anything else is a new question,
        scored alone: an off-topic follow-up ("Tell me a joke about finance", "What time is it?") selects nothing even
        when one of its words is in some lesson, and a new course question ("What is QUBO?") selects its own lessons."""
        follow_up, previous = learner_questions(question)
        own = terms(follow_up)
        if previous is None:
            return own
        before = terms(previous)
        words = self.distinctive(own)
        if not words:
            return own if any(term in EVERYDAY_TERMS for term in own) else before + own
        if self.is_course_question(own) and any(
                self._holds(lesson, term) for _, _, lesson in self._ranked(before) for term in words):
            return before + own
        return own

    def _ranked(self, sequence: list[str]) -> list[tuple[float, int, LessonPassage]]:
        """The lessons a question's words qualify, best first: none unless it is a course question; else each lesson
        holding one of its distinctive words, scoring at least MIN_LESSON_SCORE and RELATIVE_CUT of the best. The
        course's subject is not scored when it is not distinctive ("quantum computing" in a finance question does not
        rank the one lesson that says "quantum computing" first)."""
        if not self.is_course_question(sequence):
            return []
        words = self.distinctive(sequence)
        ignore = SUBJECT_TERMS - words
        qualified = [(score, index, lesson) for index, lesson in enumerate(self.lessons)
                     if any(self._holds(lesson, term) for term in words)
                     and (score := self._score(lesson, sequence, ignore)) >= MIN_LESSON_SCORE]
        if not qualified:
            return []
        best = max(score for score, _, _ in qualified)
        return sorted(((score, index, lesson) for score, index, lesson in qualified if score >= RELATIVE_CUT * best),
                      key=lambda item: (-item[0], item[1]))

    def select(self, question: str, lesson_slug: str | None = None, limit: int = claude_tutor.MAX_PASSAGES) -> list[LessonPassage]:
        ranked = self._ranked(self._sequence(question))
        if not ranked:
            return []
        best = ranked[0][0]
        cap = max(min(limit, claude_tutor.MAX_PASSAGES), 0)
        current = next((position for position, item in enumerate(ranked) if item[2].lesson_slug == lesson_slug), None)
        if current is not None and (current < cap or ranked[current][0] >= PROMOTE_SHARE * best):
            ranked.insert(0, ranked.pop(current))
        return [lesson for _, _, lesson in ranked[:cap]]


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
