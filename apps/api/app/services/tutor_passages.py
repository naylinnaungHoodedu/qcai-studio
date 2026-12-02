"""Which authored lesson passages the grounded Claude tutor reads (P2-12-D-18).

The quotation path (contained answers) quotes the spans the retrieval gate returns, and that gate is tuned for verbatim
quotation: span-level, a floor of six whole-word hits (P1-D-04) and a module-index boost. For a model that may explain
and is free to abstain, that gate sends the wrong evidence: a one-term concept question ("What is a barren plateau?")
never reaches the floor, the module boost ranks a later module's span above the lesson that answers, a "Learner
question:" line (a question, not evidence) outranks the lesson's summary, and a passage is a fragment of a lesson.

This selector ranks lessons instead, over the authored lesson spans only (never a document span or a video chapter), by
one rule (owner decision P2-12-D-23, "let Claude judge"): a question that shares no course word with the authored
lessons selects nothing and makes no call; one that shares at least one selects the best-matching lessons, and Claude
answers from them or abstains.

  * course word: a word of an authored lesson (its title or text, the template's own labels such as "Key note:" not
    counted), lightly stemmed (singular and plural, -ing, -ed, -ation, -ise and -ize spellings meet), of two or more
    characters, that is no function word and does not only ask for an explanation (FUNCTION_WORDS, FRAMING_WORDS);
  * rank: each course word of the question a lesson holds counts its inverse document frequency over the lessons (a word
    every lesson uses counts almost nothing), a little more when the lesson repeats it, again in the lesson's title, and
    again for each pair of consecutive question words it holds in that order; no module boost;
  * cut: at most claude_tutor.MAX_PASSAGES lessons, and only those scoring at least RELATIVE_CUT of the best one; the
    lesson the learner is on comes first when it matches and is a strong match (among the best MAX_PASSAGES by score, or
    at least PROMOTE_SHARE of the best score);
  * "this lesson", "this module", "this page" (or "the current ..."): the lesson the learner is on, sent first; the
    question's other words are judged as above. Without a current lesson such a question selects nothing;
  * follow-up (the orchestrator's framing, "Previous question: ...", "Follow-up question: ..."; its labels are never
    scored): decided on its own words. One that shares a course word ("does noise make it worse?") keeps the previous
    topic and adds its own: the lessons of both in turn, the previous question's best first. One that only refers back
    (refers_back: "why?", "give me an example", "is it safe?") selects what the previous question selects. Any other
    ("and Germany?", "What is 2+2?"), and one about this lesson, is a new question. "Is it raining?" has the form of "Is
    it safe?", so after a course question it selects that question's lessons, and Claude declines.

Each selected lesson is sent as one passage: its authored text, rebuilt from its span registry records in order
(overlaps merged, never a character that is not in a verified span), each record checked first (public plane, authored
item, an index entry of kind lesson, its content hash recomputed). A lesson longer than claude_tutor.MAX_PASSAGE_CHARS
keeps the whole spans that fit. The passage names every span it holds (EvidencePassage.span_ids), so an answer citing
it cites exactly the text it was given.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import zip_longest
import math
import re
import threading
from typing import Any
import unicodedata
import weakref

from app.gateway import claude_tutor
from app.services.retrieval_p1 import QUERY_STOPWORDS
from app.services.spans import content_hash

# A selected lesson scores at least this share of the best lesson's score.
RELATIVE_CUT = 0.25
# The current lesson comes first when it scores at least this share of the best (or is among the best by score).
PROMOTE_SHARE = 0.5
# The orchestrator's framing of a follow-up (TutorOrchestrator._resolve_query); its labels are never scored.
PREVIOUS_LABEL = "Previous question: "
FOLLOW_UP_LABEL = "\nFollow-up question: "
# The labels of the authored text template (spans.authored_body): not words of a lesson.
_LABEL = re.compile(r"^(?:Key idea|Key note|Formula or diagram prompt|Learner question): ", flags=re.M)
_LEARNER_QUESTION = re.compile(r"^Learner question: .*$", flags=re.M)
# The lesson the learner is on, whatever it is called.
_THIS_LESSON = re.compile(r"\b(?:this|current)\s+(?:lesson|module|page)\b", flags=re.I)
# The plural of an acronym ("VQAs"), which the stem of a lower-case word cannot tell from a word ending in s ("bias").
_ACRONYM_PLURAL = re.compile(r"\b([A-Z][A-Z0-9]+)s\b")
# Letters and digits of any script; an ASCII word beside another script's letters is a word of its own.
_WORD = re.compile(r"[a-z0-9]+|[^\W_a-z0-9]+")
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


# Function words: the query stopwords (nothing under three letters) and the short ones, with the parts of a contraction
# and the forms typed without its apostrophe.
FUNCTION_WORDS = QUERY_STOPWORDS | frozenset("""
    a am an as at be by d do go he i if in is it ll m me my no of oh ok on or re s so t to up us ve we
    across against along although among another either else every however instead maybe neither perhaps quite rather
    several since though unless whether within
    cant couldn didnt doesnt dont hadn hasn haven im isnt ive shouldn thats wasn weren whats wouldn
    """.split())
# Words that only ask for an explanation or speak about the one just given, a closed set in three kinds: what the learner
# asks for, how it should be said, and how the learner took it. They name no subject, so a follow-up made of them and
# function words refers back, and alone they make no course question. A word that can be a subject of the course
# ("noise", "practice", "context") does not belong here; a lesson word outside the set keeps the topic by itself.
FRAMING_WORDS = frozenset("""
    answer clarify continue define definition detail details difference elaborate example examples expand explanation
    meaning rephrase repeat show summarise summarize summary reason reasons word words
    brief briefly deeper easier plain short shorter simple simpler simplify simply
    confused understand understood sorry sure
    """.split())


# The pronouns that refer to what was just said.
BACK_REFERENCES = frozenset("it its this that these those they them their".split())


def _tokens(text: str) -> list[str]:
    """Every word of a text, in any script, case and accents folded."""
    text = "".join(char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char))
    return _WORD.findall(_ACRONYM_PLURAL.sub(r"\1", text).casefold())


def words(text: str) -> list[str]:
    """The words of a text that are no function or framing words."""
    return [word for word in _tokens(text) if word not in FUNCTION_WORDS and word not in FRAMING_WORDS]


def refers_back(text: str) -> bool:
    """Whether a follow-up with no course word is only about what was just said: it has no words of its own ("why?", "give
    me an example"), or a pronoun and the one word said of it ("is it safe?", "how do I avoid that?")."""
    own = words(text)
    return not own or (len(own) == 1 and not BACK_REFERENCES.isdisjoint(_tokens(text)))


def terms(text: str) -> list[str]:
    """The stemmed words of a text that can be course words (two or more characters)."""
    return [stem(word) for word in words(text) if len(word) >= 2]


@dataclass(frozen=True, eq=False)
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
            body = terms(_LABEL.sub("", _LEARNER_QUESTION.sub("", text)))
            # A word only a learner question uses counts once: it is the lesson's word, but a question is no explanation.
            once = set(terms(_LABEL.sub("", text))) - set(body)
            lessons.append(LessonPassage(slugs[key], title, tuple(kept), text, Counter(terms(title)), Counter([*body, *once]),
                                         frozenset(zip(body, body[1:]))))
        self.lessons = tuple(lessons)
        count = len(self.lessons)
        frequency = Counter(term for lesson in self.lessons for term in set(lesson.title_terms) | set(lesson.body_terms))
        # BM25's smoothed inverse document frequency: positive, and near zero for a word every lesson uses.
        self.idf = {term: math.log(1 + (count - seen + 0.5) / (seen + 0.5)) for term, seen in frequency.items()}

    def score(self, lesson: LessonPassage, question: str) -> float:
        """The lesson's weight for a question: each course word it holds (more if repeated, again in its title), plus
        each pair of consecutive question words it holds in the same order ("parameter shift", "barren plateau"). Zero
        exactly when the lesson holds no course word of the question."""
        sequence = terms(question)
        total = 0.0
        for pair in set(zip(sequence, sequence[1:])):
            if pair in lesson.body_pairs:
                total += min(self.idf[pair[0]], self.idf[pair[1]])
        for term in set(sequence):
            weight = self.idf.get(term, 0.0)
            in_body = lesson.body_terms.get(term, 0)
            if in_body:
                total += weight * (1 + math.log(in_body))
            if lesson.title_terms.get(term):
                total += weight
        return total

    def _ranked(self, question: str, lesson_slug: str | None) -> list[LessonPassage]:
        """The best-matching lessons of one question, best first; none when it shares no course word, or asks about "this
        lesson" where there is none."""
        current = [lesson for lesson in self.lessons if lesson.lesson_slug == lesson_slug]
        about_current = _THIS_LESSON.search(question) is not None
        if about_current and not current:
            return []
        question = _THIS_LESSON.sub(" ", question)
        scored = [(score, lesson) for lesson in self.lessons if (score := self.score(lesson, question)) > 0]
        best = max((score for score, _ in scored), default=0.0)
        ranked = sorted((item for item in scored if item[0] >= RELATIVE_CUT * best), key=lambda item: -item[0])
        position = next((place for place, item in enumerate(ranked) if item[1].lesson_slug == lesson_slug), None)
        if position is not None and (position < claude_tutor.MAX_PASSAGES or ranked[position][0] >= PROMOTE_SHARE * best):
            ranked.insert(0, ranked.pop(position))
        lessons = [lesson for _, lesson in ranked]
        if about_current:
            lessons = current + lessons
        return list(dict.fromkeys(lessons))[: claude_tutor.MAX_PASSAGES]

    def select(self, question: str, lesson_slug: str | None = None, limit: int = claude_tutor.MAX_PASSAGES) -> list[LessonPassage]:
        """The lessons to send for the orchestrator's resolved question, at most claude_tutor.MAX_PASSAGES."""
        own, previous = learner_questions(question)
        lessons = self._ranked(own, lesson_slug)
        if previous is not None and not _THIS_LESSON.search(own):
            if lessons:
                pairs = zip_longest(self._ranked(previous, lesson_slug), lessons)
                lessons = [lesson for pair in pairs for lesson in pair if lesson is not None]
            elif refers_back(own):
                lessons = self._ranked(previous, lesson_slug)
        return list(dict.fromkeys(lessons))[: max(min(limit, claude_tutor.MAX_PASSAGES), 0)]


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
