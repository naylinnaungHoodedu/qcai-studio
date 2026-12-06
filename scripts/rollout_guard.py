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
from app.services.rollout.stages import SERVICES
from app.services.rollout.canary_cusum import apply_exported_alarms, assess_cusum
from app.services.rollout.stop_events import assess_stop_events
from app.services.rollout.triggers import assess_soak, compare_slos, instant

if __package__:
    from . import slo_report
else:
    import slo_report


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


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


def _export_lines(raw_lines, since, until, now):
    """Deduplicate identified deliveries and refuse ambiguous repeats before either measurement uses them."""
    cloud, identified, bare = {}, set(), set()
    unique, normalised = [], []
    for line in raw_lines:
        if not isinstance(line, dict):
            raise ValueError("invalid export entry")
        entry = slo_report.normalise(line)
        when = instant(entry["time"])
        if when is not None and when > now:
            raise ValueError("log observation is in the future")
        if when is not None and not since <= when < until:
            continue
        payload = entry["payload"]
        if payload.get("event") == "http.request":
            status = payload.get("status")
            if type(status) is not int or not 100 <= status <= 599:
                raise ValueError("invalid HTTP observation")
        # A raw event and its Cloud Logging wrapper may describe the same response.
        # Do not count both merely because the outer JSON or UTC spelling differs.
        observation = {**entry, "time": when.isoformat() if when else None,
                       "payload": {key: val for key, val in payload.items() if key != "time"}}
        fingerprint = sha256(json.dumps(observation, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).digest()
        if "insertId" in line:
            log, identifier = line.get("logName"), line["insertId"]
            stamped = instant(line.get("timestamp", payload.get("time")))
            if not isinstance(log, str) or not log or not isinstance(identifier, str) or not identifier or stamped is None:
                raise ValueError("invalid export identity")
            if fingerprint in bare:
                raise ValueError("ambiguous mixed log representations")
            key = (log, identifier, entry["revision"], stamped)
            if key in cloud:
                if cloud[key] != fingerprint:
                    raise ValueError("conflicting export entries")
                continue
            cloud[key] = fingerprint
            identified.add(fingerprint)
        elif fingerprint in bare or fingerprint in identified:
            raise ValueError("ambiguous repeated entry without an export identity")
        else:
            bare.add(fingerprint)
        unique.append(line)
        normalised.append(entry)
    return unique, normalised


def _canary_signals(lines):
    """Select chart and stop inputs for when the full measurement export is unusable."""
    chart, stops = [], []
    for line in lines:
        if not isinstance(line, dict):
            continue
        payload = line.get("jsonPayload", line)
        if not isinstance(payload, dict):
            continue
        if payload.get("event") in ("tutor.ledger.appended", "ranking.alarm", "ranking.sustained_alarm", "v3.x5_event"):
            chart.append(line)
        if payload.get("event") == "citations.unresolved_on_read" or payload.get("event_type") == "config.override":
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
    try:
        lines, normalised = _export_lines(packet["lines"], since, until, now)
        chart_lines = stop_lines = normalised
    except EXPORT_ERRORS:
        export_problem = True
        chart_export, stop_export = _canary_signals(packet["lines"])
        try:
            _, chart_lines = _export_lines(chart_export, since, until, now)
        except EXPORT_ERRORS:
            chart_lines = []
        try:
            _, stop_lines = _export_lines(stop_export, since, until, now)
        except EXPORT_ERRORS:
            stop_lines = []
    evidence = packet.get("canary_chart")
    if isinstance(evidence, dict) and isinstance(evidence.get("earlier_lines"), list):
        start = instant(evidence.get("history_since"))
        try:
            if start is None or start > since:
                raise ValueError("invalid chart history")
            _, earlier = _export_lines(evidence["earlier_lines"], start, since, now)
            evidence = {**evidence, "earlier_lines": earlier}
        except EXPORT_ERRORS:
            evidence = None
    chart_scope = {key: scope[key] for key in ("service", "candidate", "since", "until")}
    chart = assess_cusum(evidence, chart_lines, package, **chart_scope)
    apply_exported_alarms(chart, chart_lines, package, **chart_scope)
    if chart_only:
        if export_problem:
            chart["problems"].extend(refused["problems"])
            if chart["decision"] == "pass":
                chart["decision"] = "hold"
        return chart
    stops = assess_stop_events(stop_lines, package, **chart_scope)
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
    parser = argparse.ArgumentParser(description=__doc__)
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
        report = json.load(sys.stdin, object_pairs_hook=_unique_fields)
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
