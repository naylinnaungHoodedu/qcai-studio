"""Rank independently authored, page-cited reading sections within the ordinary lesson index."""
import math
import re
from collections import Counter

from app.services.retrieval_p1 import QUERY_STOPWORDS

READING_PREFIX = "Course reading: "
_WORKSHOP = re.compile(r"\b(?:qc\s*\+\s*ai\s+20\d{2}|proceedings|workshops?)\b", re.I)
_PUBLICATION = re.compile(
    r"\b(?:papers?|stud(?:y|ies)|books?|volumes?|chapters?|keynotes?|preface|contents|isbn|doi|ccis|authors?|"
    r"editors?|authored|edition|corpus|submissions?|committee)\b", re.I)
_TOPIC = re.compile(
    r"\b(?:QUBISS|COINCIDE|MME[- ]?[CP]|QGShap|QuCoWE|QDM(?:-\w+)?|Q-ALM|"
    r"IBM\s+Condor|Quantinuum\s+Helios|D-Wave|Majorana|Grover|Shor|MIMIC-III|hypotension|few[- ]shot|drug discovery|"
    r"industrial revolution|Industry [45]\.0|blockchain)\b", re.I)
_REFERENCE = re.compile(r"\b(?:it|its|they|their|them|that (?:chapter|paper|passage|volume|study)|"
                        r"the (?:volume|paper)|follow[- ]on)\b", re.I)
_VOLUMES = {"2025": re.compile(r"\b2025\b"), "2026": re.compile(r"\b2026\b"),
            "industry": re.compile(r"\bindustry\b", re.I)}
_GENERIC = ("2025 2026 course reading paper study book volume chapter proceedings workshop question pdf page qc ai quantum "
            "computing artificial intelligence industry answer explain beginner intermediate advanced reader")

# Only explicit register requests are presentation metadata. Titles, subjects and quoted material stay intact.
_REGISTER_SUFFIX = re.compile(
    r"(?:(?:[.!?]\s+|\s*[,;]\s*)(?:please\s+)?(?:explain(?:\s+(?:it|this))?\s+)?|\s+(?:please\s+)?explain(?:\s+(?:it|this))?\s+)"
    r"for\s+(?:an?\s+)?(beginner|intermediate|advanced)(?:\s+(?:reader|audience|student))?[.!?]?\s*$", re.I)


def reading_register(question):
    match = _REGISTER_SUFFIX.search(question)
    if not match:
        return question, None
    # Keep the punctuation that ended the question before the separate register instruction.
    end = match.start() + (1 if question[match.start()] in ".!?" else 0)
    subject = question[:end].strip()
    return (subject, match.group(1).casefold()) if subject else (question, None)


# Each substitution changes the register of a phrase, never a source, quantity, comparison or qualifier.
# Published titles and names are left in the author's spelling.
_REGISTER_TERMS = (
    ("an informative subset of image–text examples", "a useful portion of the paired images and text", "an informative subset of paired images and text"),
    ("fine-tuning a vision–language model", "adapting a model that works with images and text", "fine-tuning a model that uses images and text"),
    ("formulates this selection as", "expresses this choice as", "models this selection as"),
    ("a quantum annealer", "a quantum annealing machine", "a quantum annealing device"),
    ("an unstructured search", "a search through unsorted data", "an unstructured search"),
    ("quasiparticle excitations", "excitations called quasiparticles", "quasiparticle excitations"),
    ("encode robust qubits", "encode qubits that are resistant to disturbances", "encode robust qubits"),
    ("autonomous vehicles and algorithmic traders seeking returns", "self-driving vehicles and software that trades to earn returns", "self-driving vehicles and algorithmic traders seeking returns"),
    ("a MIMIC-III intensive-care cohort", "a group of intensive-care patients in MIMIC-III", "an intensive-care cohort in MIMIC-III"),
    ("the synthetic acute-hypotension data", "the artificial data on acute hypotension", "the synthetic acute-hypotension data"),
    ("majority (51%) attacks", "majority attacks, also called 51% attacks", "majority (51%) attacks"),
)
_DETAIL_STOP = QUERY_STOPWORDS | frozenset("task tasks method methods approach approaches example examples framework frameworks what which who why how their them using says about does according volume course paper book study chapter workshop only have does been there from that this with were were gave gives quantum computing artificial intelligence report reports".split())


def present_reading(text, register, subject):
    if register is None:
        return text
    lead, *details = re.split(r"\n\s*Further context\s*\n", text, maxsplit=1)
    # An explicitly requested technical detail stays in every register. Otherwise use the same core propositions.
    def terms(value):
        return {w.casefold().rstrip("s") for w in re.findall(r"[^\W_]+", value) if len(w) > 2 and w.casefold() not in _DETAIL_STOP}

    if details and not ((terms(subject) - terms(lead)) & terms(details[0])):
        text = lead
    if register == "advanced":
        return text
    for technical, plain, intermediate in _REGISTER_TERMS:
        text = text.replace(technical, plain if register == "beginner" else intermediate)
    return text


class ReadingIndex:
    def __init__(self, passages, tokenize):
        self.passages = tuple(passages)
        self.tokenize = tokenize
        self.generic = set(tokenize(_GENERIC))
        counts = Counter(word for p in self.passages for word in set(p.body_terms) | set(p.title_terms))
        self.weights = {word: math.log1p((len(self.passages) - count + 0.5) / (count + 0.5))
                        for word, count in counts.items()}
        self.volume = {p.records[0].span_id: next((name for name, pattern in _VOLUMES.items()
                       if pattern.search(p.title.rpartition("(")[-1].split(";", 1)[0])), None) for p in self.passages}

    def _rank(self, question, sources, *, within=None):
        words = set(self.tokenize(question)) - self.generic
        # The curriculum stemmer knows plurals but does not equate verbs with published roles.
        for pattern, role in ((r"\b(?:edited|editing|editors?)\b", "editors"),
                              (r"\b(?:wrote|written|authored|authors?)\b", "authors")):
            if re.search(pattern, question, re.I):
                words.update(self.tokenize(role))
        # The normal lesson tokenizer drops single digits. Keep the identifiers in such titles distinct.
        named_editions = set(re.findall(r"\bindustry\s+\d+\.\d+\b", question.casefold()))
        ranked = []
        candidates = self.passages if within is None else within
        for passage in candidates:
            volume = self.volume[passage.records[0].span_id]
            if sources and volume not in sources:
                continue
            score = math.fsum(self.weights[word] * (int(word in passage.body_terms) + 2 * int(word in passage.title_terms))
                              for word in sorted(words & self.weights.keys()))
            if re.search(r"\b(?:editors?|edited)\b", question, re.I) and "series" not in question.casefold():
                if "series editors" in passage.title.casefold():
                    continue
                if "volume editors" in passage.title.casefold():
                    score += self.weights.get("editor", 1)
            if named_editions:
                text = (passage.title + " " + passage.text).casefold()
                score += 12 * sum(name in text for name in named_editions)
            if score:
                ranked.append((score, volume, passage))
        ranked.sort(key=lambda row: -row[0])
        if not ranked:
            return []
        return [p for score, _, p in ranked if score >= ranked[0][0] / 4]

    @staticmethod
    def names_subject(question):
        return bool(_TOPIC.search(question) or _WORKSHOP.search(question) or any(p.search(question) for p in _VOLUMES.values()))

    def select(self, question):
        question, _ = reading_register(question)
        if not (_PUBLICATION.search(question) or _TOPIC.search(question) or _WORKSHOP.search(question)):
            return []
        sources = {name for name, cue in _VOLUMES.items() if cue.search(question)}
        if _WORKSHOP.search(question) and not sources:
            sources = {"2025", "2026"}
        if len(sources) <= 1:
            return self._rank(question, sources)

        # Give each requested edition room even when a technical term is much rarer in one book.
        # Split only comparisons with a named source and meaningful terms on both sides.
        scoped = {}
        comparison_fillers = set(self.tokenize("defined described definition invokes give mention answer source title page first two cited reported contrast compare role same another between"))
        for join in re.finditer(r"\b(?:and|whereas|while|versus|but)\b", question, re.I):
            left, right = question[:join.start()], question[join.end():]
            # Edition ranges and generic trailing clauses share the subject of the first half.
            if re.search(r"\b(?:19|20)\d{2}\s*$", left) and re.match(r"\s*(?:19|20)\d{2}\b", right):
                continue

            halves = [({key for key in sources if _VOLUMES[key].search(part)}, part)
                      for part in (left, right)]
            if (all(len(keys) == 1 and set(self.tokenize(part)) - self.generic - comparison_fillers for keys, part in halves)
                    and halves[0][0].isdisjoint(halves[1][0])):
                scoped = {next(iter(keys)): part for keys, part in halves}
                break
        ranked = []
        for name in _VOLUMES:
            if name not in sources:
                continue
            whole = self._rank(question, {name})
            part = self._rank(scoped[name], {name}) if name in scoped else []
            # A shared subject (e.g. NISQ across two editions) may be named only in the first clause.
            # Keep both the local focus and the strongest whole-question match for each source.
            candidates = part[:1] + whole[:1] + part[1:] + whole[1:]
            ranked.append(list({p.records[0].span_id: p for p in candidates}.values()))
        # In a cross-edition question the same named technical concept can govern both clauses.
        # A source-local word such as "preface" cannot, by itself, answer the other edition's part.
        acronyms = set(re.findall(r"\b[A-Z]{2,}(?:[-–][A-Z0-9]+)*\b", question)) - {"QC", "AI", "PDF", "CCIS", "ISBN", "DOI"}
        shared = [term for term in sorted(acronyms) if all(any(
            re.search(rf"\b{re.escape(term)}\b", p.title + " " + p.text, re.I) for p in group) for group in ranked)]
        if shared:
            subject = re.compile(r"\b(?:" + "|".join(map(re.escape, shared)) + r")\b", re.I)
            ranked = [[p for p in group if subject.search(p.title + " " + p.text)] for group in ranked]
        return [items[i] for i in range(max(map(len, ranked))) for items in ranked if i < len(items)]

    def follow_up(self, question, previous):
        """Use an earlier named reading to locate evidence. Only its approved spans are returned."""
        if not _REFERENCE.search(question) or _TOPIC.search(question) or any(p.search(question) for p in _VOLUMES.values()):
            return []
        # A self-contained question may refer to the subject it just named ("what is X and why is it useful?").
        # That pronoun cannot identify a previous paper.
        if re.search(r"\b(?:what|who) (?:is|are)\s+\S.+?\b(?:and|but)\b", question, re.I):
            return []
        for prior in previous:
            if _REFERENCE.search(prior) and not (_TOPIC.search(prior) or _WORKSHOP.search(prior)
                                                 or any(p.search(prior) for p in _VOLUMES.values())):
                continue
            prior_matches = self.select(prior)
            if not prior_matches:
                return []
            anchor = prior_matches[0]
            volume = self.volume[anchor.records[0].span_id]
            family = anchor.title.partition(" · ")[0]
            related = [p for p in self.passages if p.title.partition(" · ")[0] == family
                       and self.volume[p.records[0].span_id] == volume]
            if re.search(r"\b(?:where|when)\b", question, re.I):
                question += " venue date"
            if not re.search(r"\b(?:volume|book|proceedings)\b", question, re.I):
                matches = self._rank(question, {volume}, within=related)
                return matches or [anchor]
            same_book = self._rank(question, {self.volume[anchor.records[0].span_id]})
            return [anchor, *(p for p in same_book if p.records[0].span_id != anchor.records[0].span_id)]
        return []
