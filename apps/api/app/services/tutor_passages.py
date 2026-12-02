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
    characters, that is no function word (FUNCTION_WORDS);
  * rank: each course word of the question a lesson holds counts its inverse document frequency over the lessons (a word
    every lesson uses counts almost nothing), a little more when the lesson repeats it, again in the lesson's title, and
    again for each pair of consecutive question words it holds in that order; no module boost;
  * cut: at most claude_tutor.MAX_PASSAGES lessons, and only those scoring at least RELATIVE_CUT of the best one; the
    lesson the learner is on comes first when it scores at least PROMOTE_SHARE of the best one;
  * "this lesson", "this module", "this page" (or "the current ..."): the lesson the learner is on, sent first; the
    question's other words are judged as above. Without a current lesson such a question selects nothing;
  * follow-up (any message after another in the thread, whatever its length): decided on its own words, the previous
    question being the thread's last one that does not itself only refer back. One that only refers back (refers_back:
    pronouns, function words and generic words, none of them a word of a lesson title: "why?", "what are the benefits?",
    "is it safe?") selects what the previous question selects, or, when that selects nothing, what its own words select.
    One that shares a course word ("does noise make it worse?") keeps the previous topic and adds its own: the lessons
    of both in turn, the previous question's best first.
    Any other ("and Germany?", "is it raining?"), and one about this lesson, is a new question. The previous questions
    only decide the selection: the question sent is the orchestrator's resolved one. No lesson is stored with a message,
    so "this lesson" in a previous question is the lesson the learner is on now.

Each selected lesson is sent as one passage: its authored text, rebuilt from its span registry records in order
(overlaps merged, never a character that is not in a verified span), each record checked first (public plane, authored
item, an index entry of kind lesson, its content hash recomputed). A lesson longer than claude_tutor.MAX_PASSAGE_CHARS
keeps the whole spans that fit. The passage names every span it holds (EvidencePassage.span_ids), so an answer citing
it cites exactly the text it was given.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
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
# The current lesson comes first when it scores at least this share of the best.
PROMOTE_SHARE = 2 / 3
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
        if suffix.startswith("ation") and word.endswith(suffix) and len(word) - len(suffix) < 3:
            continue  # station, nation and ration are no forms of state or rate
        if len(word) >= 5 and word.endswith(suffix) and not word.endswith("ss"):
            if suffix == "es" and not word.endswith(_ES_PLURAL):
                suffix, replacement = "s", ""
            word = word[: -len(suffix)] + replacement
            break
    return word[:-1] if len(word) >= 5 and word.endswith("e") else word


# "won't": its part "won" alone is the verb, a word like any other.
_WONT = re.compile(r"\bwon(?=[^\w\s]t\b)", flags=re.I)
# Function words: the query stopwords (nothing under three letters; "won" is there as a part of "won't") and the short
# ones, with the parts of a contraction and the forms typed without its apostrophe.
FUNCTION_WORDS = QUERY_STOPWORDS - {"won"} | frozenset("""
    a am an as at be by d do go he i if in is it ll m me my no of oh ok on or re s so t to up us ve we
    across against along although among another either else every however instead maybe neither perhaps quite rather
    several since though unless whether within
    cant couldn didnt doesnt dont hadn hasn haven im isnt ive shouldn thats wasn weren whats wouldn
    """.split())
# Generic words, read only by refers_back: they name no subject, so a follow-up made of them and function words speaks of
# what was just said. They are never taken out of a lesson's words or of a question's: a question on its own that uses one
# a lesson uses ("How does explanation work?") shares a course word. Classes of general English, in order: what one asks
# of a subject, how one judges it, what is done with it, the most common verbs, interjections and chat shorthand, and how the answer should be
# said or was taken. No word for a person, place, thing, date or activity belongs here, so "is it raining?" and "who is
# their king?" are new questions.
GENERIC_WORDS = frozenset("""
    advantage alternative analogy answer aspect basics benefit catch cause comparison conclusion consequence con cons
    definition detail difference difficulty disadvantage downside drawback effect evidence example exception explanation
    fact feature formula gist goal idea illustration impact implication importance insight interpretation intuition issue
    key kind limitation limit meaning mistake notion objection origin outcome overview part picture point problem
    pro pros proof purpose question reason relevance remedy result second sense significance solution
    sort statement step strength summary takeaway term topic trick type upside variant version weakness word workaround

    accurate actual actually bad beneficial best better big certain clear common complete complicated confusing correct
    critical current dangerous different difficult easy effective essential exact exactly expensive false general
    generally good great harmful hard harder helpful important impossible inevitable interesting large main major minor
    necessary new normal obvious obviously particular permanent possible practical precise rare real relevant right risky
    safe serious severe significant similar simple small special specific strange technical temporary true typical
    unavoidable unusual useful useless usual usually valid worse worst worth wrong
    already anymore currently forever recently today

    affect apply arise avoid become begin change check come compare depend detect determine differ end exist fail find fix
    follow go handle happen help improve increase involve look lower matter measure notice occur overcome
    seem ask
    prevent recognise reduce relate remove replace resolve solve start stop think try verify

    ah aha alright awesome cool damn eh excellent exciting fascinating fine haha hm hmm huh lol neat nice nope
    oops ooh omg perfect sorry sure uh um umm whoa wow yeah yep
    btw eg etc idk ie imo tbh tldr wdym wtf pls plz thx

    clarify continue define elaborate expand list outline repeat rephrase restate show simplify specify summarise translate
    again bit brief briefly concise deeper easier elementary formal formally informal intuitive intuitively layman line
    little longer lot paragraph plain previous sentence short shorter simpler simply slow slower slowly
    beginner confused lost puzzled stuck unclear understand understood unsure
    """.split())
# "in English", "in plain French": the language of the answer.
_ANSWER_LANGUAGE = re.compile(
    r"\bin\s+(?:(?:plain|simple)\s+)?(?:arabic|bengali|burmese|cantonese|chinese|dutch|english|french|german|greek|hebrew"
    r"|hindi|indonesian|italian|japanese|korean|malay|mandarin|persian|polish|portuguese|russian|spanish|swahili|swedish"
    r"|tamil|thai|turkish|ukrainian|urdu|vietnamese)\b", flags=re.I)
# With the forms of the function words themselves ("is it needed?").
_GENERIC_STEMS = frozenset(stem(word) for word in GENERIC_WORDS | {word for word in FUNCTION_WORDS if len(word) >= 3})


def _tokens(text: str) -> list[str]:
    """Every word of a text, in any script, case and accents folded."""
    text = "".join(char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char))
    return _WORD.findall(_ACRONYM_PLURAL.sub(r"\1", _WONT.sub("will", text)).casefold())


def words(text: str) -> list[str]:
    """The words of a text that are no function words."""
    return [word for word in _tokens(text) if word not in FUNCTION_WORDS]


def refers_back(text: str) -> bool:
    """Whether a follow-up is only about what was just said: every word of it is a pronoun or another function word, a
    generic word or the language to answer in ("why?", "give me an example", "is it safe?", "in plain English?")."""
    return all(stem(word) in _GENERIC_STEMS for word in words(_ANSWER_LANGUAGE.sub(" ", text)))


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
        self.title_terms = frozenset(term for lesson in lessons for term in lesson.title_terms)
        count = len(self.lessons)
        frequency = Counter(term for lesson in self.lessons for term in set(lesson.title_terms) | set(lesson.body_terms))
        # BM25's smoothed inverse document frequency: positive, and near zero for a word every lesson uses.
        self.idf = {term: math.log(1 + (count - seen + 0.5) / (seen + 0.5)) for term, seen in frequency.items()}

    def score(self, lesson: LessonPassage, question: str) -> float:
        """The lesson's weight for a question: each course word it holds (more if repeated, again in its title), plus
        each pair of consecutive question words it holds in the same order ("parameter shift", "barren plateau"). Zero
        exactly when the lesson holds no course word of the question. The sum is exact and rounded, so it never depends on
        the order of a set (the process hash seed) and equal scores stay equal."""
        sequence = terms(question)
        parts = []
        for pair in set(zip(sequence, sequence[1:])):
            if pair in lesson.body_pairs:
                parts.append(min(self.idf[pair[0]], self.idf[pair[1]]))
        for term in set(sequence):
            weight = self.idf.get(term, 0.0)
            in_body = lesson.body_terms.get(term, 0)
            if in_body:
                parts.append(weight * (1 + math.log(in_body)))
            if lesson.title_terms.get(term):
                parts.append(weight)
        return round(math.fsum(parts), 9)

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
        if position is not None and ranked[position][0] >= PROMOTE_SHARE * best:
            ranked.insert(0, ranked.pop(position))
        lessons = [lesson for _, lesson in ranked]
        if about_current:
            lessons = current + lessons
        return list(dict.fromkeys(lessons))[: claude_tutor.MAX_PASSAGES]

    def _only_refers_back(self, message: str) -> bool:
        """Whether a message only refers back; never one about this lesson or with a word of a lesson title."""
        return (refers_back(message) and _THIS_LESSON.search(message) is None
                and self.title_terms.isdisjoint(terms(message)))

    def select(self, question: str, lesson_slug: str | None = None, previous: Sequence[str] = (),
               limit: int = claude_tutor.MAX_PASSAGES) -> list[LessonPassage]:
        """The lessons to send for the learner's message, at most claude_tutor.MAX_PASSAGES. previous is the learner's
        earlier messages of the thread, latest first."""
        lessons = self._ranked(question, lesson_slug)
        topic = next((message for message in previous if not self._only_refers_back(message)), None)
        if topic is not None and _THIS_LESSON.search(question) is None:
            if self._only_refers_back(question):
                lessons = self._ranked(topic, lesson_slug) or lessons
            elif lessons:
                pairs = zip_longest(self._ranked(topic, lesson_slug), lessons)
                lessons = [lesson for pair in pairs for lesson in pair if lesson is not None]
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
