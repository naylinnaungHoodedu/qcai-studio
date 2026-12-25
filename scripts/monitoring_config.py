"""Monitoring as code: lint the alert, metric and uptime definitions, regenerate the SLO-derived ones, and print the
gcloud plan (Phase 11 design E19; plan Phase 11 I, F and exit P, 13.8; AC-11-8 "the alert definitions are linted").

Run: python scripts/monitoring_config.py --check [--package PATH]
         lints infra/monitoring/ (below) and exits 0 when every rule holds, 1 with each problem printed, 2 when the
         package cannot be read
     python scripts/monitoring_config.py --write [--package PATH]
         regenerates the SLO-derived files (infra/monitoring/metrics/slo.json, infra/monitoring/alerts/slo.json and
         docs/operations/slo.md) from the package's operations.slo; local files only
     python scripts/monitoring_config.py --plan [--package PATH]
         prints the gcloud commands that would create the channels, metrics, uptime checks and alert policies, each
         marked as a cloud write that needs D-05 approval; it runs none of them

The definitions:
  infra/monitoring/metrics/events.json      log-based metrics from infra/cloudrun/observability.md's metric filters
  infra/monitoring/metrics/slo.json         generated: one bad and one total metric per log-sourced SLO row
  infra/monitoring/alerts/events.json       alert policies from observability.md's alerting filters and the
                                            stop-the-line triggers, plus the frontend filters kept "search only"
  infra/monitoring/alerts/slo.json          generated: one alert per SLO row that names a runbook
  infra/monitoring/uptime/checks.json       uptime checks
  infra/monitoring/dashboards/*.json        dashboards (tiles name metrics)
  infra/monitoring/notification-channels.md the channel names (names only, never an address)
  infra/monitoring/stop-the-line.md         one row per plan L2380-2381 trigger, read by --check
  infra/cloudrun/runbooks/<alert-id>.md     one runbook per alert (--plan prints one policy per severity of an alert)

--check enforces: every alerting and metric filter names exactly one registered discriminator (jsonPayload.event,
jsonPayload.event_type with its details keys, or jsonPayload.job; app/core/log_events.py) and only fields registered
for it, never a denylisted field, never a resource clause of its own, and never selects severity>=ERROR without an
event clause; every alert has a severity, the notification channel its severity routes to (SEV-1 pages, SEV-2 goes to
one daily digest, SEV-3 is a ticket), at least one condition and an existing runbook with the six sections (Signal,
Severity, First 15 minutes, Mitigate, Verify, Record) and a link to deployment.md, and every runbook has an alert; the
generated files and docs/operations/slo.md equal what the package generates (the SLO catalogue check); every
stop-the-line trigger has a SEV-1 alert, a named event or non-runtime source and a runbook; a condition that copies a
package value equals it; every burn threshold can be reached (GREATEST_ALERT_SHARE); a threshold reads a metric with one
resource type, and a percentile threshold reads a distribution metric. The frontend diagnostic filters (logger "frontend", outside the registry) are "search only": never a
metric or an alert.

Nothing is created: alert policies, log metrics, uptime checks, dashboards and channels are cloud writes under D-05.
Plan-only: this module imports no process API and has no execute path (design E2). No network, no database.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core import log_events  # noqa: E402
from app.core.config_package import DEFAULT_PACKAGE_PATH, ConfigPackage, ConfigPackageError, load_config_package  # noqa: E402

PROJECT = "naylinnaung"
API_RESOURCE = 'resource.type="cloud_run_revision" AND resource.labels.service_name="qcai-api"'
JOB_RESOURCE = 'resource.type="cloud_run_job"'
RESOURCES = {
    "api": API_RESOURCE,
    "job": JOB_RESOURCE,
    "any": f"(({API_RESOURCE}) OR {JOB_RESOURCE})",
}
# Design E19 routing for one maintainer (L1792 residual "alert fatigue with one maintainer").
ROUTING = {"SEV-1": "sev1-page", "SEV-2": "sev2-daily-digest", "SEV-3": "sev3-ticket"}
# Cloud Monitoring's own policy severity for each.
POLICY_SEVERITY = {"SEV-1": "CRITICAL", "SEV-2": "ERROR", "SEV-3": "WARNING"}
# A burn condition fires when the share of bad events is above burn rate x error budget. That share is at most 1, so the
# greatest burn rate a row can have is 1 / error budget. A threshold above this share is not used: near 1 almost every
# event of the whole window must be bad, so a total failure would alert only when the window is nearly over, or never.
GREATEST_ALERT_SHARE = Fraction(9, 10)
# The shortest time between two notifications of one log-match policy: 5 minutes for SEV-1, a day for SEV-2 and an hour
# for SEV-3. It limits one policy. It does not combine the alerts of several policies into one digest.
NOTIFICATION_RATE_LIMIT = {"SEV-1": "300s", "SEV-2": "86400s", "SEV-3": "3600s"}
# Why --plan prints no condition for a metric_ratio_threshold.
RATIO_NOTE = "a ratio of two distribution metrics has no confirmed form, see infra/monitoring/README.md; read it by hand"
RUNBOOK_SECTIONS = ("## Signal", "## Severity", "## First 15 minutes", "## Mitigate", "## Verify", "## Record")
RUNBOOK_DIR = "infra/cloudrun/runbooks"
INCIDENT_INDEX = "docs/operations/incidents/INDEX.md"
SLO_DOC = "docs/operations/slo.md"
STOP_THE_LINE_DOC = "infra/monitoring/stop-the-line.md"
CHANNELS_DOC = "infra/monitoring/notification-channels.md"
# Plan L2380-2381, the stop-the-line triggers, in the plan's order.
STOP_THE_LINE = ("delivered V1 hard failure", "unresolvable citation", "learner state in an evidential prompt",
                 "licensed text or secret in logs", "privacy incident", "governance override", "red main")
CONDITION_KINDS = ("log_match", "metric_threshold", "metric_ratio_threshold", "burn_rate", "uptime_burn_rate",
                   "uptime_failure", "report_first", "incident_record", "external")
DISCRIMINATORS = ("event", "event_type", "job")
SEVERITY_SELECTOR = re.compile(r"\bseverity\s*(?:>=|>|=)\s*\"?(?:WARNING|ERROR|CRITICAL|ALERT|EMERGENCY)\b")
CLAUSE = re.compile(r"jsonPayload\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)\s*(!=|>=|<=|=|>|<|:)\s*(\([^)]*\)|\"[^\"]*\"|[^\s()]+)")
QUOTED = re.compile(r"\"([^\"]*)\"")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# The answer routes (plan 13.7 latency p95; package row latency-p95-answer: the tutor, assistant and Q&A answers). slo_report.py
# holds the same route classes; test_the_slo_route_classes_are_one_list_of_registered_routes holds the two equal and each
# route a registered route of the application with the method its SLI reads.
ANSWER_ROUTES = ("/tutor/turns", "/qa/ask", "/assistant/chat")
SEARCH_ROUTE = "/search"
_ANSWER = "(" + " OR ".join(f'"{route}"' for route in ANSWER_ROUTES) + ")"
# Each SLO row's signal: the total and bad filters its counting rule reads (the package names the event and field;
# these name the lines). A row whose objective is a latency bound gets its bad filter from the objective itself.
SLO_SIGNALS: dict[str, dict[str, Any]] = {
    "api-availability": {"resource": "api",
                         "total": 'jsonPayload.event="http.request" AND NOT (jsonPayload.status>=400 AND jsonPayload.status<500)',
                         "bad": 'jsonPayload.event="http.request" AND jsonPayload.status>=500'},
    "frontend-ready-availability": {"uptime": "frontend-ready"},
    "latency-p95-read": {"resource": "api",
                         "total": f'jsonPayload.event="http.request" AND jsonPayload.method="GET" AND NOT jsonPayload.route="{SEARCH_ROUTE}"',
                         "latency_field": "latency_ms"},
    "latency-p95-search": {"resource": "api",
                           "total": f'jsonPayload.event="http.request" AND jsonPayload.method="GET" AND jsonPayload.route="{SEARCH_ROUTE}"',
                           "latency_field": "latency_ms"},
    "latency-p95-answer": {"resource": "api",
                           "total": f'jsonPayload.event="http.request" AND jsonPayload.method="POST" AND jsonPayload.route={_ANSWER}',
                           "latency_field": "latency_ms"},
    "v3-queue-age": {"resource": "job", "gauge": 'jsonPayload.event="v3.status"', "value_field": "queue.age_p90_s"},
    "answer-rate": {"resource": "api", "total": 'jsonPayload.event="tutor.ledger.attempted"',
                    "bad": 'jsonPayload.event="tutor.ledger.attempted" AND jsonPayload.decision!="answer"'},
    "correct-abstention": {"resource": "api", "total": 'jsonPayload.event="tutor.ledger.attempted"',
                           "bad": None, "no_input": "labelled in-domain traffic (no input until it exists)"},
    "verification-completion": {"resource": "api", "total": 'jsonPayload.event="tutor.v2.run" AND jsonPayload.passed_v1=true',
                                "bad": 'jsonPayload.event="tutor.v2.run" AND jsonPayload.passed_v1=true AND jsonPayload.completed=false'},
    "citation-resolution": {"resource": "api", "total": 'jsonPayload.event="citations.delivered"',
                            "bad": 'jsonPayload.event="citations.unresolved_on_read"'},
    "provenance": {"resource": "api", "total": 'jsonPayload.event="tutor.ledger.appended" AND jsonPayload.delivery="legacy"',
                   "bad": 'jsonPayload.event="tutor.ledger.append_failed" AND jsonPayload.delivery="legacy"'},
    "panel-availability": {"resource": "api", "total": 'jsonPayload.event="tutor.v2.run" AND jsonPayload.panel_reached=true',
                           "bad": 'jsonPayload.event="tutor.v2.run" AND jsonPayload.panel_reached=true AND jsonPayload.panel_mode=("REDUCED-1" OR "ZERO")'},
    "privacy-incidents": {"incident_record": INCIDENT_INDEX},
}


class DefinitionError(ValueError):
    """A definition file cannot be read at all."""


# --------------------------------------------------------------------------------------------------- filters


def _registered_fields(kind: str, value: str | None) -> frozenset[str] | None:
    if kind == "event":
        return log_events.EVENTS.get(value)
    if kind == "event_type":
        return log_events.SECURITY_LINE_FIELDS if value is None or value in log_events.SECURITY_EVENT_TYPES else None
    return log_events.JOBS.get(value)


def _discriminators(filter_text: str) -> tuple[dict[str, list[str | None]], list[str]]:
    """The discriminator values a filter names, by kind (None stands for "any security event"), and its problems."""
    found: dict[str, list[str | None]] = {}
    problems: list[str] = []
    for path, operator, value in CLAUSE.findall(filter_text):
        if path not in DISCRIMINATORS:
            continue
        if operator == "=":
            values = QUOTED.findall(value)
            if not values:
                problems.append(f"jsonPayload.{path} must be compared with a quoted value")
            found.setdefault(path, []).extend(values)
        elif operator == ":" and value == "*" and path == "event_type":
            found.setdefault(path, []).append(None)
        else:
            problems.append(f"jsonPayload.{path}{operator}{value} does not select a registered {path}")
    return found, problems


def field_problems(kind: str, values: list[str | None], path: str) -> list[str]:
    """Whether one jsonPayload field path is registered for every discriminator value the filter names."""
    parts = path.split(".")
    top = parts[0]
    if top in log_events.DENYLIST:
        return [f"field {path} is on the log denylist (design E18)"]
    problems = []
    for value in values:
        allowed = _registered_fields(kind, value)
        if allowed is None:
            problems.append(f"{kind} {value!r} is not registered in app/core/log_events.py")
            continue
        if kind == "event_type" and top == "details":
            if len(parts) < 2:
                problems.append("details needs a key (details.<key>)")
                continue
            details = log_events.SECURITY_DETAIL_FIELDS | (log_events.SECURITY_EVENT_TYPES.get(value, frozenset()) if value else frozenset())
            if parts[1] in log_events.DENYLIST or parts[1] not in details:
                problems.append(f"details.{parts[1]} is not registered for event_type {value!r}")
        elif top not in allowed:
            problems.append(f"field {path} is not registered for {kind} {value!r}")
    return problems


def filter_problems(filter_text: str, *, fields: tuple[str, ...] = ()) -> list[str]:
    """Every rule one alerting or metric filter breaks (empty when it is clean). `fields` are the extra field paths the
    definition reads (a metric's value field and labels)."""
    if not isinstance(filter_text, str) or not filter_text.strip():
        return ["the filter is empty"]
    found, problems = _discriminators(filter_text)
    if SEVERITY_SELECTOR.search(filter_text) and not found:
        return ["selects severity>=ERROR without an event clause (search only, never an alert or metric)"]
    if "resource." in filter_text or "logName" in filter_text:
        problems.append("the filter names its own resource or log; the definition's resource supplies it")
    if not found:
        return problems + ["names no registered discriminator (jsonPayload.event, .event_type or .job)"]
    if len(found) > 1:
        return problems + [f"names more than one discriminator kind ({', '.join(sorted(found))})"]
    kind, values = next(iter(found.items()))
    referenced = [path for path, _, _ in CLAUSE.findall(filter_text) if path not in DISCRIMINATORS]
    stray = len(re.findall(r"jsonPayload\.", filter_text)) - len(CLAUSE.findall(filter_text))
    if stray:
        problems.append("a jsonPayload reference is not a comparison this lint reads")
    for value in values:
        if _registered_fields(kind, value) is None:
            problems.append(f"{kind} {value!r} is not registered in app/core/log_events.py")
    registered = [value for value in values if _registered_fields(kind, value) is not None]
    # A metric may label by its own discriminator (one series per registered event type, say).
    for path in [*referenced, *(path for path in fields if path != kind)]:
        problems += field_problems(kind, registered, path)
    return sorted(set(problems))


def full_filter(resource: str, filter_text: str) -> str:
    return f"{RESOURCES[resource]} AND {filter_text}"


# --------------------------------------------------------------------------------------------------- generation


def _fraction_text(value: Any) -> str:
    if isinstance(value, dict):
        return f"{value['numerator']}/{value['denominator']}"
    return str(value)


def objective_text(objective: dict[str, Any]) -> str:
    if objective["comparator"] == "report_only":
        return "report only"
    return f"{objective['comparator']} {_fraction_text(objective['target'])} {objective['unit']}"


def error_budget(entry) -> str | None:
    """The share of events an SLO row may miss: 1 - target for a share objective, 1/20 for a p95 bound; None when the
    package fixes no share (the row's objective is in another unit)."""
    objective = entry.objective
    if objective["unit"] == "share" and isinstance(objective["target"], dict):
        target = Fraction(objective["target"]["numerator"], objective["target"]["denominator"])
        return str(1 - target)
    if objective["unit"] == "ms" and entry.id.startswith("latency-p95-"):
        return "1/20"
    return None


def _burn_policies(package: ConfigPackage) -> dict[str, dict[str, Any]]:
    policies = {}
    for name in ("page", "ticket"):
        policy = package.operations.burn_policies[name]
        policies[name] = {"burn_rate": str(policy["burn_rate"]), "window_hours": policy["window_hours"],
                          "confirm_minutes": policy["confirm_minutes"], "severity": policy["severity"],
                          "notification": ROUTING[policy["severity"]]}
    return policies


def alert_share(policy: dict[str, Any], budget: str) -> Fraction:
    """The share of bad events above which a burn policy fires."""
    return Fraction(policy["burn_rate"]) * Fraction(budget)


def _row_burn_policies(package: ConfigPackage, budget: str | None, severity: str) -> dict[str, dict[str, Any]]:
    """The burn policies one row can use: the package's page and ticket policies whose threshold can be reached. When the
    page policy cannot, the row also alerts on a miss of its own objective (burn rate 1) with its own severity, over the
    ticket policy's window and confirm time, the longest the package names: with the ticket alone, a total failure would
    be less severe than a missed objective. This breach policy is a proposed deviation from PD-79 that waits for D-06."""
    policies = _burn_policies(package)
    if budget is None:
        return policies
    usable = {name: policy for name, policy in policies.items() if alert_share(policy, budget) <= GREATEST_ALERT_SHARE}
    if "page" not in usable:
        usable["breach"] = {**policies["ticket"], "burn_rate": "1", "severity": severity, "notification": ROUTING[severity]}
    return usable


def generate_slo_metrics(package: ConfigPackage) -> dict[str, Any]:
    metrics = []
    for entry in package.operations.slo:
        signal = SLO_SIGNALS.get(entry.id, {})
        if entry.source.get("kind") != "log" or not signal:
            continue
        base = {"slo": entry.id, "resource": signal["resource"], "source": f"package operations.slo {entry.id}"}
        if "gauge" in signal:
            metrics.append({**base, "id": f"slo-{entry.id}", "kind": "distribution", "filter": signal["gauge"],
                            "value_field": signal["value_field"], "labels": []})
            continue
        metrics.append({**base, "id": f"slo-{entry.id}-total", "kind": "counter", "filter": signal["total"], "labels": []})
        bad = signal.get("bad")
        if "latency_field" in signal:
            bad = f"{signal['total']} AND jsonPayload.{signal['latency_field']}>{entry.objective['target']}"
            metrics.append({**base, "id": f"slo-{entry.id}-latency", "kind": "distribution", "filter": signal["total"],
                            "value_field": signal["latency_field"], "labels": ["route"]})
        if bad is not None:
            metrics.append({**base, "id": f"slo-{entry.id}-bad", "kind": "counter", "filter": bad, "labels": []})
    return {"generated": "python scripts/monitoring_config.py --write (from the package's operations.slo; do not edit)",
            "package_version": package.package_version, "metrics": metrics}


def _slo_conditions(entry, package: ConfigPackage) -> list[dict[str, Any]]:
    signal = SLO_SIGNALS.get(entry.id, {})
    policy = entry.burn_policy
    if "incident_record" in signal:
        return [{"kind": "incident_record", "source": signal["incident_record"],
                 "note": "a declared privacy incident is a SEV-1 whatever the window (L2405, L2380-2381)"}]
    if "gauge" in signal:
        return [{"kind": "metric_threshold", "metric": f"slo-{entry.id}", "aggregation": "max", "comparator": ">",
                 "value": str(entry.objective["target"]), "duration_minutes": 0}]
    if policy == "any_miss":
        return [{"kind": "log_match", "resource": signal["resource"], "filter": signal["bad"]}]
    budget = error_budget(entry)
    policies = _row_burn_policies(package, budget, entry.severity)
    if "uptime" in signal:
        burn = {"kind": "uptime_burn_rate", "check": signal["uptime"], "error_budget": budget, "policies": policies}
    else:
        burn = {"kind": "burn_rate", "bad_metric": f"slo-{entry.id}-bad" if signal.get("bad") or "latency_field" in signal else None,
                "total_metric": f"slo-{entry.id}-total", "error_budget": budget, "policies": policies}
        if burn["bad_metric"] is None:
            burn["no_input"] = signal["no_input"]
        if burn["error_budget"] is None and burn["bad_metric"] is not None:
            burn["no_budget"] = f"the package's objective is {objective_text(entry.objective)}, not a share; the burn threshold needs a share under D-06"
    if policy == "report_first":
        return [{"kind": "report_first", "days": package.operations.report_first_days}, burn]
    return [burn]


def generate_slo_alerts(package: ConfigPackage) -> dict[str, Any]:
    alerts = []
    for entry in package.operations.slo:
        if entry.runbook is None:
            continue
        alerts.append({"id": entry.id, "title": f"SLO {entry.sli}", "origin": f"package operations.slo {entry.id} ({entry.record})",
                       "severity": entry.severity, "notification": ROUTING[entry.severity], "runbook": entry.runbook,
                       "conditions": _slo_conditions(entry, package)})
    return {"generated": "python scripts/monitoring_config.py --write (from the package's operations.slo; do not edit)",
            "package_version": package.package_version, "alerts": alerts}


def _cell(text: Any) -> str:
    return "" if text is None else str(text).replace("|", "\\|")


def _threshold_rows(package: ConfigPackage) -> list[str]:
    rows = []
    for entry in package.operations.slo:
        if entry.burn_policy not in ("burn_rate", "report_first"):
            continue
        budget = error_budget(entry)
        if budget is None:
            rows.append(f"| `{entry.id}` | none (D-06) | not known | not set | not set | not set |")
            continue
        policies = _row_burn_policies(package, budget, entry.severity)
        cells = [f"{alert_share(policies[name], budget)} ({policies[name]['severity']})" if name in policies else "not used"
                 for name in ("page", "ticket", "breach")]
        greatest = 1 / Fraction(budget) if Fraction(budget) else "no limit"
        rows.append(f"| `{entry.id}` | {budget} | {greatest} | " + " | ".join(cells) + " |")
    return rows


def breach_states(package: ConfigPackage) -> dict[str, str]:
    """What each burn row has for a missed objective, a row without an error budget included: "none" (no breach policy),
    "no input" (a breach policy that --plan cannot print yet), "disabled" (printed disabled) or "enabled"."""
    states = {}
    for entry in package.operations.slo:
        if entry.burn_policy not in ("burn_rate", "report_first"):
            continue
        budget = error_budget(entry)
        if budget is None or "breach" not in _row_burn_policies(package, budget, entry.severity):
            states[entry.id] = "none"
        elif SLO_SIGNALS[entry.id].get("no_input"):
            states[entry.id] = "no input"
        else:
            states[entry.id] = "disabled" if entry.burn_policy == "report_first" else "enabled"
    return states


def counts_uptime_checks(row: str) -> bool:
    """Whether the total of an SLO row counts the requests that the uptime checks cause on the API: its filter reads the
    http.request lines of GET requests and is not limited to named routes. The website check frontend-ready causes such
    requests too, because the website's /ready asks the API's /ready."""
    total = SLO_SIGNALS.get(row, {}).get("total") or ""
    return ('jsonPayload.event="http.request"' in total and 'jsonPayload.method="POST"' not in total
            and " AND jsonPayload.route=" not in total)


def _names(rows: list[str]) -> str:
    return ", ".join(f"`{row}`" for row in rows) or "none"


def render_slo_doc(package: ConfigPackage) -> str:
    """docs/operations/slo.md, generated from the package's operations.slo (the SLO catalogue)."""
    operations = package.operations
    entries = {entry.id: entry for entry in operations.slo}
    page, ticket = operations.burn_policies["page"], operations.burn_policies["ticket"]
    states = breach_states(package)
    in_state = {state: _names([row for row in states if states[row] == state]) for state in ("none", "no input", "disabled", "enabled")}
    with_breach = _names([row for row in states if states[row] != "none"])
    probed = _names([row for row in states if counts_uptime_checks(row)])
    single = _names([row for row in states if "page" in _row_burn_policies(package, error_budget(entries[row]), entries[row].severity)
                     and error_budget(entries[row]) is not None and "total" in SLO_SIGNALS[row]])
    lines = [
        "# Service level objectives (Phase 11, plan 13.7)",
        "",
        f"Generated by `python scripts/monitoring_config.py --write` from configuration package {package.package_version}"
        " (`operations.slo`); `python scripts/monitoring_config.py --check` fails when this file differs from the"
        " package. Edit the package, never this file.",
        "",
        "**Provisional.** Every row is provisional until D-06 (the Product Owner and the PI approve each change, plan"
        " L2718): the OPERATIONAL TARGET rows are the Product Owner's (L2394), the engineering-gate rows and the plan row"
        " (privacy incidents 0, L2405) keep the plan's value with a provisional window, and the report-only rows never"
        " alert. The SLOs bind only after D-06 and D-18"
        " are taken (exit P). A Table XVII id appears only as a paper value, never as a threshold (L2593-2597, L2718).",
        "",
        "**Not set up yet.** On 2026-12-23 the cloud project held no log-based metric, alert policy, uptime check or dashboard for"
        " these SLOs: each is a cloud write under D-05. The definitions are in `infra/monitoring/` and the runbooks in `infra/cloudrun/runbooks/`.",
        "",
        "## Burn policies",
        "",
        "| Policy | Burn rate | Window | Confirm | Severity | Notification |",
        "|---|---|---|---|---|---|",
        f"| page | {page['burn_rate']} | {page['window_hours']} h | {page['confirm_minutes']} min | {page['severity']} | {ROUTING[page['severity']]} |",
        f"| ticket | {ticket['burn_rate']} | {ticket['window_hours']} h | {ticket['confirm_minutes']} min | {ticket['severity']} | {ROUTING[ticket['severity']]} |",
        "",
        f"A report-first row is reported for its first {operations.report_first_days} days. After that, and after the D-06"
        " decisions below, it can alert. SEV-1 pages; SEV-2 is for one daily digest issue; SEV-3 is for a ticket (`docs/operations/incident-process.md`). The planned"
        " channels send e-mails only. The digest issue and the tickets are written by hand from them (`infra/monitoring/notification-channels.md`).",
        "",
        "## Alert thresholds",
        "",
        "A burn policy fires when the share of bad events in its window is above the burn rate times the error budget. The share"
        " is at most 1, so the greatest possible burn rate is 1 divided by the budget. A policy whose threshold is above"
        f" {GREATEST_ALERT_SHARE} of the events is not used for that row. A row that cannot use the page policy has a breach policy: it"
        f" alerts when the row misses its own objective (burn rate 1) over the ticket policy's window, {ticket['window_hours']} h, with"
        " the row's severity. With the ticket policy alone, a total failure would be less severe than a missed objective.",
        "",
        f"**The breach policy is a proposal that waits for D-06.** Rows: {with_breach}. PD-79 names only the page"
        " and ticket policies, so this is a proposed deviation from it (`docs/architecture/phase11-implementation-spec.md`, \"PD-79"
        " amendment (ALERT-01)\").",
        "",
        "**One event can be enough.** The package fixes no minimum number of events for these rows. With little traffic, one bad event"
        " can be above a threshold. The confirm time does not prevent this, because the event stays in the sum of the whole window."
        f" `scripts/monitoring_config.py --plan` therefore prints each page policy that counts log lines disabled: {single}. D-06 must fix"
        " a minimum first.",
        "",
        f"**The uptime checks change this for some rows.** The totals of these rows also count the requests that the three uptime checks cause on the"
        f" API (`/ready` and `/health`): {probed}. The check of the website counts too, because the website's `/ready` asks the API's `/ready`."
        " While one of the two `/ready` checks runs, one event is not enough for these rows. The opposite problem"
        " appears: the checks count as good requests, so a failure of every learner request can stay below the thresholds when there are"
        " few learners. `infra/monitoring/README.md` gives the numbers. A minimum under D-06 must count learner requests, not the checks.",
        "",
        f"**The cost of the disabled pages.** Until D-06, a full failure of one of the rows with a disabled page ({single}) opens at most a"
        " SEV-3 ticket from that row: no page and no digest entry. The `service-outage` alert pages only when a `/ready` check fails too.",
        "",
        "**No alert in the table below reads the objective's own window.** A breach policy is an early sign over a shorter window."
        f" For a missed objective, the rows of the table have these SEV-2 alerts (`{ROUTING['SEV-2']}`):",
        "",
        f"- no SEV-2 policy: {in_state['none']}",
        f"- a breach policy that cannot be created yet, because the row has no input: {in_state['no input']}",
        f"- a breach policy that `--plan` prints disabled: {in_state['disabled']}",
        f"- a breach policy that `--plan` prints enabled: {in_state['enabled']}",
        "",
        "`scripts/slo_report.py` can be run by hand. It reports per Cloud Run revision, over the lines and times given to it, and"
        " gives no total for the environment. It does not compute `frontend-ready-availability`, `correct-abstention` or"
        " `panel-availability`.",
        "",
        "| Id | Error budget | Greatest burn rate | Page above | Ticket above | Breach above |",
        "|---|---|---|---|---|---|",
        *_threshold_rows(package),
        "",
        "## Catalogue",
        "",
        "| Id | Class | SLI | Objective | Window | Counting rule | Source | Burn policy | Severity | Runbook | Paper value | Record |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for entry in operations.slo:
        window = entry.window
        window_text = f"rolling {window['days']} days, {window['scope']}" if window["kind"] == "rolling" else f"UTC month, {window['scope']}"
        source = entry.source
        source_text = source["kind"] if source.get("event") is None else f"{source['kind']}: {source['event']}" + (
            f".{source['field']}" if source.get("field") else "")
        runbook = f"`{entry.runbook}`" if entry.runbook else "none (report only)"
        lines.append("| " + " | ".join(_cell(value) for value in (
            f"`{entry.id}`", entry.slo_class, entry.sli, objective_text(entry.objective), window_text, entry.counting_rule,
            source_text, entry.burn_policy, entry.severity, runbook, entry.paper_value or "none", entry.record)) + " |")
    lines += ["", "## Plan sources", ""]
    lines += [f"- `{entry.id}`: {entry.plan_source}" + (f"; reuses `{entry.reuses}`" if entry.reuses else "") for entry in operations.slo]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------------- reading


def _read_json(root: Path, relative: str) -> Any:
    path = root / relative
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DefinitionError(f"{relative}: {type(exc).__name__}") from exc


def read_definitions(root: Path) -> dict[str, Any]:
    monitoring = root / "infra" / "monitoring"
    events_metrics = _read_json(root, "infra/monitoring/metrics/events.json")
    events_alerts = _read_json(root, "infra/monitoring/alerts/events.json")
    dashboards = []
    for path in sorted((monitoring / "dashboards").glob("*.json")):
        dashboards.append((path.relative_to(root).as_posix(), _read_json(root, path.relative_to(root).as_posix())))
    return {
        "event_metrics": events_metrics.get("metrics", []),
        "slo_metrics_file": _read_json(root, "infra/monitoring/metrics/slo.json"),
        "event_alerts": events_alerts.get("alerts", []),
        "search_only": events_alerts.get("search_only", []),
        "slo_alerts_file": _read_json(root, "infra/monitoring/alerts/slo.json"),
        "uptime": _read_json(root, "infra/monitoring/uptime/checks.json").get("checks", []),
        "dashboards": dashboards,
    }


def _table_rows(text: str, header: str) -> list[list[str]]:
    body = text.split(header, 1)
    if len(body) != 2:
        return []
    rows = []
    for line in body[1].splitlines()[1:]:
        if not line.startswith("|"):
            break
        if set(line.replace("|", "").strip()) <= {"-"}:
            continue
        rows.append([cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]])
    return rows


STOP_THE_LINE_HEADER = "| Trigger | Event or named source | Alert | Runbook | Severity |"


def stop_the_line_rows(root: Path) -> list[dict[str, str]]:
    text = (root / STOP_THE_LINE_DOC).read_text(encoding="utf-8")
    rows = []
    for cells in _table_rows(text, STOP_THE_LINE_HEADER):
        if len(cells) != 5:
            rows.append({"trigger": cells[0] if cells else "", "malformed": "yes"})
            continue
        rows.append({"trigger": cells[0], "source": cells[1], "alert": cells[2].strip("`"), "runbook": cells[3].strip("`"),
                     "severity": cells[4]})
    return rows


CHANNELS_HEADER = "| Channel | Receives | Kind |"


def channel_names(root: Path) -> list[str]:
    text = (root / CHANNELS_DOC).read_text(encoding="utf-8")
    return [cells[0].strip("`") for cells in _table_rows(text, CHANNELS_HEADER) if cells]


# --------------------------------------------------------------------------------------------------- check


def _package_attribute(package: ConfigPackage, dotted: str) -> Any:
    value: Any = package
    for part in dotted.split("."):
        value = getattr(value, part)
    return value


def _metric_problems(metric: dict[str, Any], where: str) -> list[str]:
    problems = []
    if not isinstance(metric.get("id"), str) or not SLUG.match(metric["id"]):
        problems.append(f"{where}: id must be a lower-case slug")
    if metric.get("kind") not in ("counter", "distribution"):
        problems.append(f"{where}: kind must be counter or distribution")
    if metric.get("resource") not in RESOURCES:
        problems.append(f"{where}: resource must be one of {', '.join(RESOURCES)} (the frontend filters are search only)")
    if metric.get("kind") == "distribution" and not metric.get("value_field"):
        problems.append(f"{where}: a distribution metric names its value_field")
    extra = tuple(([metric["value_field"]] if metric.get("value_field") else []) + list(metric.get("labels") or []))
    problems += [f"{where}: {problem}" for problem in filter_problems(metric.get("filter"), fields=extra)]
    return problems


def _runbook_problems(root: Path, alert: dict[str, Any], where: str, severity: str | None) -> list[str]:
    runbook = alert.get("runbook")
    expected = f"{RUNBOOK_DIR}/{alert.get('id')}.md"
    if runbook != expected:
        return [f"{where}: runbook must be {expected}"]
    path = root / runbook
    if not path.is_file():
        return [f"{where}: runbook {runbook} does not exist"]
    text = path.read_text(encoding="utf-8")
    problems = []
    first = text.splitlines()[0] if text else ""
    if first != f"# Runbook: {alert['id']}":
        problems.append(f"{runbook}: the first line must be '# Runbook: {alert['id']}'")
    for section in RUNBOOK_SECTIONS:
        if not re.search(rf"^{re.escape(section)}$", text, flags=re.MULTILINE):
            problems.append(f"{runbook}: missing section '{section}'")
    severity_section = text.split("\n## Severity\n", 1)[-1].split("\n## ", 1)[0]
    if severity is not None and severity not in severity_section:
        problems.append(f"{runbook}: the Severity section must name {severity}")
    if "](../deployment.md" not in text:
        problems.append(f"{runbook}: must cross-link deployment.md")
    return problems


def _burn_threshold_problems(condition: dict[str, Any], where: str, package: ConfigPackage, severity: str | None) -> list[str]:
    """The burn policies are the package's own, and each can fire for a share of bad events that can happen. Without a
    valid severity (None, a problem of its own) the breach policy, which takes the row's severity, is not compared."""
    budget = condition.get("error_budget")
    try:
        expected = _row_burn_policies(package, budget, severity or "SEV-2")
    except (ValueError, ZeroDivisionError, TypeError):
        return [f"{where}: error_budget must be a number"]
    problems = []
    policies = condition.get("policies")
    compared = policies
    if severity is None and isinstance(policies, dict):
        expected, compared = ({name: policy for name, policy in found.items() if name != "breach"} for found in (expected, policies))
    if compared != expected:
        problems.append(f"{where}: the burn policies must equal the package's page and ticket policies and their routing")
    if budget is None or not isinstance(policies, dict):
        return problems
    for name, policy in policies.items():
        try:
            share = alert_share(policy, budget)
        except (KeyError, ValueError, ZeroDivisionError, TypeError):
            problems.append(f"{where}: the {name} policy needs a burn rate")
            continue
        if share > GREATEST_ALERT_SHARE:
            problems.append(f"{where}: the {name} policy cannot fire: it needs a bad share above {share}, and the lint allows"
                            f" at most {GREATEST_ALERT_SHARE}")
    return problems


def _two_resource_problems(names: list[str | None], where: str, metrics: dict[str, str]) -> list[str]:
    """A threshold filter names one resource type; whether it may name two is not confirmed (infra/monitoring/README.md)."""
    return [f"{where}: metric {name!r} has two resource types; a threshold needs a metric with one"
            for name in names if metrics.get(name) == "any"]


def _aligner(condition: dict[str, Any]) -> str:
    """How a metric_threshold reads its metric. A log-based distribution has no maximum to align to, so "max" reads its
    99th percentile. That is not the maximum: with many readings in one window it can miss a single high one
    (infra/monitoring/README.md)."""
    return "ALIGN_PERCENTILE_95" if condition.get("aggregation") == "p95" else "ALIGN_PERCENTILE_99"


def _condition_problems(condition: dict[str, Any], where: str, *, severity: str | None, metrics: dict[str, str], kinds: dict[str, str],
                        checks: set[str], package: ConfigPackage, root: Path) -> list[str]:
    kind = condition.get("kind")
    if kind not in CONDITION_KINDS:
        return [f"{where}: condition kind must be one of {', '.join(CONDITION_KINDS)}"]
    problems = []
    if kind == "log_match":
        if condition.get("resource") not in RESOURCES:
            problems.append(f"{where}: resource must be one of {', '.join(RESOURCES)}")
        problems += [f"{where}: {problem}" for problem in filter_problems(condition.get("filter"))]
    elif kind in ("metric_threshold", "metric_ratio_threshold"):
        names = [condition.get("metric")] if kind == "metric_threshold" else [condition.get("numerator"), condition.get("denominator")]
        problems += [f"{where}: metric {name!r} is not defined" for name in names if name not in metrics]
        problems += _two_resource_problems(names, where, metrics)
        if kind == "metric_threshold" and _aligner(condition).startswith("ALIGN_PERCENTILE_"):
            problems += [f"{where}: metric {name!r} is a {kinds[name]}; a percentile threshold needs a distribution metric"
                         for name in names if name in metrics and kinds[name] != "distribution"]
        if condition.get("comparator") not in (">", "<", ">=", "<="):
            problems.append(f"{where}: comparator must be >, <, >= or <=")
        try:
            Fraction(str(condition.get("value")))
        except (ValueError, ZeroDivisionError):
            problems.append(f"{where}: value must be a number")
        if condition.get("package_value"):
            try:
                expected = str(_package_attribute(package, condition["package_value"]))
            except AttributeError:
                problems.append(f"{where}: package_value {condition['package_value']} does not exist")
            else:
                if str(condition.get("value")) != expected:
                    problems.append(f"{where}: value {condition.get('value')} differs from the package's {condition['package_value']} ({expected})")
    elif kind in ("burn_rate", "uptime_burn_rate"):
        if kind == "burn_rate":
            for key in ("bad_metric", "total_metric"):
                if condition.get(key) is not None and condition[key] not in metrics:
                    problems.append(f"{where}: {key} {condition[key]!r} is not defined")
            problems += _two_resource_problems([condition.get("bad_metric"), condition.get("total_metric")], where, metrics)
            if condition.get("bad_metric") is None and not condition.get("no_input"):
                problems.append(f"{where}: a burn rate with no bad metric says why (no_input)")
        elif condition.get("check") not in checks:
            problems.append(f"{where}: uptime check {condition.get('check')!r} is not defined")
        if condition.get("error_budget") is None and not (condition.get("no_budget") or condition.get("no_input")):
            problems.append(f"{where}: a burn rate with no error budget says why (no_budget)")
        problems += _burn_threshold_problems(condition, where, package, severity)
    elif kind == "uptime_failure":
        if condition.get("check") not in checks:
            problems.append(f"{where}: uptime check {condition.get('check')!r} is not defined")
        if not isinstance(condition.get("duration_minutes"), int) or condition["duration_minutes"] < 1:
            problems.append(f"{where}: duration_minutes must be a positive integer")
    elif kind == "report_first":
        if condition.get("days") != package.operations.report_first_days:
            problems.append(f"{where}: report_first days must be the package's {package.operations.report_first_days}")
    elif kind == "incident_record":
        if condition.get("source") != INCIDENT_INDEX or not (root / INCIDENT_INDEX).is_file():
            problems.append(f"{where}: an incident-record condition reads {INCIDENT_INDEX}, which must exist")
    elif kind == "external":
        if not (isinstance(condition.get("source"), str) and condition["source"].strip()):
            problems.append(f"{where}: an external condition names its source")
    return problems


def _alert_problems(alert: dict[str, Any], where: str, **context) -> list[str]:
    problems = []
    if not isinstance(alert.get("id"), str) or not SLUG.match(alert["id"]):
        return [f"{where}: id must be a lower-case slug"]
    where = f"alert {alert['id']}"
    severity = alert.get("severity")
    if not isinstance(severity, str) or severity not in ROUTING:
        severity = None  # the rules below that need a severity are skipped
        problems.append(f"{where}: severity must be SEV-1, SEV-2 or SEV-3")
    elif alert.get("notification") != ROUTING[severity]:
        problems.append(f"{where}: a {severity} alert notifies {ROUTING[severity]}")
    if alert.get("notification") not in context["channels"]:
        problems.append(f"{where}: notification {alert.get('notification')!r} is not in {CHANNELS_DOC}")
    conditions = alert.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        problems.append(f"{where}: needs at least one condition")
        conditions = []
    for index, condition in enumerate(conditions):
        problems += _condition_problems(condition, f"{where} condition {index + 1}", severity=severity, metrics=context["metrics"],
                                        kinds=context["kinds"], checks=context["checks"], package=context["package"], root=context["root"])
    problems += _runbook_problems(context["root"], alert, where, severity)
    return problems


def check(root: Path, package: ConfigPackage) -> list[str]:
    """Every problem with the monitoring definitions under `root` (empty when they are clean)."""
    if package.operations is None:
        return ["the package has no operations block (package v9 or later)"]
    try:
        definitions = read_definitions(root)
    except DefinitionError as exc:
        return [str(exc)]
    problems: list[str] = []
    slo_metrics_file, slo_alerts_file = definitions["slo_metrics_file"], definitions["slo_alerts_file"]
    if slo_metrics_file != generate_slo_metrics(package):
        problems.append("infra/monitoring/metrics/slo.json differs from the package (run --write)")
    if slo_alerts_file != generate_slo_alerts(package):
        problems.append("infra/monitoring/alerts/slo.json differs from the package (run --write)")
    doc = root / SLO_DOC
    if not doc.is_file() or doc.read_text(encoding="utf-8").replace("\r\n", "\n") != render_slo_doc(package):
        problems.append(f"{SLO_DOC} differs from the package's SLO catalogue (run --write)")

    metrics = list(definitions["event_metrics"]) + list(slo_metrics_file.get("metrics", []))
    metric_ids = [metric.get("id") for metric in metrics]
    problems += [f"metric {name} is defined twice" for name in sorted({m for m in metric_ids if metric_ids.count(m) > 1})]
    for index, metric in enumerate(metrics):
        problems += _metric_problems(metric, f"metric {metric.get('id', index)}")
    checks = definitions["uptime"]
    for check_ in checks:
        if not SLUG.match(str(check_.get("id"))) or not check_.get("host") or not str(check_.get("path", "")).startswith("/"):
            problems.append(f"uptime check {check_.get('id')}: needs an id, a host and a path")
    check_ids = {check_.get("id") for check_ in checks}

    try:
        channels = channel_names(root)
    except OSError:
        channels = []
        problems.append(f"{CHANNELS_DOC} does not exist")
    if sorted(channels) != sorted(ROUTING.values()):
        problems.append(f"{CHANNELS_DOC} must name exactly the channels {', '.join(sorted(ROUTING.values()))}")

    alerts = list(definitions["event_alerts"]) + list(slo_alerts_file.get("alerts", []))
    alert_ids = [alert.get("id") for alert in alerts]
    problems += [f"alert {name} is defined twice" for name in sorted({a for a in alert_ids if alert_ids.count(a) > 1})]
    context = {"metrics": {metric.get("id"): metric.get("resource") for metric in metrics},
               "kinds": {metric.get("id"): metric.get("kind") for metric in metrics}, "checks": check_ids, "package": package, "root": root, "channels": channels}
    for index, alert in enumerate(alerts):
        problems += _alert_problems(alert, f"alert {index + 1}", **context)

    # Every runbook has an alert, and every alert a runbook (above).
    runbooks = {path.relative_to(root).as_posix() for path in (root / RUNBOOK_DIR).glob("*.md")} if (root / RUNBOOK_DIR).is_dir() else set()
    paired = {alert.get("runbook") for alert in alerts}
    problems += [f"runbook {path} has no alert" for path in sorted(runbooks - paired)]

    # The package's SLO rows: one alert per row that names a runbook; a report-only row has none.
    by_id = {alert.get("id"): alert for alert in alerts}
    for entry in package.operations.slo:
        alert = by_id.get(entry.id)
        if entry.runbook is None:
            if alert is not None:
                problems.append(f"SLO row {entry.id} is report only and has no alert")
        elif alert is None or alert.get("severity") != entry.severity or alert.get("runbook") != entry.runbook:
            problems.append(f"SLO row {entry.id} needs an alert with its severity {entry.severity} and runbook {entry.runbook}")

    for index, search in enumerate(definitions["search_only"]):
        if search.get("resource") != "frontend" or not search.get("filter") or "search only" not in str(search.get("note", "")):
            problems.append(f"search_only {index + 1}: a frontend diagnostic filter, marked search only")
        if any(metric.get("filter") == search.get("filter") for metric in metrics):
            problems.append(f"search_only {index + 1}: a search-only filter is never a metric")

    for path, dashboard in definitions["dashboards"]:
        for tile in dashboard.get("tiles", []):
            missing = [name for name in tile.get("metrics", []) if name not in context["metrics"]]
            if not tile.get("metrics") or missing:
                problems.append(f"{path}: tile {tile.get('title')!r} names metrics that are not defined ({', '.join(missing) or 'none'})")

    problems += stop_the_line_problems(root, by_id)
    return problems


def stop_the_line_problems(root: Path, alerts: dict[str, dict[str, Any]]) -> list[str]:
    """The stop-the-line table: every plan L2380-2381 trigger has one row with SEV-1, an event or a named source, a
    SEV-1 alert and that alert's runbook."""
    try:
        rows = stop_the_line_rows(root)
    except OSError:
        return [f"{STOP_THE_LINE_DOC} does not exist"]
    problems = []
    triggers = [row["trigger"] for row in rows]
    for trigger in STOP_THE_LINE:
        if triggers.count(trigger) != 1:
            problems.append(f"{STOP_THE_LINE_DOC}: the trigger '{trigger}' needs exactly one row")
    for row in rows:
        where = f"{STOP_THE_LINE_DOC} row '{row['trigger']}'"
        if "malformed" in row:
            problems.append(f"{where}: needs five cells")
            continue
        if row["severity"] != "SEV-1":
            problems.append(f"{where}: severity must be SEV-1")
        if not row["source"]:
            problems.append(f"{where}: names its event or a named source")
        alert = alerts.get(row["alert"])
        if alert is None:
            problems.append(f"{where}: alert {row['alert']!r} is not defined")
            continue
        if alert.get("severity") != "SEV-1":
            problems.append(f"{where}: alert {row['alert']} must be SEV-1")
        if row["runbook"] != alert.get("runbook") or not (root / row["runbook"]).is_file():
            problems.append(f"{where}: runbook must be the alert's existing runbook {alert.get('runbook')}")
        runtime = any(condition.get("kind") not in ("external", "incident_record") for condition in alert.get("conditions", []))
        if not runtime and not row["source"].startswith("Named source:"):
            problems.append(f"{where}: a trigger with no runtime event says 'Named source:'")
    return problems


# --------------------------------------------------------------------------------------------------- plan


def _shell_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def _log_metric_body(metric: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {"name": metric["id"], "description": metric.get("source", ""),
                            "filter": full_filter(metric["resource"], metric["filter"])}
    labels = metric.get("labels") or []
    if labels:
        body["labelExtractors"] = {label.replace(".", "_"): f"EXTRACT(jsonPayload.{label})" for label in labels}
    if metric["kind"] == "distribution":
        body["valueExtractor"] = f"EXTRACT(jsonPayload.{metric['value_field']})"
        body["metricDescriptor"] = {"metricKind": "DELTA", "valueType": "DISTRIBUTION"}
        body["bucketOptions"] = {"exponentialBuckets": {"numFiniteBuckets": 64, "growthFactor": 1.4, "scale": 1}}
    return body


def _metric_type(name: str) -> str:
    return f'metric.type="logging.googleapis.com/user/{name}"'


def _metric_filter(name: str, metrics: dict[str, str]) -> str:
    """A log-based metric's filter for a threshold, with the one resource type its lines come from."""
    resource = {"api": "cloud_run_revision", "job": "cloud_run_job"}.get(metrics[name])
    if resource is None:
        raise DefinitionError(f"metric {name} has two resource types; a threshold needs a metric with one")
    return f'resource.type="{resource}" AND {_metric_type(name)}'


def _policy_conditions(condition: dict[str, Any], title: str, severity: str, metrics: dict[str, str]) -> list[tuple[str, str, dict[str, Any]]]:
    """The platform conditions of one definition, each as (burn policy name or "", severity, condition body)."""
    kind = condition["kind"]
    if kind == "log_match":
        return [("", severity, {"displayName": title, "conditionMatchedLog": {"filter": full_filter(condition["resource"], condition["filter"])}})]
    if kind == "metric_threshold":
        return [("", severity, {"displayName": title, "conditionThreshold": {
            "filter": _metric_filter(condition["metric"], metrics), "comparison": "COMPARISON_GT" if ">" in condition["comparator"] else "COMPARISON_LT",
            "thresholdValue": float(Fraction(str(condition["value"]))), "duration": f"{condition.get('duration_minutes', 0) * 60}s",
            "aggregations": [{"alignmentPeriod": "300s", "perSeriesAligner": _aligner(condition)}]}})]
    if kind == "burn_rate" and condition.get("bad_metric") and condition.get("error_budget"):
        out = []
        for name, policy in condition["policies"].items():
            # Summed over all revisions: the package counts each SLO per environment.
            aggregation = {"alignmentPeriod": f"{policy['window_hours'] * 3600}s", "perSeriesAligner": "ALIGN_SUM", "crossSeriesReducer": "REDUCE_SUM"}
            out.append((name, policy["severity"], {"displayName": f"{title}: {name} burn ({policy['severity']}, {policy['notification']})", "conditionThreshold": {
                "filter": _metric_filter(condition["bad_metric"], metrics), "denominatorFilter": _metric_filter(condition["total_metric"], metrics),
                "comparison": "COMPARISON_GT", "thresholdValue": float(alert_share(policy, condition["error_budget"])),
                "duration": f"{policy['confirm_minutes'] * 60}s",
                "aggregations": [aggregation], "denominatorAggregations": [dict(aggregation)]}}))
        return out
    if kind in ("uptime_failure", "uptime_burn_rate"):
        # An uptime burn is approximated by failing checks for the page policy's confirm time, so only the page is built.
        if kind == "uptime_burn_rate" and "page" not in condition["policies"]:
            return []
        page = condition["policies"]["page"] if kind == "uptime_burn_rate" else None
        minutes = page["confirm_minutes"] if page else condition["duration_minutes"]
        return [("page" if page else "", page["severity"] if page else severity, {"displayName": title, "conditionThreshold": {
            "filter": 'resource.type="uptime_url" AND metric.type="monitoring.googleapis.com/uptime_check/check_passed"'
                      f' AND metric.labels.check_id="CHECK_ID_OF_{condition["check"]}"',
            "comparison": "COMPARISON_GT", "thresholdValue": 1, "duration": f"{minutes * 60}s",
            "aggregations": [{"alignmentPeriod": "60s", "perSeriesAligner": "ALIGN_NEXT_OLDER", "crossSeriesReducer": "REDUCE_COUNT_FALSE"}]}})]
    # report_first, incident_record, external, a burn rate with no input and a ratio (RATIO_NOTE): no platform condition
    return []


def _pages_on_one_event(name: str, severity: str, conditions: list[dict[str, Any]]) -> bool:
    """Whether a policy is a burn policy that pages on a share of counted events. No minimum number of events is decided
    (D-06), so one bad event can meet it at low traffic. An uptime burn reads minutes of failing probes, not a share."""
    return bool(name) and severity == "SEV-1" and any("denominatorFilter" in body.get("conditionThreshold", {}) for body in conditions)


def _alert_policies(alert: dict[str, Any], metrics: dict[str, str]) -> list[tuple[str, dict[str, Any]]]:
    """The policies of one alert, as (file name, body). A policy has one severity and notifies all its channels for each
    of its conditions, so each severity of an alert gets its own policy; a log-match condition stands alone in its policy
    and has a notification rate limit. A report-first policy and a page that one event can cause are disabled."""
    groups: list[tuple[str, str, list[dict[str, Any]]]] = []
    for condition in alert["conditions"]:
        for name, severity, body in _policy_conditions(condition, alert["title"], alert["severity"], metrics):
            same = next((group for group in groups if group[:2] == (name, severity) and "conditionMatchedLog" not in group[2][0]), None)
            if same is None or "conditionMatchedLog" in body:
                groups.append((name, severity, [body]))
            else:
                same[2].append(body)
    report_first = any(condition["kind"] == "report_first" for condition in alert["conditions"])
    policies = []
    plain = 0
    for name, severity, conditions in groups:
        if name:
            suffix = f"-{name}"
        else:
            plain += 1
            suffix = f"-{plain}" if plain > 1 else ""
        body: dict[str, Any] = {"displayName": f"{alert['id']}{suffix}: {alert['title']}", "combiner": "OR", "severity": POLICY_SEVERITY[severity],
                                "conditions": conditions, "notificationChannels": [f"CHANNEL_ID_OF_{ROUTING[severity]}"],
                                "documentation": {"content": f"{severity}. Runbook: {alert['runbook']}", "mimeType": "text/markdown"}}
        if "conditionMatchedLog" in conditions[0]:
            body["alertStrategy"] = {"notificationRateLimit": {"period": NOTIFICATION_RATE_LIMIT[severity]}}
        if report_first or _pages_on_one_event(name, severity, conditions):
            body["enabled"] = False
        policies.append((f"{alert['id']}{suffix}", body))
    return policies


def plan_lines(root: Path, package: ConfigPackage) -> list[str]:
    """The gcloud commands that would create the channels, metrics, uptime checks and alert policies, as text. The
    dashboards and the GitHub issues have no command. Nothing here runs."""
    definitions = read_definitions(root)
    out = ["# PLAN ONLY. Nothing below has run. Every command is a cloud write that needs the Platform Owner's approval",
           "# under D-05; run none of them without it. INFERRED: the gcloud flag shapes (check each with --help first).",
           f"# Project {PROJECT}. Definitions: infra/monitoring/ (python scripts/monitoring_config.py --check).",
           "# Not in this plan: a dashboard, the daily digest issue and the ticket issues. The three channels are e-mail channels;",
           "# somebody writes the issues by hand from the e-mails until a separate step exists (infra/monitoring/notification-channels.md)."]
    out.append("\n# Notification channels (names only; the Platform Owner chooses each address).")
    for name in sorted(ROUTING.values()):
        out += ["# cloud write, D-05 approval",
                f"gcloud beta monitoring channels create --project {PROJECT} --display-name={name} --type=email "
                f"--channel-labels=email_address=CHOSEN_BY_THE_PLATFORM_OWNER"]
    out.append("\n# Log-based metrics.")
    for metric in list(definitions["event_metrics"]) + list(definitions["slo_metrics_file"]["metrics"]):
        body = _log_metric_body(metric)
        out += ["# cloud write, D-05 approval",
                f"cat > {metric['id']}.logmetric.json <<'JSON'", json.dumps(body, indent=2), "JSON",
                f"gcloud logging metrics create {metric['id']} --project {PROJECT} --config-from-file={metric['id']}.logmetric.json"]
    out.append("\n# Uptime checks.")
    for check_ in definitions["uptime"]:
        matcher = f" --matcher-content={_shell_quote(check_['content_match'])} --matcher-type=contains-string" if check_.get("content_match") else ""
        out += ["# cloud write, D-05 approval",
                f"gcloud monitoring uptime create {check_['id']} --project {PROJECT} --resource-type=uptime-url "
                f"--resource-labels=host={check_['host']},project_id={PROJECT} --path={check_['path']} --protocol=https "
                f"--period={check_.get('period_minutes', 1)} --timeout={check_.get('timeout_s', 10)}{matcher}"]
    out.append("\n# Alert policies: one for each severity of an alert and for each log-match condition. CHANNEL_ID_OF_ and\n"
               "# CHECK_ID_OF_ stand for the identifiers the platform gives when the channel or check is created.")
    metrics = {metric["id"]: metric["resource"] for metric in list(definitions["event_metrics"]) + list(definitions["slo_metrics_file"]["metrics"])}
    for alert in list(definitions["event_alerts"]) + list(definitions["slo_alerts_file"]["alerts"]):
        policies = _alert_policies(alert, metrics)
        probed = counts_uptime_checks(alert["id"])
        if probed:
            out.append(f"# {alert['id']}: its total also counts the requests that the three uptime checks cause on the API, as good requests"
                       " (frontend-ready causes them through the website). While they run,"
                       " a failure of every learner request can stay below both thresholds when there are few learners"
                       " (infra/monitoring/README.md).")
        for condition in alert["conditions"]:
            if condition["kind"] == "report_first" and policies:
                out.append(f"# {alert['id']}: report first. Its policy is printed disabled. Enable it only after both:"
                           f" {condition['days']} days of reporting, and the D-06 decision on this policy and on a minimum number of events"
                           " (one bad event can meet its threshold when there are few events).")
            elif not _policy_conditions(condition, alert["title"], alert["severity"], metrics):
                out.append(f"# {alert['id']}: its {condition['kind']} condition has no platform condition "
                           f"({condition.get('source') or condition.get('no_input') or condition.get('no_budget') or (RATIO_NOTE if condition['kind'] == 'metric_ratio_threshold' else 'reported, not alerted')}).")
            elif condition["kind"] == "uptime_burn_rate" and "ticket" in condition["policies"]:
                out.append(f"# {alert['id']}: its ticket burn has no platform condition (only the page burn is approximated, by failing checks).")
        for name, body in policies:
            if name == f"{alert['id']}-breach":
                out.append(f"# {alert['id']}: its breach policy is a proposed deviation from PD-79 that waits for D-06.")
            if name == f"{alert['id']}-page" and body.get("enabled") is False:
                out.append(f"# {alert['id']}: its page policy is printed disabled. "
                           + ("While neither /ready check (api-ready, frontend-ready) runs, one" if probed else "One")
                           + " bad event can meet its threshold when there are few events, and the confirm time does not prevent this."
                           " Do not enable it before D-06 fixes a minimum number of learner requests and this script adds it to the policy."
                           " Until then a full failure opens at most a SEV-3 ticket from this row.")
            out += ["# cloud write, D-05 approval", f"cat > {name}.policy.json <<'JSON'", json.dumps(body, indent=2), "JSON",
                    f"gcloud alpha monitoring policies create --project {PROJECT} --policy-from-file={name}.policy.json"]
    return out


# --------------------------------------------------------------------------------------------------- CLI


def write_generated(root: Path, package: ConfigPackage) -> list[str]:
    written = []
    for relative, content in (("infra/monitoring/metrics/slo.json", json.dumps(generate_slo_metrics(package), indent=2) + "\n"),
                              ("infra/monitoring/alerts/slo.json", json.dumps(generate_slo_alerts(package), indent=2) + "\n"),
                              (SLO_DOC, render_slo_doc(package))):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(relative)
    return written


def main(argv: list[str] | None = None, *, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--plan", action="store_true")
    parser.add_argument("--package", type=Path, default=DEFAULT_PACKAGE_PATH)
    args = parser.parse_args(argv)
    try:
        package = load_config_package(args.package, governed=True)
    except (ConfigPackageError, OSError) as exc:
        print(f"monitoring_config: the package cannot be read: {exc}", file=sys.stderr)
        return 2
    if package.operations is None:
        print("monitoring_config: the package has no operations block (package v9 or later)", file=sys.stderr)
        return 2
    if args.write:
        for relative in write_generated(root, package):
            print(f"wrote {relative}")
        return 0
    if args.plan:
        try:
            print("\n".join(plan_lines(root, package)))
        except DefinitionError as exc:
            print(f"monitoring_config: {exc}", file=sys.stderr)
            return 2
        return 0
    problems = check(root, package)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print("monitoring_config: the monitoring definitions pass every rule")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
