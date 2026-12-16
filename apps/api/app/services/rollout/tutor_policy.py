"""D-29 admission for a supplied API observation and daily tutor accounting snapshot."""

from datetime import date


EXCLUDED_FROM = ("recommissioning", "CUSUM", "X6")
NO_CLAUDE_EVIDENCE_FOR = ("AC-12-4", "AC-12-5")


def _within_limit(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def _states_all(values, expected):
    return isinstance(values, list) and len(values) == len(expected) and all(item in values for item in expected)


def assess_tutor_policy(packet: object, *, revision: str, utc_day: date) -> dict:
    """Assess the tutor condition after the caller has bound the API observation to its candidate."""
    health = packet.get("health") if isinstance(packet, dict) else None
    body = health.get("body") if isinstance(health, dict) else None
    modes = packet.get("recorded_tutor_modes") if isinstance(packet, dict) else None
    if (not isinstance(body, dict) or body.get("status") != "ok" or not isinstance(modes, list)
            or any(mode not in ("off", "grounded") for mode in modes)):
        return {"mode": "unknown", "problems": ["refused: API health or recorded tutor modes not established"]}
    # The API omits this field in off mode. A historical grounded observation still requires D-29.
    current = body.get("claude_tutor", "off")
    if current not in ("off", "grounded"):
        return {"mode": "unknown", "problems": ["refused: unknown API tutor mode"]}
    if current == "off" and "grounded" not in modes:
        return {"mode": "off", "problems": []}

    problems = []
    policy = packet.get("tutor_policy")
    if not isinstance(policy, dict):
        policy = {}
    if policy.get("owner_decision") != "P2-12-D-29":
        problems.append("refused: grounded tutor owner decision P2-12-D-29 missing")

    limits = policy.get("limits")
    budget = policy.get("budget_day")
    if (not isinstance(limits, dict) or limits.get("revision") != revision
            or not _within_limit(limits.get("daily_micro_usd"), 7_000_000)
            or not _within_limit(limits.get("principal_daily_turns"), 30)):
        problems.append("refused: grounded tutor daily spend or learner turn limit not established")
    elif (not isinstance(budget, dict) or budget.get("registry") != "claude-tutor" or type(utc_day) is not date
          or budget.get("day") != utc_day.isoformat() or not _within_limit(budget.get("spent"), limits["daily_micro_usd"])):
        # The registry's spent column already includes outstanding reservations on their original day.
        problems.append("refused: grounded tutor UTC-day spend missing or outside the configured cap")

    scope = policy.get("scope")
    result = {"mode": "grounded", "problems": problems}
    if (not isinstance(scope, dict) or scope.get("models") != "claude_tutor_and_fallbacks"
            or not _states_all(scope.get("excluded_from"), EXCLUDED_FROM)
            or not _states_all(scope.get("no_claude_evidence_for"), NO_CLAUDE_EVIDENCE_FOR)):
        problems.append("refused: grounded tutor model and fallback coverage limits not recorded")
    else:
        result.update(excluded_from=list(EXCLUDED_FROM), no_claude_evidence_for=list(NO_CLAUDE_EVIDENCE_FOR),
                      claude_answer_verification="unverified")
    return result
