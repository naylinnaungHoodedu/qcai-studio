"""Evaluate the canary's observed service levels. No operations or database access."""

from datetime import UTC, datetime, timedelta
from fractions import Fraction
import json
import re

from app.services.rollout.stages import valid_release_identity
from app.services.rollout.stage_order import observed_canary_split


MINIMUM_SOAK = timedelta(hours=24)
SAMPLE_DEADLINE = timedelta(days=7)
MINIMUM_ANSWER_REQUESTS = 200
ENVIRONMENT_SLIS = frozenset({"v3-queue-age", "audit-coverage"})


def instant(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    try:
        return parsed.astimezone(UTC) if parsed.utcoffset() is not None else None
    except (OverflowError, ValueError):
        return None


def _count(number):
    return type(number) is int and number >= 0


def _same_json(left, right):
    # In particular, a JSON boolean cannot substitute for a numeric objective or window.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _window_matches(window, since, until):
    if not isinstance(window, dict) or not _count(window.get("lines")) or window["lines"] == 0:
        return False
    first, last = instant(window.get("first_line")), instant(window.get("last_line"))
    return (instant(window.get("since")) == since and instant(window.get("until")) == until
            and first is not None and last is not None and since <= first <= last < until)


def _revision_slis(report, label, identity):
    side = report["comparison"].get(label)
    revision, commit, _ = identity
    if (not isinstance(side, dict) or side.get("present") is not True or side.get("revision") != revision
            or side.get("commits") != [commit] or not _count(side.get("lines")) or side["lines"] == 0):
        return None
    rows = [row for row in report["revisions"] if isinstance(row, dict) and row.get("revision") == revision]
    if len(rows) != 1:
        return None
    row = rows[0]
    if (row.get("commits") != [commit] or not _count(row.get("lines")) or row["lines"] != side["lines"]
            or row["lines"] > report["window"]["lines"] or not isinstance(row.get("slis"), dict)):
        return None
    return row["slis"]


def _has_sample(counts, value, lines):
    if not isinstance(counts, dict):
        return False
    # These are observation counts from the 11-A counting rules. Numerators alone cannot establish a sample.
    for denominator, numerator, complement in (("eligible", "good", "server_errors"), ("passed_v1", "completed", "misses"),
                                                ("attempted", "answers", None), ("deliveries", "drawn_x6", None)):
        if denominator in counts:
            total, good = counts[denominator], counts.get(numerator)
            return (_count(total) and total > 0 and (denominator == "deliveries" or total <= lines)
                    and _count(good) and good <= total and value == Fraction(good, total)
                    and (complement is None or (_count(counts.get(complement)) and counts[complement] == total-good)))
    if "appended" in counts or "append_failed" in counts:
        good, bad = counts.get("appended"), counts.get("append_failed")
        return _count(good) and _count(bad) and 0 < good+bad <= lines and value == Fraction(good, good+bad)
    if set(counts) == {"misses"}:
        # A populated revision with zero unresolved citations legitimately reports 1; an absent revision cannot.
        return _count(counts["misses"]) and counts["misses"] <= lines and value == int(counts["misses"] == 0)
    for field in ("requests", "status_lines", "verified_answers", "observations"):
        if field in counts:
            return (_count(counts[field]) and counts[field] > 0 and (field == "observations" or counts[field] <= lines)
                    and ("over_objective" not in counts or (_count(counts["over_objective"]) and counts["over_objective"] <= counts[field])))
    return False


def _measurement(entry, row, lines, native_fields):
    """None means unreported or inconsistent. A measured report-only value has no pass/fail target."""
    if (not isinstance(row, dict) or row.get("computed") is not True or "meets" not in row
            or not _same_json(row.get("objective"), entry.objective)
            or not _same_json(row.get("package_window"), entry.window)):
        return None
    counts = row.get("counts")
    if not isinstance(counts, dict):
        return None
    gaps = None
    if native_fields is None:
        # A row absent from the log reporter needs a measured sample from its declared source.
        if set(counts) != {"observations"} or not _same_json(row.get("observation_source"), entry.source):
            return None
    elif "unreadable" in counts:
        # A partial native row can attest only to a miss even under the best case.
        gaps = counts["unreadable"]
        if (set(counts) != native_fields | {"unreadable"} or not _count(gaps) or not 0 < gaps <= lines
                or row["meets"] is not False or entry.slo_class == "report"):
            return None
    elif set(counts) != native_fields:
        return None
    raw = row.get("value")
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,64}/[1-9][0-9]{0,63}", raw):
        return None
    value = Fraction(raw)
    if ((entry.objective["unit"] == "share" and value > 1)
            or not _has_sample(row.get("counts"), value, lines)):
        return None
    if gaps is not None:
        # _has_sample checked the native types, totals and fractions. The good counts
        # must also include every gap. The queue counts only actual age samples.
        good = {"api-availability": "good", "answer-rate": "answers", "verification-completion": "completed",
                "provenance": "appended"}.get(entry.id)
        if good:
            if counts[good] < gaps:
                return None
        elif entry.id.startswith("latency-p95-"):
            n = counts["requests"]
            if not n // 20 < counts["over_objective"] <= n - gaps:
                return None
        elif entry.id == "v3-queue-age":
            if counts["status_lines"] + gaps > lines or value.denominator != 1:
                return None
        else:
            return None
    op, target = entry.objective["comparator"], entry.objective["target"]
    if op == "report_only":
        return "reported" if target is None and row["meets"] is None else None
    threshold = Fraction(target["numerator"], target["denominator"]) if isinstance(target, dict) else Fraction(str(target))
    meets = {">=": value >= threshold, "<=": value <= threshold, "==": value == threshold}[op]
    if row["meets"] is not meets:
        return None
    return "met" if meets else "missed"


def environment_events(package):
    return {entry.source["event"]: entry.id for entry in package.operations.slo if entry.id in ENVIRONMENT_SLIS}


def undated_observations(lines, package):
    """Bounded reports omit undated observations. Only the export reader can flag these gaps."""
    events = environment_events(package)
    missing = set()
    for line in lines:
        if line["revision"] == "unknown" and instant(line["time"]) is None:
            event = line["payload"].get("event")
            if isinstance(event, str) and event in events:
                missing.add(events[event])
    return missing


def _job_row(report, serving_lines):
    rows = [r for r in report["revisions"] if isinstance(r, dict) and r.get("revision") == "unknown"]
    if len(rows) == 1:
        row = rows[0]
        size = row.get("lines")
        if (_count(size) and 0 < size <= report["window"]["lines"] - serving_lines
                and isinstance(row.get("slis"), dict)):
            return row
    return None


def compare_slos(report, package, *, native_count_fields, service, candidate, incumbent, since, until,
                 undated=frozenset()):
    """Evaluate the SLI condition against independently supplied release identities and the exact window."""
    result = {"decision": "hold", "condition": "canary_sli_comparison", "promotion_authorized": False,
              "rollback_slis": [], "shared_ot_misses": [], "hold_slis": [], "not_reported": {}, "problems": []}
    since, until = instant(since), instant(until)
    if (not all(isinstance(side, (list, tuple)) and len(side) == 3 and valid_release_identity(service, *side)
                for side in (candidate, incumbent)) or candidate[0] == incumbent[0]
            or since is None or until is None or since >= until):
        result["problems"].append("invalid release identities or observation window")
        return result
    if (not isinstance(report, dict) or not package.operations or not package.operations.slo
            or report.get("package_sha256") != package.sha256 or report.get("package_version") != package.package_version
            or not isinstance(report.get("comparison"), dict) or not isinstance(report.get("revisions"), list)
            or not _window_matches(report.get("window"), since, until)):
        result["problems"].append("report does not establish the candidate package and observation window")
        return result
    sides = {label: _revision_slis(report, label, identity) for label, identity in (("canary", candidate), ("incumbent", incumbent))}
    serving_lines = sum(report["comparison"][label]["lines"] for label, rows in sides.items() if rows is not None)
    if serving_lines > report["window"]["lines"]:
        result["problems"].append("revision line counts exceed the observation window total")
        return result
    for side, rows in sides.items():
        if rows is None:
            result["problems"].append(f"{side} revision measurements not established")
    result["window"] = {"since": since.isoformat(), "until": until.isoformat()}
    result["releases"] = {label: dict(zip(("revision", "commit", "digest"), identity, strict=True))
                          for label, identity in (("canary", candidate), ("incumbent", incumbent))}
    result["measurements"] = {}
    job = _job_row(report, serving_lines)
    for entry in package.operations.slo:
        states = {}
        values = {}
        # A missing release identity cannot turn a shared breach into a candidate-only miss.
        shared = entry.id in ENVIRONMENT_SLIS
        for side, rows in sides.items():
            source = job if shared else report["comparison"].get(side)
            if shared:
                rows = job["slis"] if job else None
            state = None
            if rows is not None and entry.id in native_count_fields:
                state = _measurement(entry, rows.get(entry.id), source["lines"], native_count_fields[entry.id])
                if entry.id in undated and not (entry.slo_class == "OT" and state == "missed"):
                    state = None
            states[side] = state
            values[side] = rows[entry.id]["value"] if state is not None else None
            if states[side] is None:
                result["not_reported"].setdefault(side, []).append(entry.id)
        result["measurements"][entry.id] = values
        if states["canary"] != "missed":
            continue
        if entry.slo_class == "EG":
            result["rollback_slis"].append(entry.id)
        elif entry.slo_class == "OT":
            if states["incumbent"] == "missed":
                result["shared_ot_misses"].append(entry.id)
            else:
                result["rollback_slis"].append(entry.id)
        elif entry.slo_class == "plan":
            bucket = "rollback_slis" if entry.source["kind"] == "incident_record" else "hold_slis"
            result[bucket].append(entry.id)
        elif entry.slo_class == "report" and entry.reuses == "v3.slo.escalation_share_max":
            result["hold_slis"].append(entry.id)
    if result["rollback_slis"]:
        result["decision"] = "rollback"
    elif not any(result[key] for key in ("not_reported", "hold_slis", "shared_ot_misses", "problems")):
        result["decision"] = "pass"
    return result


def split_fault(intervals, *, service, candidate, incumbent, since, until):
    """Return the first failed part, checking the split before the bounds of each row."""
    cursor = since
    if not isinstance(intervals, list) or not intervals:
        return "interval"
    for interval in intervals:
        if not observed_canary_split(interval, service, candidate, incumbent):
            return "split"
        start, end = instant(interval.get("since")), instant(interval.get("until"))
        if start != cursor or end is None or not cursor < end <= until:
            return "interval"
        cursor = end
    return None if cursor == until else "interval"


def assess_soak(lines, intervals, *, answer_routes, service, candidate, incumbent, since, until, now=None):
    """Count response log lines on the candidate in a trusted full-window export. The end is exclusive."""
    result = {"decision": "hold", "condition": "canary_soak", "promotion_authorized": False,
              "answer_requests": None, "timely_answer_requests": None, "reason": "invalid soak scope", "failed": []}
    since, until = instant(since), instant(until)
    now = datetime.now(UTC) if now is None else instant(now)
    if (since is None or until is None or now is None or since >= until or until > now or not isinstance(lines, list)
            or not all(isinstance(side, (tuple, list)) and len(side) == 3 and valid_release_identity(service, *side)
                       for side in (candidate, incumbent)) or candidate[0] == incumbent[0]):
        return result
    result["reason"] = "continuous canary split not established"
    fault = split_fault(intervals, service=service, candidate=candidate, incumbent=incumbent, since=since, until=until)
    if fault:
        result["failed"] = [fault]
        return result

    result["reason"] = "canary request volume not established"
    result["failed"] = ["count"]
    observed_http = answers = timely = 0
    for line in lines:
        if not isinstance(line, dict):
            return result
        when = instant(line.get("time"))
        if when is not None and when > now:
            return result
        payload = line.get("payload")
        if (line.get("revision") in (None, "", "unknown") and isinstance(payload, dict)
                and payload.get("event") == "http.request" and (when is None or since <= when < until)):
            return result
        if line.get("revision") != candidate[0]:
            continue
        if when is None:
            return result
        if not since <= when < until:
            continue
        if line.get("commit") != candidate[1] or not isinstance(payload, dict):
            return result
        if payload.get("event") != "http.request":
            continue
        if (not isinstance(payload.get("method"), str) or not payload["method"]
                or not isinstance(payload.get("route"), str) or not payload["route"]):
            return result
        observed_http += 1
        if payload["method"] == "POST" and payload["route"] in answer_routes:
            answers += 1
            if when - since < SAMPLE_DEADLINE:
                timely += 1
    if not observed_http:
        return result
    elapsed = until - since
    result.update(answer_requests=answers, timely_answer_requests=timely, elapsed_seconds=int(elapsed.total_seconds()))
    result["failed"] = []
    if timely < MINIMUM_ANSWER_REQUESTS:
        result["failed"].append("volume")
    if elapsed < MINIMUM_SOAK:
        result["failed"].append("time")
    if elapsed >= SAMPLE_DEADLINE and timely < MINIMUM_ANSWER_REQUESTS:
        result.update(decision="rollback", reason="inconclusive at the sample deadline")
    elif not result["failed"]:
        result.update(decision="pass", reason="both soak minima met")
    else:
        result["reason"] = "minimum duration or answer-route sample not yet reached"
    return result
