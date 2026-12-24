"""Check canary service levels using a supplied Phase 11 JSON report. No traffic commands are emitted."""

import argparse
from datetime import UTC, datetime
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.config_package import ConfigPackageError, DEFAULT_PACKAGE_PATH, load_config_package
from app.services.rollout.results import PACKET_LIMIT, decode_packet, duplicate_option
from app.services.rollout.stages import SERVICES
from app.services.rollout.canary_cusum import apply_exported_alarms, assess_cusum
from app.services.rollout.stop_events import assess_stop_events
from app.services.rollout.triggers import assess_soak, compare_slos, instant

if __package__:
    from . import slo_report
else:
    import slo_report


def native_count_fields(package):
    """Take the expected counter names from the installed reporter; the input report cannot choose its own denominator."""
    if package.operations is None:
        return {}
    page_burn = Fraction(str(package.operations.burn_policies["page"]["burn_rate"]))
    fields = {}
    for entry in package.operations.slo:
        empty = slo_report.compute_sli(entry, [], page_burn)
        fields[entry.id] = set(empty["counts"]) if empty["computed"] else None
    return fields


EXPORT_ERRORS = (TypeError, ValueError, AttributeError, OverflowError, RecursionError)


def _export_entry(line, since, until, *, now=None):
    if not isinstance(line, dict):
        raise ValueError("invalid export entry")
    entry = slo_report.normalise(line)
    when = instant(entry["time"])
    if now is not None and when is not None and when > now:
        raise ValueError("log observation is in the future")
    if when is not None and not since <= when < until:
        return None
    payload = entry["payload"]
    if payload.get("event") == "http.request":
        status = payload.get("status")
        if type(status) is not int or not 100 <= status <= 599:
            raise ValueError("invalid HTTP observation")
    # Cloud wrappers and different UTC spellings must not give one observation two fingerprints.
    observation = {**entry, "time": when.isoformat() if when else None,
                   "payload": {key: val for key, val in payload.items() if key != "time"}}
    fingerprint = sha256(json.dumps(observation, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).digest()
    identity = None
    if "insertId" in line:
        log, identifier = line.get("logName"), line["insertId"]
        stamped = instant(line.get("timestamp", payload.get("time")))
        if not isinstance(log, str) or not log or not isinstance(identifier, str) or not identifier or stamped is None:
            raise ValueError("invalid export identity")
        identity = (log, identifier, entry["revision"], stamped)
    return entry, fingerprint, identity


def _export_lines(raw_lines, since, until, now):
    """Refuse an ambiguous full export before using it as a denominator."""
    cloud, identified, bare = {}, set(), set()
    unique, normalised = [], []
    for line in raw_lines:
        parsed = _export_entry(line, since, until, now=now)
        if parsed is None:
            continue
        entry, fingerprint, identity = parsed
        if identity is not None:
            if fingerprint in bare:
                raise ValueError("ambiguous mixed log representations")
            if identity in cloud:
                if cloud[identity] != fingerprint:
                    raise ValueError("conflicting export entries")
                continue
            cloud[identity] = fingerprint
            identified.add(fingerprint)
        elif fingerprint in bare or fingerprint in identified:
            raise ValueError("ambiguous repeated entry without an export identity")
        else:
            bare.add(fingerprint)
        unique.append(line)
        normalised.append(entry)
    return unique, normalised


def _signal_lines(raw_lines, since, until, *, candidate_revision=None):
    """Keep independent in-window confirmations from an unusable measurement export."""
    retained, identities, conflicts, problems = [], {}, set(), set()
    for line in raw_lines:
        try:
            parsed = _export_entry(line, since, until)
            if parsed is None:
                continue
            entry, fingerprint, identity = parsed
            if candidate_revision is not None and entry["revision"] not in (candidate_revision, "unknown"):
                continue
            if identity is not None:
                previous = identities.get(identity)
                if previous == fingerprint:
                    continue  # The same identified Cloud Logging delivery may be replayed.
                if previous is not None:
                    conflicts.add(identity)
                    problems.add("conflicting event export identity")
                else:
                    identities[identity] = fingerprint
            retained.append(parsed)
        except EXPORT_ERRORS:
            problems.add("malformed event export entry")
    unique = {}
    for entry, fingerprint, identity in retained:
        if identity in conflicts:
            continue
        if fingerprint in unique:
            problems.add("repeated event observation")
        unique.setdefault(fingerprint, entry)
    return list(unique.values()), sorted(problems)


CHART_EVENTS = ("tutor.ledger.appended", "ranking.alarm", "ranking.sustained_alarm", "v3.x5_event")
STOP_EVENT = "citations.unresolved_on_read"
STOP_EVENT_TYPE = "config.override"


def _canary_signals(lines):
    """Select chart and stop inputs for when the full measurement export is unusable."""
    chart, stops = [], []
    for line in lines:
        if not isinstance(line, dict):
            continue
        payload = line.get("jsonPayload", line)
        if not isinstance(payload, dict):
            continue
        if payload.get("event") in CHART_EVENTS:
            chart.append(line)
        if payload.get("event") == STOP_EVENT or payload.get("event_type") == STOP_EVENT_TYPE:
            stops.append(line)
    return chart, stops


def _check_window(packet, package, scope, *, chart_only=False, now=None):
    refused = {"decision": "hold", "promotion_authorized": False, "problems": ["incomplete or malformed observation window"]}
    if not isinstance(packet, dict) or not isinstance(packet.get("lines"), list):
        return refused
    window = packet.get("log_window")
    since, until = instant(scope["since"]), instant(scope["until"])
    now = datetime.now(UTC) if now is None else instant(now)
    if (not isinstance(window, dict) or since is None or until is None or now is None or since >= until or until > now
            or instant(window.get("since")) != since or instant(window.get("until")) != until):
        return refused
    export_problem = False
    chart_problems, stop_problems = [], []
    try:
        lines, normalised = _export_lines(packet["lines"], since, until, now)
        chart_lines = stop_lines = normalised
    except EXPORT_ERRORS:
        export_problem = True
        chart_export, stop_export = _canary_signals(packet["lines"])
        chart_lines, chart_problems = _signal_lines(chart_export, since, until)
        stop_lines, stop_problems = _signal_lines(stop_export, since, until, candidate_revision=scope["candidate"][0])
    evidence = packet.get("canary_chart")
    if isinstance(evidence, dict) and isinstance(evidence.get("earlier_lines"), list):
        start = instant(evidence.get("history_since"))
        if start is None or start > since:
            evidence = None
        else:
            earlier, archive_problems = _signal_lines(evidence["earlier_lines"], start, since)
            evidence = {**evidence, "earlier_lines": earlier}
            chart_problems.extend(archive_problems)
    chart_scope = {key: scope[key] for key in ("service", "candidate", "since", "until")}
    chart = assess_cusum(evidence, chart_lines, package, **chart_scope)
    apply_exported_alarms(chart, chart_lines, package, **chart_scope)
    if chart_only and export_problem:
        chart_problems.extend(refused["problems"])
    if chart_problems:
        chart["problems"].extend(sorted(set(chart_problems)))
        if chart["decision"] == "pass":
            chart["decision"] = "hold"
    if chart_only:
        return chart
    stops = assess_stop_events(stop_lines, package, **chart_scope)
    if stop_problems:
        stops["problems"].extend(stop_problems)
        if stops["decision"] == "pass":
            stops["decision"] = "hold"
    stopped = chart["stop_the_line"] or stops["stop_the_line"]
    decisions = {chart["decision"], stops["decision"]}
    fallback = {**refused, "cusum": chart, "stop_events": stops, "stop_the_line": stopped,
                "decision": "rollback" if "rollback" in decisions else "hold"}
    if export_problem:
        return fallback
    try:
        report = slo_report.report(lines, package, since=since, until=until, canary=scope["candidate"][0],
                                   incumbent=scope["incumbent"][0])
    except EXPORT_ERRORS:
        return fallback
    metrics = compare_slos(report, package, native_count_fields=native_count_fields(package), **scope)
    soak = assess_soak(normalised, packet.get("traffic_intervals"), answer_routes=slo_report.ANSWER_ROUTES, now=now, **scope)
    decisions.update((metrics["decision"], soak["decision"]))
    decision = "rollback" if "rollback" in decisions else "hold" if "hold" in decisions else "pass"
    return {"decision": decision, "promotion_authorized": False, "stop_the_line": stopped,
            "metrics": metrics, "soak": soak, "cusum": chart, "stop_events": stops}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    if duplicate_option(sys.argv[1:] if argv is None else argv):
        parser.error("a rollout option was supplied more than once")
    checks = parser.add_mutually_exclusive_group(required=True)
    checks.add_argument("--check-metrics", action="store_true", help="compare the supplied Phase 11 SLO report")
    checks.add_argument("--check-canary-window", action="store_true", help="measure the supplied export and check the canary soak")
    checks.add_argument("--check-cusum", action="store_true", help="check the canary chart and attributed alarm receipts")
    parser.add_argument("--service", choices=SERVICES, required=True)
    for side in ("canary", "incumbent"):
        for field in ("revision", "commit", "digest"):
            parser.add_argument(f"--{side}-{field}", required=(side == "canary"))
    parser.add_argument("--since", required=True)
    parser.add_argument("--until", required=True)
    args = parser.parse_args(argv)
    if not args.check_cusum and not all((args.incumbent_revision, args.incumbent_commit, args.incumbent_digest)):
        parser.error("the comparison requires both known releases")
    try:
        report = decode_packet(getattr(sys.stdin, "buffer", sys.stdin).read(PACKET_LIMIT + 1))
        package = load_config_package(DEFAULT_PACKAGE_PATH, governed=True)
    except (ConfigPackageError, OSError, ValueError, RecursionError):
        print(json.dumps({"decision": "hold", "promotion_authorized": False, "problems": ["invalid report or package"]}))
        return 1
    scope = {"service": args.service, "candidate": (args.canary_revision, args.canary_commit, args.canary_digest),
             "incumbent": (args.incumbent_revision, args.incumbent_commit, args.incumbent_digest),
             "since": args.since, "until": args.until}
    if args.check_canary_window or args.check_cusum:
        result = _check_window(report, package, scope, chart_only=args.check_cusum)
    else:
        result = compare_slos(report, package, native_count_fields=native_count_fields(package), **scope)
    print(json.dumps(result, sort_keys=True))
    return int(result["decision"] != "pass")


if __name__ == "__main__":
    raise SystemExit(main())
