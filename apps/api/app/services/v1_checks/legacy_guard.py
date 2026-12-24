"""V1.1 and V1.2 on the legacy contained answer (plan Phase 4 L: "V1.1/V1.2 stay enforced with extractive mode or
abstention [Decision D-19], never the legacy overlap gate alone [Risk R-16]"), and V1.7 where no disclosure is shown or
the package's conflict policy is withhold (AC-4-6: "Given conflicting cited spans, then a disclosure block is shown or
the response withheld"; Phase 4 spec 4.15, conflicts 4, 22, 34).

Every delivery path that can deliver a claim (/assistant/chat, /tutor/turns, /qa/ask) passes the D-19 contained answer
through guard_contained before anything reads it. For each quotation (a GroundedClaim) and each span it cites:
  V1.1  the span id resolves in the current corpus (SpanResolver.resolve_current) with the citation's content hash;
  V1.2  the quotation cites at least one span and, without a trailing display "...", is a substring of the span's
        normalize_display_text (verbatim binding);
  V1.2  polarity, claim to span (E-27; only with a package v1 block): every quantity of the quotation is covered by the
        span (lexicon.quantities_covered, closed units) and every negation cue of the quotation is in the span at
        least as often.
Then, when the package has a v1 block, V1.7 over the answer's quotations (v1_7_conflicts.legacy_conflicts, the rule
the panel's conflicts use): any conflict withholds the answer (V1.7 / conflict_withheld) unless the conflict may be
disclosed, which needs both the package's policy v1.v1_7.on_conflict "disclose" (an owner value under Q-22; the shipped
value) and a caller that shows the disclosure (disclosure_shown True: the evidence panel, whose `conflicts` label the
conflicting passages, is on). Under "withhold" every conflict is withheld whatever the panel shows, as V1.7 withholds
on the two-pass track. An answer delivered with the panel's labels is stored, and each read that shows it again
labels its stored quotations by the V1.7 rule of the package in force at read time: GET /assistant/threads/{thread_id}
and GET /qa/history for the chat's stored bubbles and the Q&A history to render (evidence_panel.stored_conflicts), and
the owner's and reviewer's GET /ledger/responses/{response_id} for the legacy record's claims
(evidence_panel.record_conflicts). Nothing stores the labels a delivery showed, so a package with other V1.7 values
(an owner value under Q-22) relabels a stored answer on its next read and can drop a label shown at delivery (spec
4.15 item 3, DI-68).
Any failure withholds the whole answer: the contained answer becomes today's abstention (the same bytes), the guard
counts it (V1_METRICS.legacy_guard) and logs tutor.v1.legacy_guard_withheld with the check, the reason and the surface
(a V1.1 or V1.2 failure is an upstream defect; a V1.7 one is conflicting sources quoted with no disclosure allowed). The
guard has no flag and runs in every V1_PIPELINE mode. contain_answer quotes only verified spans, so every current
quotation passes, no current development answer quotes conflicting passages, and response bytes are unchanged; under
D-31 nothing is quoted outside development. Without a v1 block (a v1 or v2 package, only in development with
governance off: every other build refuses one at start-up) the polarity rule and V1.7 are skipped.

A grounded Claude answer (P2-12-D-18, on the tutor surface only) is a paraphrase, so no quotation rule fits it.
guard_claude checks the passages it cites instead: V1.1 for each (it is in the span registry with the citation's content
hash, public and no video chapter), and V1.2 that it says something and cites only passages the validated outcome cited.
A failure is an upstream defect as well: it is counted and logged on the same line, with a reason code of CLAUDE_CODES,
so the alert and the stop-the-line rule for that line cover the generated answers too (DI-427).
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Literal

from app.core.structured_logging import FIELDS
from app.services.contained_answers import ABSTENTION, ContainedAnswer
from app.services.span_resolver import SpanResolver
from app.services.text_utils import normalize_display_text
from app.services.v1_checks.lexicon import negation_cues, quantities_covered
from app.services.v1_checks.metrics import V1_METRICS
from app.services.v1_checks.rules import PAIR
from app.services.v1_checks.v1_7_conflicts import legacy_conflicts

if TYPE_CHECKING:  # pragma: no cover
    from app.core.config_package import ConfigPackage
    from app.services.content_assembler import CourseStore

LOGGER = logging.getLogger("qcai.tutor")
DISPLAY_ELLIPSIS = "..."
# guard_claude's reason codes, each under the check it belongs to.
CLAUDE_CODES = {
    "claude_empty_answer": "V1.2",
    "claude_unbound": "V1.2",
    "claude_not_cited": "V1.2",
    "claude_video_source": "V1.1",
    "claude_unresolvable": "V1.1",
    "claude_content_hash_mismatch": "V1.1",
    "claude_not_public": "V1.1",
}


@dataclass(frozen=True)
class GuardResult:
    contained: ContainedAnswer
    withheld: tuple[tuple[str, str], ...]   # (check_id, reason_code)


def _collapsed(text: str) -> str:
    return " ".join(text.split())


def quotation_problem(text: str, span_ids, hashes: dict[str, str], resolver: SpanResolver, package: "ConfigPackage") -> tuple[str, str] | None:
    """(check_id, reason_code) of the first failure of one quotation, or None."""
    if not span_ids:
        return "V1.2", "unbound"
    quotation = _collapsed(text.removesuffix(DISPLAY_ELLIPSIS))
    for span_id in span_ids:
        resolved = resolver.resolve_current(span_id)
        if resolved is None:
            return "V1.1", "unresolvable"
        if span_id in hashes and hashes[span_id] != resolved.content_hash:
            return "V1.1", "content_hash_mismatch"
        span_text = _collapsed(normalize_display_text(resolved.text or ""))
        if not quotation or quotation not in span_text:
            return "V1.2", "not_verbatim"
        if package.v1 is not None:
            lexicon = package.v1.lexicon
            if not quantities_covered(quotation, span_text, lexicon):
                return "V1.2", "quantity_mismatch"
            span_cues = negation_cues(span_text, lexicon)
            if any(span_cues[cue] < count for cue, count in negation_cues(quotation, lexicon).items()):
                return "V1.2", "negation_mismatch"
    return None


def may_disclose(package: "ConfigPackage", *, disclosure_shown: bool) -> bool:
    """Whether a V1.7 conflict on the learner path is disclosed instead of withheld: the package's policy is disclose
    (v1.v1_7.on_conflict) and the caller shows the disclosure (the evidence panel)."""
    return disclosure_shown and package.v1 is not None and package.v1.on_conflict == "disclose"


def undisclosed_conflict(contained: ContainedAnswer, package: "ConfigPackage") -> bool:
    """Whether V1.7 finds a conflict among an answer's quotations: evidence_panel.panel_conflicts' rule and inputs."""
    if package.v1 is None or contained.decision != "answer" or len(contained.citations) < PAIR:
        return False
    return bool(legacy_conflicts(contained.citations, v1=package.v1, stopwords=package.retrieval.stopwords))


def claude_problem(answer: str, citations, cited_span_ids, spans) -> str | None:
    """The CLAUDE_CODES reason of the first failure of a Claude answer over its citations, in their order, or None. spans
    is the current span registry; cited_span_ids are the spans the validated outcome cited."""
    if not answer.strip():
        return "claude_empty_answer"
    if not citations:
        return "claude_unbound"
    for citation in citations:
        if citation.source_kind == "video":
            return "claude_video_source"
        if citation.span_id not in cited_span_ids:
            return "claude_not_cited"
        record = spans.get(citation.span_id)
        if record is None:
            return "claude_unresolvable"
        if record.content_hash != citation.content_hash:
            return "claude_content_hash_mismatch"
        if record.plane != "public":
            return "claude_not_public"
    return None


def guard_claude(answer: str, citations, cited_span_ids, spans) -> str | None:
    """None when a Claude answer may be delivered, else the reason it is withheld, counted and logged here as
    guard_contained does. The caller then delivers today's abstention. Claude answers exist on the tutor surface only."""
    reason = claude_problem(answer, citations, cited_span_ids, spans)
    if reason is None:
        V1_METRICS.guard("tutor", withheld_by=None)
        return None
    V1_METRICS.guard("tutor", withheld_by=CLAUDE_CODES[reason])
    LOGGER.warning(
        "The legacy guard withheld a Claude answer",
        extra={FIELDS: {"event": "tutor.v1.legacy_guard_withheld", "check_id": CLAUDE_CODES[reason], "reason_code": reason,
                        "surface": "tutor"}},
    )
    return reason


def guard_contained(contained: ContainedAnswer, *, store: "CourseStore", package: "ConfigPackage",
                    surface: Literal["tutor", "qa"], disclosure_shown: bool = False) -> GuardResult:
    """The guarded answer. disclosure_shown: the caller shows V1.7's disclosure (the evidence panel's conflicts, which
    the reads of the stored answer return again), so under the package's policy disclose a conflict is labelled there
    instead of withheld; under withhold it is withheld anyway. Its default is the conservative False."""
    if contained.decision != "answer":
        V1_METRICS.guard(surface, withheld_by=None)
        return GuardResult(contained=contained, withheld=())
    resolver = SpanResolver(store)
    hashes = {citation.span_id or citation.chunk_id: citation.content_hash for citation in contained.citations}
    withheld = []
    for claim in contained.claims:
        problem = quotation_problem(claim.text, list(claim.cited_span_ids), hashes, resolver, package)
        if problem is not None:
            withheld.append(problem)
    if not contained.claims:
        withheld.append(("V1.2", "no_bound_claims"))
    if not withheld and not may_disclose(package, disclosure_shown=disclosure_shown) and undisclosed_conflict(contained, package):
        withheld.append(("V1.7", "conflict_withheld"))
    if not withheld:
        V1_METRICS.guard(surface, withheld_by=None)
        return GuardResult(contained=contained, withheld=())
    check_id, reason = withheld[0]
    V1_METRICS.guard(surface, withheld_by=check_id)
    LOGGER.warning(
        "The legacy guard withheld a contained answer",
        extra={FIELDS: {"event": "tutor.v1.legacy_guard_withheld", "check_id": check_id, "reason_code": reason, "surface": surface}},
    )
    # Exactly contain_answer's own abstention, so the body bytes equal today's abstention.
    abstention = ContainedAnswer(answer=ABSTENTION, decision="abstain", reason="no_approved_span", dropped_unresolved=contained.dropped_unresolved)
    return GuardResult(contained=abstention, withheld=tuple(withheld))
