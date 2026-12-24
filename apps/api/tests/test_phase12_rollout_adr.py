"""Phase 12 slice 12-4, part D: ADR-014 agrees with the numbered rows of the specification and with the code's constants."""

from pathlib import Path
import re

from app.core.phase12_settings import KILL_SWITCHES
from app.services.rollout.rollback_freeze import FREEZE_AFTER
from app.services.rollout.stage_order import STAGE_PERCENT, STAGES
from app.services.rollout.triggers import MINIMUM_ANSWER_REQUESTS, MINIMUM_SOAK, SAMPLE_DEADLINE

ROOT = Path(__file__).resolve().parents[3]
ADR = ROOT / "docs" / "adr" / "ADR-014-progressive-rollout-and-kill-switches.md"
SPEC = ROOT / "docs" / "architecture" / "phase12-implementation-spec.md"
HEADINGS = ["Status", "Context", "Decision", "Consequences", "Alternatives considered", "Residuals"]


def _text(path):
    return path.read_text(encoding="utf-8")


def _section(name):
    return " ".join(_text(ADR).split(f"\n## {name}\n", 1)[1].split("\n## ", 1)[0].split())


def _decisions():
    return re.split(r" ?\b\d{1,2}\. (?=\*\*)", _section("Decision"))[1:]


def test_adr_014_has_the_six_house_sections_and_twelve_decisions():
    text = _text(ADR)
    assert text.startswith("# ADR-014: Progressive rollout and kill switches\n")
    assert re.findall(r"^#+ (.+)$", text, re.MULTILINE)[1:] == HEADINGS
    assert _section("Status").startswith("Accepted for engineering on ")
    assert re.findall(r"^(\d+)\. \*\*", text, re.MULTILINE) == [str(number) for number in range(1, 13)]
    assert len(_decisions()) == 12


def test_adr_014_names_only_rows_of_the_specification_and_no_range():
    named = re.findall(r"\b(?:PD|DI)-\d+", _text(ADR))
    rows = set(re.findall(r"^\| ((?:PD|DI)-\d+) \|", _text(SPEC), re.MULTILINE))
    assert len(set(named)) > 20 and set(named) <= rows
    assert not re.search(r"(?:PD|DI)-\d+ ?(?:\.\.|–|-|to) ?(?:PD|DI)?-?\d", _text(ADR))


def test_adr_014_numbers_are_the_constants_of_the_code():
    ladder, _, canary, *_ = _decisions()
    assert STAGES == ("shadow", "internal", "opt-in-cohort", "canary", "production")
    assert "shadow, internal, opt-in cohort, canary and production, in this order" in ladder
    assert {STAGE_PERCENT[name] for name in STAGES[:3]} == {0} and "Shadow, internal and cohort hold 0%" in ladder
    percent, hours = STAGE_PERCENT["canary"], MINIMUM_SOAK.total_seconds() / 3600
    assert f"The candidate gets {percent}% and the incumbent {100 - percent}%." in canary
    assert f"at least {hours:g} hours and at least {MINIMUM_ANSWER_REQUESTS} answer requests" in canary
    assert f"After {SAMPLE_DEADLINE.days} days without enough requests" in canary
    assert f"After {FREEZE_AFTER} consecutive canary rollbacks of one service" in _decisions()[6]


def test_adr_014_names_each_kind_of_kill_switch():
    switches = _decisions()[7]
    kinds = {"MODEL_GATEWAY_KILL_SWITCH": "V2 panel", "MODEL_GATEWAY_DISABLED_ADAPTERS": "providers",
             "MODEL_EGRESS_PROVIDERS": "providers", "RETRIEVAL_KILL_SWITCH": "retrieval", "TUTOR_CLAUDE_MODE": "Claude tutor"}
    assert set(kinds) == set(KILL_SWITCHES)
    assert all(kind in switches for kind in kinds.values())


def test_the_stricter_freeze_stands_as_an_alternative_in_the_adr_and_the_specification():
    alternatives = _section("Alternatives considered")
    assert "**A freeze of both services**" in alternatives and "ratification under DI-402" in alternatives
    entry = _text(SPEC).split("\n## 1. ", 1)[1].split("\n## 2. ", 1)[0]
    reading = entry.split("**Readings of the stop rules.**", 1)[1].split("\n", 1)[0]
    assert "refuses every promotion of both services once one of them has two consecutive canary rollbacks" in reading
    assert "ratification under DI-402" in reading


def test_adr_014_claims_no_criterion_and_no_exit():
    text = " ".join(_text(ADR).split())
    assert "it is no evidence for any acceptance criterion" in text and "The Phase 12 exit is open under DI-400." in text
    assert not re.search(r"(?:AC-12-[1-6]|exit)\s+(?:has\s+|is\s+)?(?:passed|met)\b", text, re.IGNORECASE)
