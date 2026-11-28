"""The API's log events and the fields each may carry (Phase 11 design E18; plan Phase 11 H and I).

Every application log line is one JSON object (core/structured_logging.py). Its values travel in
`extra={FIELDS: {...}}` and are told apart by one discriminator: `event` (application events), `event_type` (the
security events mirrored from the hash-chained security log, with their `details` object) or `job` (the jobs'
summary lines). This registry names, for each discriminator value, the fields a line may carry; alerts and log
metrics are built on these names (infra/monitoring, slice 11-A), and nothing outside the registry is logged.

The fields every line carries from the formatter itself (severity, message, logger, time and the versions object) are
not registered here. DENYLIST names fields that would carry a learner identifier, a digest of one, a network source
or learner text; no registered field and no field of any logging call may have such a name.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# Design E18: never logged as a field name, whatever the event.
DENYLIST = frozenset(
    {
        "user_id", "subject", "digest", "email", "thread_id", "response_id", "turn_id", "message_id", "query",
        "question", "text", "client_addr", "ip", "guest", "ref",
    }
)

# event -> the fields a line with that event may carry besides "event" itself.
EVENTS: dict[str, frozenset[str]] = {
    # One line per HTTP response: the route template, never the raw path, the query string or a request id.
    "http.request": frozenset({"method", "route", "status", "latency_ms"}),
    "http.unhandled_error": frozenset({"method", "route", "request_id"}),
    "db.value_refused": frozenset({"method", "route", "request_id", "sqlstate"}),
    # The database pool and connect events (core/db.py); DI-21: a dead connection's close is a WARNING, not an ERROR.
    "db.pool.dead_socket": frozenset({"error"}),
    "db.pool.dead_connection_closed": frozenset({"error", "cause"}),
    "db.connect.timeout": frozenset({"timeout_s", "slot_free"}),
    "db.connect.keepalive_unset": frozenset({"option", "error"}),
}

# Security events (services/security_log.py): event_type -> the keys its `details` object may carry.
SECURITY_EVENT_TYPES: dict[str, frozenset[str]] = {}
# The fields of every security event line besides event_type (security_log.record_security_event's mirror).
SECURITY_LINE_FIELDS = frozenset({"outcome", "actor_role", "seq", "hash", "details", "recorded"})
# details keys any security event may carry: the cap's count of dropped events of its type.
SECURITY_DETAIL_FIELDS = frozenset({"dropped_before"})

# Job summary lines (app/workers): job -> the fields a line of that job may carry besides "job" itself.
JOBS: dict[str, frozenset[str]] = {}


def unregistered_fields(fields: Mapping[str, Any]) -> list[str]:
    """The names in one line's fields that the registry does not allow (empty when every field is registered).

    A line names exactly one registered discriminator; for a security event the `details` keys are checked too."""
    if "event" in fields:
        allowed = EVENTS.get(str(fields["event"]))
        rest = [key for key in fields if key != "event"]
    elif "event_type" in fields:
        allowed = SECURITY_LINE_FIELDS if str(fields["event_type"]) in SECURITY_EVENT_TYPES else None
        rest = [key for key in fields if key != "event_type"]
    elif "job" in fields:
        allowed = JOBS.get(str(fields["job"]))
        rest = [key for key in fields if key != "job"]
    else:
        return sorted(str(key) for key in fields) or ["<no discriminator>"]
    if allowed is None:
        return ["<unregistered discriminator>"]
    problems = [str(key) for key in rest if key not in allowed or key in DENYLIST]
    details = fields.get("details") if "event_type" in fields else None
    if isinstance(details, Mapping):
        allowed_details = SECURITY_EVENT_TYPES[str(fields["event_type"])] | SECURITY_DETAIL_FIELDS
        problems += [f"details.{key}" for key in details if key not in allowed_details or key in DENYLIST]
    return sorted(problems)
