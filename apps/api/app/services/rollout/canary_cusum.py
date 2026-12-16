"""Replay the Phase 9 chart for one canary, using original append receipts and text-free ranking projections."""

from bisect import bisect_right
import json
import re
from types import SimpleNamespace

from app.gateway.registry import registry_name
from app.services.ranking import cusum
from app.services.ranking.models import candidates
from app.services.ranking.numeric import D, ZERO, to_str
from app.services.ranking.recommission import hold_id
from app.services.ranking.types import Outcome, Skip
from app.services.ranking.vocabulary import SKIP_REASONS
from app.services.rollout.stages import tagged_ready_body, valid_release_identity
from app.services.rollout.triggers import instant


class ChartEvidenceError(ValueError):
    """Only fixed diagnostic text is emitted."""


# These Phase 9 classifications establish why a delivered record has no numeric verdict.
# An unreadable record, unknown generator or stale version leaves a gap in the sequence.
NON_VERDICTS = frozenset({
    "no_verification", "not_generated", "budget_exceeded", "detector_down", "kill_switch",
    "v2_withheld", "no_v2_verdict", "panel_not_reached", "corpus_conflict",
})


def ranking_projection(result, record_hash):
    """Project an outcome_of() result from a verified ledger row. Its original append independently supplies the hash."""
    if (not isinstance(result, (Outcome, Skip)) or not _integer(result.ledger_seq, 1)
            or not isinstance(record_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", record_hash)):
        raise ValueError("expected a Phase 9 ranking result")
    row = {"ledger_seq": result.ledger_seq, "record_hash": record_hash, "kind": "skipped"}
    if isinstance(result, Outcome):
        row.update(kind="outcome", model=result.model, y=result.y)
    elif result.reason in SKIP_REASONS:
        row["reason"] = result.reason
    else:
        raise ValueError("unknown Phase 9 skip classification")
    return row


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def _receipts(lines, candidate, package, start, end, errors, other_appends):
    originals = {}
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("payload"), dict):
            raise ChartEvidenceError("malformed append export")
        body = line["payload"]
        if body.get("event") != "tutor.ledger.appended":
            continue
        origin = line.get("revision")
        when = instant(line.get("time"))
        if when is not None and not start <= when < end:
            continue
        seq = body.get("seq")
        if origin not in (None, "", "unknown", candidate[0]):
            digest, commit = body.get("record_hash"), line.get("commit")
            if (_integer(seq, 1) and when is not None and body.get("duplicate") is False
                    and isinstance(origin, str) and isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}", commit)
                    and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)):
                receipt = (origin, commit, digest)
                if other_appends.setdefault(seq, receipt) != receipt:
                    errors[seq] = "conflicting original appends"
            continue
        if not _integer(seq, 1):
            raise ChartEvidenceError("append sequence missing")
        if when is None:
            errors[seq] = "append time missing"
            continue
        if type(body.get("duplicate")) is not bool:
            errors[seq] = "append origin not established"
            continue
        if body["duplicate"]:
            continue
        if origin != candidate[0]:
            errors[seq] = "original append revision not established"
            continue
        versions = body.get("versions")
        if (line.get("commit") != candidate[1] or not isinstance(versions, dict)
                or versions.get("config_package_sha256") != package.sha256):
            errors[seq] = "append commit or package differs from the candidate"
            continue
        digest, delivery = body.get("record_hash"), body.get("delivery")
        if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or delivery not in ("legacy", "shadow", "delivered")):
            errors[seq] = "append identity or delivery missing"
            continue
        value = (digest, delivery, when)
        if seq in originals and originals[seq] != value:
            errors[seq] = "conflicting original appends"
            continue
        originals[seq] = value
    return originals


def _projection_index(rows, originals, other_appends, errors):
    index = {}
    if not isinstance(rows, list):
        raise ChartEvidenceError("ranking projection missing")
    for row in rows:
        if not isinstance(row, dict):
            raise ChartEvidenceError("invalid ranking projection")
        seq = row.get("ledger_seq")
        if not _integer(seq, 1):
            raise ChartEvidenceError("invalid ranking ledger sequence")
        if seq in other_appends and seq not in originals and row.get("record_hash") == other_appends[seq][2]:
            continue
        if seq not in originals:
            errors.setdefault(seq, "ranking projection has no original append in the chart history window")
            continue
        if row.get("record_hash") != originals[seq][0]:
            errors.setdefault(seq, "ranking result not bound to an original append")
            continue
        required = {"ledger_seq", "record_hash", "kind"}
        if row.get("kind") == "outcome":
            required |= {"model", "y"}
            if not isinstance(row.get("model"), str) or type(row.get("y")) is not int or row["y"] not in (0, 1):
                errors[seq] = "invalid projected verdict"
                continue
        elif row.get("kind") == "skipped" and row.get("reason") in SKIP_REASONS:
            required.add("reason")
        else:
            errors[seq] = "unrecognised ranking result"
            continue
        if set(row) != required or (seq in index and row != index[seq]):
            errors[seq] = "ambiguous ranking projection"
            continue
        index[seq] = row
    return index


def _closed_windows(closure, open_hold, pending, window_size, stream, used_events):
    if (not open_hold or set(closure) != {"after_ledger_seq", "checked_utc", "hold_id", "windows"}
            or closure.get("hold_id") != open_hold or not isinstance(closure.get("windows"), list)):
        return False
    seen, events = set(), set()
    for row in closure["windows"]:
        if not isinstance(row, dict) or set(row) != {
            "alarm_ledger_seq", "v3_event_seq", "kind", "stream", "raised_at",
            "from_ledger_seq", "window_deliveries", "draws_seen", "remaining",
        }:
            return False
        seq, event = row.get("alarm_ledger_seq"), row.get("v3_event_seq")
        head, draws = row.get("from_ledger_seq"), row.get("draws_seen")
        if (not _integer(seq, 1) or seq not in pending or seq in seen or not _integer(event, 1) or event in events or event in used_events
                or row.get("kind") != "cusum_alarm" or row.get("stream") != stream or instant(row.get("raised_at")) != pending[seq]
                or not _integer(head, seq) or not _integer(draws, window_size)
                or draws > closure["after_ledger_seq"] - head or type(row.get("window_deliveries")) is not int
                or row["window_deliveries"] != window_size or not _integer(row.get("remaining")) or row["remaining"] != 0):
            return False
        seen.add(seq)
        events.add(event)
    if seen != pending.keys():
        return False
    used_events.update(events)
    return True


def _closure_index(closures, receipts, created, until, problems):
    # X5 counts deliveries across the ledger. A valid watermark can be between this revision's own appends.
    seqs = sorted(receipts)
    lower = [created]
    upper = [until] * (len(seqs) + 1)
    for seq in seqs:
        lower.append(max(lower[-1], receipts[seq][2]))
    for i in reversed(range(len(seqs))):
        upper[i] = min(upper[i+1], receipts[seqs[i]][2])
    by_seq, disputed = {}, set()
    for closure in closures:
        boundary = closure.get("after_ledger_seq") if isinstance(closure, dict) else None
        if not _integer(boundary, 1):
            problems.append("invalid X5 closure boundary")
            continue
        if boundary in disputed:
            continue
        if boundary in by_seq:
            if json.dumps(by_seq[boundary], sort_keys=True) == json.dumps(closure, sort_keys=True):
                continue
            del by_seq[boundary]
            disputed.add(boundary)
            problems.append("conflicting X5 closure records")
            continue
        verified = instant(closure.get("checked_utc"))
        cut = bisect_right(seqs, boundary)
        if verified is None or verified >= until or not lower[cut] <= verified <= upper[cut]:
            problems.append("invalid X5 closure boundary")
            disputed.add(boundary)
            continue
        by_seq[boundary] = closure
    return by_seq


def assess_cusum(evidence, lines, package, *, service, candidate, since, until):
    """Replay from revision creation. Only crossings inside the requested half-open soak trigger its rollback."""
    result = {"decision": "hold", "state": "unreported", "promotion_authorized": False, "stop_the_line": False,
              "excludes_grounded_tutor_and_fallbacks": True,
              "verified_outcomes": 0, "ranking_skips": {}, "alarms": [], "problems": []}
    since, until = instant(since), instant(until)
    if (not isinstance(candidate, (list, tuple)) or len(candidate) != 3 or not valid_release_identity(service, *candidate)
            or since is None or until is None or since >= until or not isinstance(lines, list)):
        result["problems"].append("invalid chart scope")
        return result
    stream = f"canary:{service}:{candidate[0]}"
    result["stream"] = stream
    ready = tagged_ready_body(evidence, service, candidate)
    if (not ready or ready.get("revision") != candidate[0] or ready.get("config_package_sha256") != package.sha256):
        result["problems"].append("candidate ranking readiness not established")
        return result
    if ready.get("ranking_mode") == ready.get("ranking_setting") == "off":
        result.update(decision="pass", state="ranking_off")
        return result
    ranking, gateway = ready.get("ranking"), ready.get("gateway")
    environment = evidence["health"]["body"].get("environment")
    if (ready.get("ranking_mode") != "shadow" or ready.get("ranking_setting") not in ("shadow", "on")
            or not package.ranking or not package.gateway or not isinstance(ranking, dict)
            or ranking.get("parameters_sha256") != package.ranking.parameters_sha256 or ranking.get("available") is not True
            or not isinstance(environment, str) or not environment or not isinstance(gateway, dict)):
        result["problems"].append("active ranking configuration not established")
        return result
    settings = SimpleNamespace(environment=environment)
    if gateway.get("registry") != registry_name(settings, package.gateway.registries):
        result["problems"].append("candidate environment and gateway registry disagree")
        return result
    created = instant(evidence["revision_export"]["metadata"].get("creationTimestamp"))
    if (created is None or created > since or instant(evidence.get("history_since")) != created
            or instant(evidence.get("history_until")) != until or not isinstance(evidence.get("earlier_lines"), list)):
        result["problems"].append("complete revision chart history not established")
        return result
    try:
        errors, other_appends = {}, {}
        prior = _receipts(evidence["earlier_lines"], candidate, package, created, since, errors, other_appends)
        current = _receipts(lines, candidate, package, since, until, errors, other_appends)
        if not current:
            raise ChartEvidenceError("no original candidate appends established during the soak")
        if prior.keys() & current.keys() or (prior and current and max(prior) >= min(current)):
            raise ChartEvidenceError("ledger order crosses the observation boundary")
        receipts = prior | current
        for seq in receipts.keys() & other_appends.keys():
            errors[seq] = "conflicting original appends"
        rows = _projection_index(evidence.get("ranking_rows"), receipts, other_appends, errors)
        closures = evidence.get("x5_closures")
        if not isinstance(closures, list):
            result["problems"].append("X5 closure evidence missing")
            closures = []
        by_seq = _closure_index(closures, receipts, created, until, result["problems"])
    except ChartEvidenceError as error:
        result["problems"].append(str(error))
        return result

    allowed = {m.adapter_id for m in candidates(package, settings) if m.adapter_id != "claude-tutor"}
    config = package.ranking.block["cusum"]
    a, b = cusum.constants(D(config["p0"]), D(config["p1"]))
    h = D(config["h"])
    statistic, n, active_hold, pending, used_events = ZERO, 0, None, {}, set()
    for seq in sorted(receipts.keys() | by_seq.keys() | errors.keys()):
        if seq in errors:
            result["problems"].append(errors[seq])
            break  # A later bad row cannot revoke an alarm proved by the preceding ledger prefix.
        if seq in receipts and receipts[seq][1] == "delivered":
            row = rows.get(seq)
            if row is None or (row["kind"] == "outcome" and row["model"] not in allowed):
                result["problems"].append("delivered append lacks an eligible ranking result")
                break
            if row["kind"] == "skipped":
                reason = row["reason"]
                if seq in current:
                    skips = result["ranking_skips"]
                    skips[reason] = skips.get(reason, 0) + 1
                if reason not in NON_VERDICTS:
                    result["problems"].append("ranking could not classify a delivered append")
                    break
            else:
                statistic = cusum.update(statistic, 1-row["y"], a, b)
                n += 1
                if seq in current:
                    result["verified_outcomes"] += 1
                if statistic > h:
                    sustained = active_hold is not None
                    active_hold = active_hold or hold_id("alarm", stream, seq)
                    pending[seq] = receipts[seq][2]
                    if seq in current:
                        alarm = {"alarm_schema": "cusum-alarm-v1", "stream": stream, "p0": float(config["p0"]),
                                 "p1": float(config["p1"]), "h": float(h), "statistic": float(statistic),
                                 "observations": n, "raised_at": receipts[seq][2].isoformat().replace("+00:00", "Z")}
                        result["alarms"].append({"ledger_seq": seq, "sustained": sustained, "hold_id": active_hold, "x5_alarm": alarm})
                        result["stop_the_line"] |= sustained
                    statistic, n = ZERO, 0
        if seq in by_seq:
            if _closed_windows(by_seq[seq], active_hold, pending, package.v3.x5_window_deliveries, stream, used_events):
                active_hold, pending = None, {}
            else:
                result["problems"].append("closure does not establish every open X5 window")
    result.update(statistic=to_str(statistic), observations_since_reset=n, open_x5_windows=len(pending))
    if result["alarms"]:
        result.update(decision="rollback", state="alarm")
    elif active_hold:
        result.update(decision="hold", state="x5_open")
    elif not result["problems"]:
        result.update(decision="pass", state="observed" if result["verified_outcomes"] else "no_verified_outcomes")
    return result


def apply_exported_alarms(result, lines, package, *, service, candidate, since, until):
    """A registered candidate alarm is independent of missing chart inputs or comparator SLIs."""
    since, until = instant(since), instant(until)
    result.update(alarm_observed=False, x5_recorded=False)
    if (not package.ranking or since is None or until is None or since >= until
            or not valid_release_identity(service, *candidate)):
        return result
    stream = f"canary:{service}:{candidate[0]}"
    h = D(package.ranking.block["cusum"]["h"])
    for line in lines:
        body = line.get("payload")
        if not isinstance(body, dict) or body.get("stream") != stream:
            continue
        event = body.get("event")
        if event not in ("ranking.alarm", "ranking.sustained_alarm", "v3.x5_event"):
            continue
        if event == "v3.x5_event" and body.get("kind") != "cusum_alarm":
            continue
        stamp, versions = instant(line.get("time")), body.get("versions")
        if stamp is not None and not since <= stamp < until:
            continue
        if (stamp is None or line.get("revision") != candidate[0] or line.get("commit") != candidate[1]
                or not isinstance(versions, dict) or versions.get("config_package_sha256") != package.sha256):
            result["problems"].append("exported canary alarm lacks candidate attribution")
            continue
        if event == "v3.x5_event":
            result["x5_recorded"] = True
        else:
            value = body.get("statistic")
            if (type(value) not in (int, float, str) or not re.fullmatch(r"[0-9]{1,32}(\.[0-9]{1,32})?", str(value))
                    or D(str(value)) <= h or not _integer(body.get("observations"), 1)
                    or type(body.get("sustained")) is not bool or (event == "ranking.sustained_alarm" and not body["sustained"])):
                result["problems"].append("exported canary alarm conflicts with its threshold or fields")
                continue
            result["stop_the_line"] |= body["sustained"]
        result["alarm_observed"] = True
    if result["alarm_observed"]:
        if result["state"] == "ranking_off":
            result["problems"].append("observed canary alarm conflicts with reported off mode")
        result["replay_state"] = result["state"]
        result["state"] = "alarm_observed"
        result["decision"] = "rollback"
    elif result["problems"] and result["decision"] == "pass":
        result["decision"] = "hold"
    return result
