"""Attribute registered stop events to one rollout using a bounded offline export."""

import re

from app.services.rollout.records import LOG_STOP_TRIGGERS
from app.services.rollout.stages import valid_release_identity
from app.services.rollout.triggers import instant


STOP_EVENTS = ("citations.unresolved_on_read", "startup", "tutor.v1.run", "tutor.v1.legacy_guard_withheld",
               "gateway.stopped", "ranking.sustained_alarm")
STOP_EVENT_TYPE = "config.override"
CITATION = "unresolvable_citation"
GOVERNANCE = "corpus_governance_override"
HARD_FAILURE = "delivered_v1_hard_failure"


def is_stop_event(payload):
    """Select the same runtime and security events in normal and fallback processing."""
    return isinstance(payload, dict) and (payload.get("event") in STOP_EVENTS
                                          or payload.get("event_type") == STOP_EVENT_TYPE)


def _event_kind(payload, stream):
    """A named signal with false confirmation is ambiguous. Unrelated events have no kind."""
    event = payload.get("event")
    if event == "citations.unresolved_on_read":
        return CITATION, True
    if event == "startup":
        enabled = payload.get("governance_enforced")
        if enabled is not True:
            return GOVERNANCE, enabled is False
    if event == "tutor.v1.run" and payload.get("final") == "deliver":
        hard = payload.get("hard_fail")
        if hard is not False:
            return HARD_FAILURE, hard is True
    if event == "tutor.v1.legacy_guard_withheld":
        check = payload.get("check_id")
        if check != "V1.7":
            return HARD_FAILURE, check in ("V1.1", "V1.2")
    if event == "gateway.stopped":
        reason = payload.get("reason")
        if reason == "payload_violation":
            return "learner_state_in_prompt", payload.get("origin") == "instance"
        if reason == "secret_in_logs":
            return "secret_in_logs", payload.get("origin") == "instance"
        if reason != "budget_breach":
            return "gateway stop", False
    if event == "ranking.sustained_alarm" and payload.get("stream") != stream:
        # Only the chart can confirm an alarm. It checks the statistic and the count too.
        return "sustained canary alarm", False
    if payload.get("event_type") == STOP_EVENT_TYPE:
        details = payload.get("details")
        if not isinstance(details, dict):
            return GOVERNANCE, False
        value = details.get("corpus_governance_disabled", False)
        if value is not False:
            return GOVERNANCE, value is True
    return None, False


def assess_stop_events(lines, package, *, service, candidate, since, until, hold_since=None, require_startup=False):
    """Confirmed stops cover the whole export. Only uncertainty ages out at the hold boundary."""
    counts = dict.fromkeys(LOG_STOP_TRIGGERS, 0)
    problems = set()
    since, until = instant(since), instant(until)
    boundary = since if hold_since is None else instant(hold_since)
    package_hash = getattr(package, "sha256", None)
    if (since is None or until is None or since >= until or boundary is None or boundary > until
            or not isinstance(candidate, (tuple, list)) or len(candidate) != 3
            or not valid_release_identity(service, *candidate)):
        problems.add("invalid stop-event window or candidate")
    else:
        revision, commit, _ = candidate
        stream = f"canary:{service}:{revision}"
        startup = False
        for line in lines:
            payload = line.get("payload") if isinstance(line, dict) else None
            if not is_stop_event(payload):
                continue
            source = line.get("revision")
            if isinstance(source, str) and source not in ("", "unknown", revision):
                continue
            stamp = instant(line.get("time"))
            if stamp is not None and not since <= stamp < until:
                continue
            versions = payload.get("versions")
            attributed = (stamp is not None and source == revision and line.get("commit") == commit
                          and isinstance(versions, dict) and isinstance(package_hash, str)
                          and re.fullmatch("[0-9a-f]{64}", package_hash)
                          and versions.get("config_package_sha256") == package_hash)
            if payload.get("event") == "startup":
                # Startup reports build identity twice. Neither copy can contradict the selected release.
                attributed = (attributed and payload.get("revision", revision) == revision
                              and payload.get("commit", commit) == commit
                              and payload.get("config_package_sha256", package_hash) == package_hash)
                if attributed and type(payload.get("governance_enforced")) is bool:
                    startup = True
            kind, confirmed = _event_kind(payload, stream)
            if kind is None:
                continue
            if confirmed and attributed:
                counts[kind] += 1
            elif stamp is None or stamp >= boundary:
                problems.add(f"{kind} lacks confirmed candidate evidence")
        if require_startup and service == "qcai-api" and not startup:
            problems.add("candidate startup not established")
    stop = any(counts.values())
    return {"decision": "rollback" if stop else "hold" if problems else "pass",
            "stop_the_line": stop, "counts": counts, "problems": sorted(problems)}
