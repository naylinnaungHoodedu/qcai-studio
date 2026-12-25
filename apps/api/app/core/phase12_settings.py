"""Phase 12 rollout admission and the inventory of learner-protection settings."""

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING

from app.core.exception_text import SettingRefused

if TYPE_CHECKING:
    from app.core.config import Settings


# Allowed values and the development default. Outside development every rollout flag defaults to off.
PHASE12_FLAGS = {
    "rollout_controller": (("off", "plan"), "plan"),
    "rollout_cohort": (("off", "on"), "off"),
    "rollout_smoke": (("off", "on"), "off"),
    "rollout_audit": (("off", "on"), "off"),
    "rollout_refresh": (("off", "on"), "off"),
}


@dataclass(frozen=True)
class ProtectiveSwitch:
    safe_values: tuple[str, ...]
    surfaces: tuple[str, ...]


# The two list settings are protective by membership: exclude an adapter or empty the egress allowlist.
KILL_SWITCHES: Mapping[str, ProtectiveSwitch] = {
    "MODEL_GATEWAY_KILL_SWITCH": ProtectiveSwitch(("abstain_only", "pre_verified_only"), ("shadow gateway", "grounded tutor")),
    "MODEL_GATEWAY_DISABLED_ADAPTERS": ProtectiveSwitch(("disabled adapter id",), ("shadow gateway", "grounded tutor")),
    "MODEL_EGRESS_PROVIDERS": ProtectiveSwitch(("empty allowlist",), ("gateway egress", "grounded tutor")),
    "TUTOR_CLAUDE_MODE": ProtectiveSwitch(("off",), ("grounded tutor",)),
    "RETRIEVAL_KILL_SWITCH": ProtectiveSwitch(("abstain_only",), ("contained search and answers", "grounded tutor")),
}


def _require_shipped_phase12_exit(settings: "Settings", active: Mapping[str, str]) -> None:
    from app.core.config_package import ConfigPackageError, get_config_package

    names = ", ".join(f"{name.upper()}={value}" for name, value in active.items())
    try:
        package = get_config_package(settings)
    except ConfigPackageError as exc:
        raise SettingRefused(f"{names} needs a valid Phase 12 configuration package. Use off.") from exc
    policy = package.raw.get("flag_policy")
    if not isinstance(policy, Mapping) or policy.get("phase12_exit_passed") is not True:
        raise SettingRefused(
            f"{names} is refused outside development before the Phase 12 exit "
            "(configuration package flag_policy.phase12_exit_passed is false; plan Phase 12 L, P). Use off."
        )
    if not (package.is_default_path and package.hash_verified):
        raise SettingRefused(f"{names} outside development needs the shipped, hash-verified configuration package. Use off.")


def resolve_phase12_settings(settings: "Settings") -> None:
    development = settings.environment.lower() == "development"
    active = {}
    for name, (_, development_default) in PHASE12_FLAGS.items():
        value = getattr(settings, name)
        if value is None:
            value = development_default if development else "off"
            setattr(settings, name, value)
        if value != "off":
            active[name] = value
    if active and not development:
        _require_shipped_phase12_exit(settings, active)
        if "rollout_cohort" in active:
            raise SettingRefused("ROLLOUT_COHORT=on is development-only under H10 and D-27. Use off.")


def rollout_policy(slo_entries: list[dict]) -> dict:
    """Describe the current API policy. Operators and gates continue to use the code."""
    from app.services.rollout import records, rollback_freeze

    groups = {"rollback": [], "rollback_unless_shared": [], "hold": [], "report_only": []}
    for entry in slo_entries:
        category = entry["class"]
        if entry["objective"]["comparator"] == "report_only":
            group = "report_only"
        elif category == "EG":
            group = "rollback"
        elif category == "OT":
            group = "rollback_unless_shared"
        elif category == "plan":
            group = "rollback" if entry["source"]["kind"] == "incident_record" else "hold"
        elif category == "report":
            group = "hold" if entry.get("reuses") == "v3.slo.escalation_share_max" else "report_only"
        else:
            return {}  # An unclassified SLO cannot describe a valid rollout policy.
        groups[group].append(entry["id"])

    return {
        "version": "rollout-v1", "provisional": True, "status": "provisional",
        "authority": (
            "PD-250, PD-252, PD-254, PD-255, PD-256, PD-257, PD-258, PD-259, PD-261, PD-263; "
            "ratification DI-402. canary.soak and triggers.slis describe the API; the website follows PD-268 in code."
        ),
        "stages": [{"name": name, "candidate_percent": share} for name, share in records.STAGE_PERCENT.items()],
        "canary": {
            "percent": records.STAGE_PERCENT["canary"],
            "soak": {
                "minimum_seconds": int(records.MINIMUM_SOAK.total_seconds()),
                "minimum_answer_requests": records.MINIMUM_ANSWER_REQUESTS,
                "sample_deadline_seconds": int(records.SAMPLE_DEADLINE.total_seconds()),
            },
        },
        "triggers": {
            "rollback_order": list(records.ROLLBACK_ORDER), "hold_order": list(records.HOLD_ORDER),
            "external_stops": list(records.EXTERNAL_STOPS),
            "stop_the_line": sorted({name for name, _ in records.STOP_SOURCES["stop_the_line"]}),
            "slis": groups,
        },
        "cusum": {"values": "/ranking/cusum"},
        "freeze_after_rollbacks": rollback_freeze.FREEZE_AFTER,
        "freeze_protected_stages": list(rollback_freeze.PROTECTED_STAGES),
        "kill_switches": {name: list(switch.safe_values) for name, switch in KILL_SWITCHES.items()},
        "refresh": {
            "approvals": 2, "distinct_people": True, "distinct_roles": True, "rights_reviewer": "Content Owner",
            "citation_export_max_age_seconds": 604800, "dual_id_until": "next_promotion",
        },
        "audit": {
            "period": "utc-calendar-quarter", "covers": "every-x6-drawn-learner-delivery",
            "draw": "/v3/draw", "maximum_review_rounds": 3,
        },
    }


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _authority(value) -> bool:
    return _text(value) and re.search(r"\bPD-250\b", value) is not None


def _texts(values) -> bool:
    return isinstance(values, list) and bool(values) and all(map(_text, values)) and len(set(values)) == len(values)


def _keys(obj, *names) -> bool:
    return isinstance(obj, dict) and obj.keys() == set(names)


def _positive(value) -> bool:
    return type(value) is int and value > 0


def _stages_valid(block: dict) -> bool:
    stages, canary = block["stages"], block["canary"]
    if not isinstance(stages, list) or not _keys(canary, "percent", "soak"):
        return False
    shares = {}
    last = 0
    for stage in stages:
        if not _keys(stage, "name", "candidate_percent"):
            return False
        name, share = stage["name"], stage["candidate_percent"]
        if not _text(name) or name in shares or type(share) is not int or not last <= share <= 100:
            return False
        shares[name] = last = share
    percent, soak = canary["percent"], canary["soak"]
    protected = block["freeze_protected_stages"]
    return (
        last == 100 and type(percent) is int and 1 <= percent <= 99 and shares.get("canary") == percent
        and _keys(soak, "minimum_seconds", "minimum_answer_requests", "sample_deadline_seconds")
        and all(map(_positive, soak.values())) and soak["minimum_seconds"] <= soak["sample_deadline_seconds"]
        and _positive(block["freeze_after_rollbacks"]) and _texts(protected) and set(protected) <= shares.keys()
    )


def _triggers_valid(triggers, entries) -> bool:
    lists = ("rollback_order", "hold_order", "external_stops", "stop_the_line")
    if not _keys(triggers, *lists, "slis") or not all(_texts(triggers[name]) for name in lists):
        return False
    groups = triggers["slis"]
    if not _keys(groups, "rollback", "rollback_unless_shared", "hold", "report_only"):
        return False
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        return False
    ids = [entry.get("id") for entry in entries]
    if not _texts(ids) or not all(isinstance(group, list) for group in groups.values()):
        return False
    seen = [name for group in groups.values() for name in group]
    return _texts(seen) and set(seen) == set(ids)


def _rollout_shape_problem(raw) -> str | None:
    """Frozen rollout-v1 grammar. Validate historical data without consulting today's settings."""
    block = raw.get("rollout") if isinstance(raw, dict) else None
    if not _keys(block, "version", "status", "provisional", "authority", "stages", "canary", "triggers",
                 "cusum", "freeze_after_rollbacks", "freeze_protected_stages", "kill_switches", "refresh", "audit"):
        return "Missing or invalid rollout block"
    if (block["version"] != "rollout-v1" or block["status"] != "provisional" or block["provisional"] is not True
            or not _authority(block["authority"]) or block["cusum"] != {"values": "/ranking/cusum"}):
        return "Invalid rollout version, status, authority or CUSUM reference"
    if not _stages_valid(block):
        return "Invalid rollout stages, canary or freeze"
    operations = raw.get("operations")
    slo = operations.get("slo") if isinstance(operations, dict) else None
    if not isinstance(slo, dict) or not _triggers_valid(block["triggers"], slo.get("entries")):
        return "Invalid rollout triggers or SLI coverage"
    switches = block["kill_switches"]
    if (not _keys(switches, "MODEL_GATEWAY_KILL_SWITCH", "MODEL_GATEWAY_DISABLED_ADAPTERS",
                  "MODEL_EGRESS_PROVIDERS", "TUTOR_CLAUDE_MODE", "RETRIEVAL_KILL_SWITCH")
            or not all(map(_texts, switches.values()))):
        return "Invalid rollout kill switches"
    refresh = block["refresh"]
    if (not _keys(refresh, "approvals", "distinct_people", "distinct_roles", "rights_reviewer",
                  "citation_export_max_age_seconds", "dual_id_until")
            or not _positive(refresh["approvals"]) or not _positive(refresh["citation_export_max_age_seconds"])
            or type(refresh["distinct_people"]) is not bool or type(refresh["distinct_roles"]) is not bool
            or not _text(refresh["rights_reviewer"]) or not _text(refresh["dual_id_until"])):
        return "Invalid rollout refresh policy"
    audit = block["audit"]
    if (not _keys(audit, "period", "covers", "draw", "maximum_review_rounds") or audit["draw"] != "/v3/draw"
            or not _text(audit["period"]) or not _text(audit["covers"]) or not _positive(audit["maximum_review_rounds"])):
        return "Invalid rollout audit policy"
    return None


def check_phase12_package(raw, *, newest: bool) -> str | None:
    """Return a fixed refusal reason, never a value from the supplied package."""
    from app.core.config_package import canonical_json

    flags = raw.get("flag_policy") if isinstance(raw, dict) else None
    if (not isinstance(flags, dict) or not _authority(flags.get("authority"))
            or type(flags.get("phase12_exit_passed")) is not bool or "phase12_exit_evidence" not in flags):
        return "Invalid Phase 12 exit policy"
    evidence = flags["phase12_exit_evidence"]
    if not (_text(evidence) if flags["phase12_exit_passed"] else evidence is None):
        return "Invalid Phase 12 exit evidence"
    problem = _rollout_shape_problem(raw)
    if problem or not newest:
        return problem
    try:
        current = rollout_policy(raw["operations"]["slo"]["entries"])
        if canonical_json(raw["rollout"]) != canonical_json(current):
            return "The latest rollout policy differs from the code"
    except (KeyError, TypeError, ValueError, OverflowError):
        return "Invalid rollout policy inputs"
    return None
