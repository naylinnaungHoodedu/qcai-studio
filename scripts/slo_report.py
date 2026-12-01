"""Compute each SLI per Cloud Run revision from exported JSON log lines, and name each revision and its commits (Phase 11
design E19; plan Phase 11 I, "creates the SLIs and alerts that Phase 12 triggers use"; the in-repo half of a canary
comparison).

Run: python scripts/slo_report.py LINES.jsonl [--package PATH] [--since ISO] [--until ISO]
                                  [--canary REVISION --incumbent REVISION]
         prints the report as JSON; exits 0, or 1 when --canary is given and the canary is flagged, 2 when the lines or
         the package cannot be read

Each line is one JSON object: either a line as the API writes it to stderr (app/core/structured_logging.py) or a Cloud
Logging entry whose jsonPayload holds it. The revision is the line's versions.cloud_run_revision (else the entry's
resource.labels.revision_name) and its commit versions.commit; the time is the line's "time" (else the entry's
"timestamp"). --since and --until (ISO 8601, inclusive start, exclusive end) bound the window; lines outside it are
counted as excluded.

The SLIs are the package's operations.slo rows, computed by their counting rules where the log lines hold them:
api-availability, the three latency p95 rows (nearest rank, k = ceil(0.95 n) - 1), answer-rate,
verification-completion, citation-resolution, provenance, v3-queue-age, audit-coverage and cost-per-verified-answer.
The others say why they are not computed here (an uptime check, an incident record, labelled traffic, or a field the
line does not carry). Shares and their burn rates are exact fractions ("n/d"). An SLI is flagged when its objective is
missed, or when its burn rate reaches the package's page burn rate. With --canary and --incumbent the report sets the
two revisions side by side, names their commits, and lists the canary's flags and the incumbent's.

Pure: no database, no network, no subprocess; it writes nothing.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from fractions import Fraction
import json
import math
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.config_package import DEFAULT_PACKAGE_PATH, ConfigPackageError, load_config_package  # noqa: E402

# The route classes of monitoring_config.py (equal there and registered routes of the application: the test
# test_the_slo_route_classes_are_one_list_of_registered_routes).
ANSWER_ROUTES = ("/tutor/turns", "/qa/ask", "/assistant/chat")
SEARCH_ROUTE = "/search"
NOT_COMPUTED = {
    "frontend-ready-availability": "an uptime-check SLI, not in the log lines",
    "correct-abstention": "needs labelled in-domain traffic; the log lines carry no label",
    "privacy-incidents": "an incident-record SLI (docs/operations/incidents/INDEX.md), not in the log lines",
    "escalation-share": "reported by the V3 worker's status line as a whole-queue figure, not per revision",
    "residual-error": "reported by the V3 worker's status line per UTC month, not per revision",
    "panel-availability": "the line carries panel_mode, not the families reached; read it from panel_mode by hand until D-06 fixes a share",
}


class LinesError(ValueError):
    """The lines cannot be read at all (exit 2)."""


def _when(text: Any) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def read_lines(path: Path) -> list[dict[str, Any]]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LinesError(f"{path}: {type(exc).__name__}") from exc
    lines = []
    for number, text in enumerate(raw.splitlines(), start=1):
        if not text.strip():
            continue
        try:
            entry = json.loads(text)
        except ValueError as exc:
            raise LinesError(f"line {number} is not JSON") from exc
        if not isinstance(entry, dict):
            raise LinesError(f"line {number} is not an object")
        lines.append(entry)
    return lines


def normalise(entry: dict[str, Any]) -> dict[str, Any]:
    """One line's payload, revision, commit and time, from either shape."""
    payload = entry.get("jsonPayload") if isinstance(entry.get("jsonPayload"), dict) else entry
    versions = payload.get("versions") if isinstance(payload.get("versions"), dict) else {}
    labels = (entry.get("resource") or {}).get("labels") or {}
    return {"payload": payload, "revision": versions.get("cloud_run_revision") or labels.get("revision_name") or "unknown",
            "commit": versions.get("commit") or "unknown", "time": _when(payload.get("time")) or _when(entry.get("timestamp"))}


def _share_text(value: Fraction | None) -> str | None:
    return None if value is None else f"{value.numerator}/{value.denominator}"


def _target(objective: dict[str, Any]) -> Fraction | None:
    target = objective.get("target")
    if isinstance(target, dict):
        return Fraction(target["numerator"], target["denominator"])
    return None if target is None else Fraction(str(target))


def _meets(value: Fraction | None, comparator: str, target: Fraction | None) -> bool | None:
    if value is None or target is None or comparator == "report_only":
        return None
    return {">=": value >= target, "<=": value <= target, "==": value == target}[comparator]


def nearest_rank(values: list[Fraction], share: Fraction) -> Fraction | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def _events(lines: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [line["payload"] for line in lines if line["payload"].get("event") == name]


def _number(value: Any) -> Fraction | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return None


def _share(good: int, total: int) -> Fraction | None:
    return None if total == 0 else Fraction(good, total)


def compute_sli(entry, lines: list[dict[str, Any]], page_burn: Fraction) -> dict[str, Any]:
    """One SLO row over one revision's lines."""
    out: dict[str, Any] = {"objective": json.loads(json.dumps(entry.objective)), "burn_policy": entry.burn_policy, "severity": entry.severity}
    if entry.id in NOT_COMPUTED:
        return out | {"computed": False, "reason": NOT_COMPUTED[entry.id]}
    target = _target(entry.objective)
    comparator = entry.objective["comparator"]
    value: Fraction | None = None
    bad_share: Fraction | None = None
    allowance: Fraction | None = None
    counts: dict[str, Any] = {}
    if entry.id == "api-availability":
        eligible = [line for line in _events(lines, "http.request") if not 400 <= int(line.get("status", 0)) < 500]
        good = sum(1 for line in eligible if int(line.get("status", 0)) < 500)
        counts = {"eligible": len(eligible), "good": good, "server_errors": len(eligible) - good}
        value = _share(good, len(eligible))
        bad_share, allowance = (None if value is None else 1 - value), (None if target is None else 1 - target)
    elif entry.id.startswith("latency-p95-"):
        requests = _events(lines, "http.request")
        if entry.id == "latency-p95-read":
            chosen = [line for line in requests if line.get("method") == "GET" and line.get("route") != SEARCH_ROUTE]
        elif entry.id == "latency-p95-search":
            chosen = [line for line in requests if line.get("method") == "GET" and line.get("route") == SEARCH_ROUTE]
        else:
            chosen = [line for line in requests if line.get("method") == "POST" and line.get("route") in ANSWER_ROUTES]
        latencies = [number for number in (_number(line.get("latency_ms")) for line in chosen) if number is not None]
        value = nearest_rank(latencies, Fraction(95, 100))
        over = sum(1 for latency in latencies if target is not None and latency > target)
        counts = {"requests": len(latencies), "over_objective": over}
        bad_share, allowance = _share(over, len(latencies)), Fraction(1, 20)
    elif entry.id == "answer-rate":
        attempted = _events(lines, "tutor.ledger.attempted")
        answers = sum(1 for line in attempted if line.get("decision") == "answer")
        counts = {"attempted": len(attempted), "answers": answers}
        value = _share(answers, len(attempted))
    elif entry.id == "verification-completion":
        passed = [line for line in _events(lines, "tutor.v2.run") if line.get("passed_v1") is True]
        completed = sum(1 for line in passed if line.get("completed") is True)
        counts = {"passed_v1": len(passed), "completed": completed, "misses": len(passed) - completed}
        value = _share(completed, len(passed))
    elif entry.id == "citation-resolution":
        misses = len(_events(lines, "citations.unresolved_on_read"))
        counts = {"misses": misses}
        value = Fraction(1) if misses == 0 else Fraction(0)
    elif entry.id == "provenance":
        appended = sum(1 for line in _events(lines, "tutor.ledger.appended") if line.get("delivery") == "legacy")
        failed = sum(1 for line in _events(lines, "tutor.ledger.append_failed") if line.get("delivery") == "legacy")
        counts = {"appended": appended, "append_failed": failed}
        value = _share(appended, appended + failed)
    elif entry.id == "v3-queue-age":
        ages = [number for number in (_number((line.get("queue") or {}).get("age_p90_s")) for line in _events(lines, "v3.status"))
                if number is not None]
        counts = {"status_lines": len(ages)}
        value = max(ages) if ages else None
    elif entry.id == "audit-coverage":
        scans = _events(lines, "v3.scan")
        drawn = sum(int(line.get("drawn_x6") or 0) for line in scans)
        deliveries = sum(int(line.get("deliveries") or 0) for line in scans)
        counts = {"drawn_x6": drawn, "deliveries": deliveries}
        value = _share(drawn, deliveries)
    elif entry.id == "cost-per-verified-answer":
        completed = [line for line in _events(lines, "tutor.v2.run") if line.get("completed") is True]
        units = sum((_number(line.get("cost_units")) or Fraction(0)) for line in completed)
        counts = {"verified_answers": len(completed), "cost_units": str(units)}
        value = None if not completed else units / len(completed)
    else:
        return out | {"computed": False, "reason": "no counting rule in this report"}
    result = out | {"computed": True, "counts": counts, "value": _share_text(value), "meets": _meets(value, comparator, target)}
    if bad_share is not None and allowance:
        burn = bad_share / allowance
        result["burn_rate"] = _share_text(burn)
        result["page_burn"] = burn >= page_burn
    result["flagged"] = result["meets"] is False or result.get("page_burn") is True
    return result


def report(lines: list[dict[str, Any]], package, *, since: datetime | None = None, until: datetime | None = None,
           canary: str | None = None, incumbent: str | None = None) -> dict[str, Any]:
    normalised = [normalise(line) for line in lines]
    inside = [line for line in normalised
              if (since is None or (line["time"] is not None and line["time"] >= since))
              and (until is None or (line["time"] is not None and line["time"] < until))]
    page_burn = Fraction(str(package.operations.burn_policies["page"]["burn_rate"]))
    revisions: dict[str, list[dict[str, Any]]] = {}
    for line in inside:
        revisions.setdefault(line["revision"], []).append(line)
    times = sorted(line["time"] for line in inside if line["time"] is not None)
    by_revision = {}
    for revision, group in sorted(revisions.items()):
        slis = {entry.id: compute_sli(entry, group, page_burn) | {"package_window": json.loads(json.dumps(entry.window))} for entry in package.operations.slo}
        by_revision[revision] = {"revision": revision, "commits": sorted({line["commit"] for line in group}), "lines": len(group),
                                 "slis": slis, "flagged": sorted(sli_id for sli_id, sli in slis.items() if sli.get("flagged"))}
    out: dict[str, Any] = {
        "package_version": package.package_version, "package_sha256": package.sha256,
        "window": {"since": since.isoformat() if since else None, "until": until.isoformat() if until else None,
                   "first_line": times[0].isoformat() if times else None, "last_line": times[-1].isoformat() if times else None,
                   "lines": len(inside), "excluded": len(normalised) - len(inside)},
        "revisions": list(by_revision.values()),
    }
    if canary is not None or incumbent is not None:
        sides = {}
        for side, revision in (("canary", canary), ("incumbent", incumbent)):
            row = by_revision.get(revision or "")
            sides[side] = {"revision": revision, "commits": row["commits"] if row else [], "lines": row["lines"] if row else 0,
                           "flagged": row["flagged"] if row else [], "present": row is not None}
        out["comparison"] = sides
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("lines", type=Path)
    parser.add_argument("--package", type=Path, default=DEFAULT_PACKAGE_PATH)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--canary")
    parser.add_argument("--incumbent")
    args = parser.parse_args(argv)
    if (args.canary is None) != (args.incumbent is None):
        print("slo_report: --canary and --incumbent go together", file=sys.stderr)
        return 2
    bounds = {}
    for name in ("since", "until"):
        text = getattr(args, name)
        bounds[name] = None if text is None else _when(text)
        if text is not None and bounds[name] is None:
            print(f"slo_report: --{name} must be an ISO 8601 time with a zone", file=sys.stderr)
            return 2
    try:
        package = load_config_package(args.package, governed=True)
        lines = read_lines(args.lines)
    except (ConfigPackageError, LinesError) as exc:
        print(f"slo_report: {exc}", file=sys.stderr)
        return 2
    if package.operations is None:
        print("slo_report: the package has no operations block (package v9 or later)", file=sys.stderr)
        return 2
    result = report(lines, package, since=bounds["since"], until=bounds["until"], canary=args.canary, incumbent=args.incumbent)
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    comparison = result.get("comparison")
    if comparison is not None and (comparison["canary"]["flagged"] or not comparison["canary"]["present"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
