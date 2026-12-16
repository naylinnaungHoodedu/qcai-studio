"""Attribute registered stop events to one canary using an offline log export."""

from app.services.rollout.stages import valid_release_identity
from app.services.rollout.triggers import instant


CITATION = "unresolvable_citation"
GOVERNANCE = "corpus_governance_override"


def _event_kind(payload):
    if payload.get("event") == "citations.unresolved_on_read":
        return CITATION, True
    if payload.get("event_type") == "config.override":
        details = payload.get("details")
        if not isinstance(details, dict):
            return GOVERNANCE, None
        value = details.get("corpus_governance_disabled", False)
        if value is not False:
            return GOVERNANCE, True if value is True else None
    return None, False


def assess_stop_events(lines, package, *, service, candidate, since, until):
    """Evaluate the two registered stop signals. Other stop conditions have separate evidence."""
    counts = dict.fromkeys((CITATION, GOVERNANCE), 0)
    problems = set()
    since, until = instant(since), instant(until)
    if since is None or until is None or since >= until or not valid_release_identity(service, *candidate):
        problems.add("invalid stop-event window or candidate")
    else:
        revision, commit, _ = candidate
        for line in lines:
            kind, confirmed = _event_kind(line["payload"])
            if kind is None or line["revision"] not in (revision, "unknown"):
                continue
            stamp = instant(line["time"])
            if stamp is not None and not since <= stamp < until:
                continue
            versions = line["payload"].get("versions")
            if (not confirmed or stamp is None or line["revision"] != revision or line["commit"] != commit
                    or not isinstance(versions, dict) or versions.get("config_package_sha256") != package.sha256):
                problems.add(f"{kind} lacks confirmed candidate evidence")
                continue
            counts[kind] += 1
    stop = any(counts.values())
    return {"decision": "rollback" if stop else "hold" if problems else "pass",
            "stop_the_line": stop, "counts": counts, "problems": sorted(problems)}
