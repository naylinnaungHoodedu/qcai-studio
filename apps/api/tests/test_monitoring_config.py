"""scripts/monitoring_config.py: monitoring as code (Phase 11 design E19; build plan C11; plan Phase 11 I and F, 13.8;
AC-11-8 "the alert definitions are linted"; exit P "SLOs, runbooks, RACI filed").

The committed definitions under infra/monitoring/ pass --check, and each rule is shown to fail on a planted copy in
tmp_path: an unregistered field, event or security detail and a denylisted field; a missing or incomplete runbook and
a runbook with no alert; a bare severity>=ERROR filter; generated files or docs/operations/slo.md that differ from the
package; a stop-the-line trigger without its row, a row that is not SEV-1, an alert that is not SEV-1, a missing or
different runbook and a missing "Named source:"; a condition value that differs from the package value it copies, burn
policies that differ from the package's and an undefined metric; a runbook Severity section that names another
severity; an SLO row without its alert; a search-only filter used as a metric; a dashboard tile with an undefined
metric; a missing or invalid severity, on a row with a breach policy too; an SLO burn threshold that no share of bad
events can reach; a percentile threshold on a counter. The printed plan equals what the definitions ask for: each file
body key for key, each create command character for character, each exactly once, and no other line but comments. --plan
prints the gcloud commands and runs none: the module imports no process API, and a run with every process API replaced
by a recorder records no call.

Nothing here writes into the checkout or creates anything in the cloud.
"""

from __future__ import annotations

import ast
import dataclasses
from fractions import Fraction
import importlib.util
from itertools import takewhile
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from app.core import log_events
from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "monitoring_config.py"
# Plan L2380-2381, the stop-the-line triggers, as the plan lists them.
STOP_THE_LINE_TRIGGERS = ("delivered V1 hard failure", "unresolvable citation", "learner state in an evidential prompt",
                          "licensed text or secret in logs", "privacy incident", "governance override", "red main")


def _load():
    spec = importlib.util.spec_from_file_location("monitoring_config", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MC = _load()


@pytest.fixture(scope="module")
def package():
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def _copy(tmp_path: Path) -> Path:
    """The monitoring definitions, runbooks and operations docs, copied under tmp_path at their repository paths."""
    root = tmp_path / "repo"
    for relative in ("infra/monitoring", "infra/cloudrun/runbooks", "docs/operations"):
        shutil.copytree(REPO_ROOT / relative, root / relative)
    return root


def _edit_json(root: Path, relative: str, change) -> None:
    path = root / relative
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _all_filters(root: Path = REPO_ROOT) -> list[tuple[str, str]]:
    definitions = MC.read_definitions(root)
    found = [(f"metric {metric['id']}", metric["filter"]) for metric in definitions["event_metrics"] + definitions["slo_metrics_file"]["metrics"]]
    for alert in definitions["event_alerts"] + definitions["slo_alerts_file"]["alerts"]:
        found += [(f"alert {alert['id']}", condition["filter"]) for condition in alert["conditions"] if condition["kind"] == "log_match"]
    return found


def test_the_committed_definitions_pass_the_check_as_ci_runs_it(package):
    assert MC.check(REPO_ROOT, package) == []
    done = subprocess.run([sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, cwd=REPO_ROOT)
    assert done.returncode == 0, done.stdout + done.stderr
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "      - run: python scripts/monitoring_config.py --check\n" in ci


def test_check_rejects_an_unregistered_field(package, tmp_path):
    for where, filter_text in _all_filters():
        assert MC.filter_problems(filter_text) == [], where
    cases = {
        'jsonPayload.event="http.request" AND jsonPayload.path="/lessons"': "field path is not registered for event 'http.request'",
        'jsonPayload.event="no.such.event"': "event 'no.such.event' is not registered",
        'jsonPayload.event_type="config.override" AND jsonPayload.details.no_such_override:*': "details.no_such_override is not registered",
        'jsonPayload.job="retention" AND jsonPayload.rows>0': "field rows is not registered for job 'retention'",
        'jsonPayload.event="retrieval.decision" AND jsonPayload.query="x"': "field query is on the log denylist",
        'jsonPayload.status>=500': "names no registered discriminator",
        'jsonPayload.event="http.request" AND jsonPayload.job="retention"': "more than one discriminator kind",
        'resource.type="cloud_run_job" AND jsonPayload.job="retention"': "names its own resource",
    }
    for filter_text, expected in cases.items():
        problems = MC.filter_problems(filter_text)
        assert any(expected in problem for problem in problems), (filter_text, problems)
    # A metric's value field and labels are checked too.
    assert MC.filter_problems('jsonPayload.event="http.request"', fields=("latency_ms", "route")) == []
    assert MC.filter_problems('jsonPayload.event="http.request"', fields=("user_agent",)) != []
    # Planted into a copy, the check fails on it.
    root = _copy(tmp_path)
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: data["alerts"][0]["conditions"].append(
        {"kind": "log_match", "resource": "api", "filter": 'jsonPayload.event="http.request" AND jsonPayload.path="/x"'}))
    assert any("field path is not registered" in problem for problem in MC.check(root, package))
    root = _copy(tmp_path / "metric")
    _edit_json(root, "infra/monitoring/metrics/events.json", lambda data: data["metrics"][0]["labels"].append("subject"))
    assert any("denylist" in problem for problem in MC.check(root, package))


def test_check_rejects_a_missing_runbook(package, tmp_path):
    root = _copy(tmp_path)
    (root / "infra/cloudrun/runbooks/gateway-spend-cap.md").unlink()
    assert "alert gateway-spend-cap: runbook infra/cloudrun/runbooks/gateway-spend-cap.md does not exist" in MC.check(root, package)
    root = _copy(tmp_path / "sections")
    path = root / "infra/cloudrun/runbooks/red-main.md"
    path.write_text(path.read_text(encoding="utf-8").replace("## Verify", "## Check"), encoding="utf-8")
    assert "infra/cloudrun/runbooks/red-main.md: missing section '## Verify'" in MC.check(root, package)
    root = _copy(tmp_path / "link")
    path = root / "infra/cloudrun/runbooks/red-main.md"
    path.write_text(path.read_text(encoding="utf-8").replace("](../deployment.md)", ""), encoding="utf-8")
    assert "infra/cloudrun/runbooks/red-main.md: must cross-link deployment.md" in MC.check(root, package)
    root = _copy(tmp_path / "severity")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: data["alerts"][0].update(severity="SEV-4"))
    assert any("severity must be SEV-1, SEV-2 or SEV-3" in problem for problem in MC.check(root, package))
    root = _copy(tmp_path / "routing")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: data["alerts"][0].update(notification="sev3-ticket"))
    assert any("a SEV-1 alert notifies sev1-page" in problem for problem in MC.check(root, package))


def test_check_rejects_a_bare_severity_error_filter(package, tmp_path):
    definitions = MC.read_definitions(REPO_ROOT)
    for where, filter_text in _all_filters():
        assert not (MC.SEVERITY_SELECTOR.search(filter_text) and not MC._discriminators(filter_text)[0]), where
    assert MC.filter_problems("severity>=ERROR") == [
        "selects severity>=ERROR without an event clause (search only, never an alert or metric)"]
    assert MC.filter_problems('severity>=ERROR AND jsonPayload.event="tutor.ledger.conflict"') == []
    # The frontend diagnostic filters are search only: never a metric or an alert.
    assert {search["filter"] for search in definitions["search_only"]} == {"severity>=ERROR", 'jsonPayload.digest="<digest>"'}
    root = _copy(tmp_path)
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: data["alerts"].append(
        {**data["alerts"][7], "conditions": [{"kind": "log_match", "resource": "api", "filter": "severity>=ERROR"}]}))
    problems = MC.check(root, package)
    assert any("selects severity>=ERROR without an event clause" in problem for problem in problems), problems


def test_every_alert_has_a_runbook_and_every_runbook_an_alert(package, tmp_path):
    definitions = MC.read_definitions(REPO_ROOT)
    alerts = definitions["event_alerts"] + definitions["slo_alerts_file"]["alerts"]
    runbooks = {path.relative_to(REPO_ROOT).as_posix() for path in (REPO_ROOT / "infra/cloudrun/runbooks").glob("*.md")}
    assert {alert["runbook"] for alert in alerts} == runbooks
    assert all(alert["runbook"] == f"infra/cloudrun/runbooks/{alert['id']}.md" for alert in alerts)
    for path in sorted(runbooks):
        text = (REPO_ROOT / path).read_text(encoding="utf-8")
        assert all(re.search(rf"^{re.escape(section)}$", text, flags=re.MULTILINE) for section in MC.RUNBOOK_SECTIONS), path
        assert "](../deployment.md)" in text, path
    assert MC.check(REPO_ROOT, package) == []
    root = _copy(tmp_path)
    (root / "infra/cloudrun/runbooks/no-such-alert.md").write_text("# Runbook: no-such-alert\n", encoding="utf-8")
    assert "runbook infra/cloudrun/runbooks/no-such-alert.md has no alert" in MC.check(root, package)


def test_plan_never_calls_subprocess():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    forbidden = {"subprocess", "os", "pty", "multiprocessing", "asyncio", "shutil"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {alias.name.split(".")[0] for alias in node.names} & forbidden, ast.dump(node)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in forbidden, node.module
        elif isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            assert name not in {"system", "popen", "Popen", "spawnv", "spawnl", "execv", "execvp", "execl", "eval", "exec",
                                "__import__", "check_call", "check_output", "call"}, ast.dump(node)


def test_plan_prints_but_never_runs_a_write_verb(monkeypatch, capsys):
    calls = []

    def record(*args, **kwargs):
        calls.append(args)
        raise AssertionError("a process API was called")

    for name in ("run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"):
        monkeypatch.setattr(subprocess, name, record)
    for name in ("system", "popen", "execv", "execve", "execvp", "execvpe", "execl", "execlp", "spawnv", "spawnve", "spawnl", "startfile"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, record)
    assert MC.main(["--plan"]) == 0
    out = capsys.readouterr().out
    assert calls == []
    lines = out.splitlines()
    assert lines[0].startswith("# PLAN ONLY. Nothing below has run.")
    for verb in ("gcloud beta monitoring channels create", "gcloud logging metrics create", "gcloud monitoring uptime create",
                 "gcloud alpha monitoring policies create"):
        assert verb in out, verb
    commands = [index for index, line in enumerate(lines) if line.startswith("gcloud ")]
    assert len(commands) > 60
    for index in commands:
        marker = max(i for i in range(index) if lines[i].startswith("# "))
        assert lines[marker] == "# cloud write, D-05 approval", lines[index][:80]
    assert "--policy-from-file=gateway-spend-cap.policy.json" in out and "--policy-from-file=governance-override.policy.json" in out
    # The printed bodies carry the full filter, resource clause included, and no channel address.
    assert ('((resource.type=\\"cloud_run_revision\\" AND resource.labels.service_name=\\"qcai-api\\") OR resource.type=\\"cloud_run_job\\")'
            ' AND jsonPayload.event=\\"gateway.budget_exhausted\\"') in out
    assert "@" not in out


def test_slo_doc_equals_the_package(package, tmp_path):
    doc = (REPO_ROOT / "docs/operations/slo.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert doc == MC.render_slo_doc(package)
    for entry in package.operations.slo:
        assert f"| `{entry.id}` | {entry.slo_class} | {entry.sli} |" in doc, entry.id
    assert MC.read_definitions(REPO_ROOT)["slo_alerts_file"] == MC.generate_slo_alerts(package)
    assert MC.read_definitions(REPO_ROOT)["slo_metrics_file"] == MC.generate_slo_metrics(package)
    root = _copy(tmp_path)
    path = root / "docs/operations/slo.md"
    path.write_text(path.read_text(encoding="utf-8").replace("199/200", "99/100", 1), encoding="utf-8")
    assert "docs/operations/slo.md differs from the package's SLO catalogue (run --write)" in MC.check(root, package)
    root = _copy(tmp_path / "alerts")
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: data["alerts"][0].update(severity="SEV-3"))
    assert "infra/monitoring/alerts/slo.json differs from the package (run --write)" in MC.check(root, package)
    # --write regenerates exactly the committed files (into the copy).
    assert MC.write_generated(root, package) == ["infra/monitoring/metrics/slo.json", "infra/monitoring/alerts/slo.json", "docs/operations/slo.md"]
    assert MC.check(root, package) == []


def test_every_stop_the_line_trigger_has_a_sev1_alert_and_runbook(package, tmp_path):
    definitions = MC.read_definitions(REPO_ROOT)
    alerts = {alert["id"]: alert for alert in definitions["event_alerts"] + definitions["slo_alerts_file"]["alerts"]}
    rows = MC.stop_the_line_rows(REPO_ROOT)
    assert MC.STOP_THE_LINE == STOP_THE_LINE_TRIGGERS
    for trigger in STOP_THE_LINE_TRIGGERS:
        matching = [row for row in rows if row["trigger"] == trigger]
        assert len(matching) == 1, trigger
        row = matching[0]
        assert row["severity"] == "SEV-1" and row["source"], trigger
        alert = alerts[row["alert"]]
        assert alert["severity"] == "SEV-1" and alert["notification"] == "sev1-page", trigger
        assert row["runbook"] == alert["runbook"] and (REPO_ROOT / row["runbook"]).is_file(), trigger
        runtime = [condition for condition in alert["conditions"] if condition["kind"] not in ("external", "incident_record")]
        assert runtime or row["source"].startswith("Named source:"), trigger
    named = {row["trigger"]: row for row in rows}
    assert named["red main"]["source"].startswith("Named source:") and named["privacy incident"]["source"].startswith("Named source:")
    assert "`config.override`" in named["governance override"]["source"] and "`startup`" in named["governance override"]["source"]
    root = _copy(tmp_path)
    path = root / "infra/monitoring/stop-the-line.md"
    path.write_text("\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("| governance override |")),
                    encoding="utf-8")
    assert "infra/monitoring/stop-the-line.md: the trigger 'governance override' needs exactly one row" in MC.check(root, package)


def _edit_text(root: Path, relative: str, old: str, new: str) -> None:
    """Replace the one occurrence of `old` in a copied file (a planted defect)."""
    path = root / relative
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, (relative, old)
    path.write_text(text.replace(old, new), encoding="utf-8")


def _stop_row(root: Path, trigger: str, cell: int, old: str, new: str) -> None:
    """Replace `old` in one cell (0 = trigger, 4 = severity) of one stop-the-line row of a copy."""
    path = root / MC.STOP_THE_LINE_DOC
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(f"| {trigger} |"))
    cells = lines[index].split(" | ")
    assert old in cells[cell], (trigger, cell, cells[cell])
    cells[cell] = cells[cell].replace(old, new)
    lines[index] = " | ".join(cells)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_check_rejects_a_stop_the_line_row_that_breaks_a_rule(package, tmp_path):
    # infra/monitoring/stop-the-line.md: --check fails on a row that is not SEV-1, an alert that is not SEV-1, a missing
    # or different runbook, and a trigger with no runtime event that does not say "Named source:". Each planted defect
    # alone gives exactly its own problem.
    where = "infra/monitoring/stop-the-line.md row 'red main'"
    root = _copy(tmp_path / "row-severity")
    _stop_row(root, "red main", 4, "SEV-1", "SEV-2")
    assert MC.check(root, package) == [f"{where}: severity must be SEV-1"]

    # The row's alert is SEV-2, routed and documented as SEV-2: only the stop-the-line rule fails.
    root = _copy(tmp_path / "alert-severity")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: next(
        alert for alert in data["alerts"] if alert["id"] == "red-main").update(severity="SEV-2", notification="sev2-daily-digest"))
    _edit_text(root, "infra/cloudrun/runbooks/red-main.md", "\nSEV-1. A stop-the-line trigger", "\nSEV-2. A stop-the-line trigger")
    assert MC.check(root, package) == [f"{where}: alert red-main must be SEV-1"]

    # The row names another existing runbook.
    root = _copy(tmp_path / "other-runbook")
    _stop_row(root, "red main", 3, "red-main.md", "governance-override.md")
    assert MC.check(root, package) == [f"{where}: runbook must be the alert's existing runbook infra/cloudrun/runbooks/red-main.md"]

    # The runbook does not exist: the alert's rule and the row's rule both fail.
    root = _copy(tmp_path / "no-runbook")
    (root / "infra/cloudrun/runbooks/red-main.md").unlink()
    problems = MC.check(root, package)
    assert f"{where}: runbook must be the alert's existing runbook infra/cloudrun/runbooks/red-main.md" in problems, problems

    # A trigger with no runtime event (red main reads GitHub Actions) loses its "Named source:".
    root = _copy(tmp_path / "named-source")
    _stop_row(root, "red main", 1, "Named source: the status", "the status")
    assert MC.check(root, package) == [f"{where}: a trigger with no runtime event says 'Named source:'"]

    # An empty source cell, and an alert that is not defined.
    root = _copy(tmp_path / "empty-source")
    path = root / MC.STOP_THE_LINE_DOC
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("| red main |"))
    cells = lines[index].split(" | ")
    lines[index] = " | ".join([cells[0], "", *cells[2:]])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert f"{where}: names its event or a named source" in MC.check(root, package)
    root = _copy(tmp_path / "no-alert")
    _stop_row(root, "red main", 2, "`red-main`", "`no-such-alert`")
    assert MC.check(root, package) == [f"{where}: alert 'no-such-alert' is not defined"]


def test_check_rejects_a_condition_that_breaks_a_rule(package, tmp_path):
    # A condition that copies a package value equals it: the V1 latency threshold is the package's v1.p95_budget_ms.
    def v1_latency(data):
        alert = next(alert for alert in data["alerts"] if alert["id"] == "shadow-pipeline-faults")
        return alert["conditions"][1]

    alerts = {alert["id"]: alert for alert in MC.read_definitions(REPO_ROOT)["event_alerts"]}
    condition = alerts["shadow-pipeline-faults"]["conditions"][1]
    assert condition["package_value"] == "v1.p95_budget_ms" and condition["value"] == str(package.v1.p95_budget_ms)
    root = _copy(tmp_path / "package-value")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: v1_latency(data).update(value="300"))
    assert MC.check(root, package) == [
        f"alert shadow-pipeline-faults condition 2: value 300 differs from the package's v1.p95_budget_ms ({package.v1.p95_budget_ms})"]
    root = _copy(tmp_path / "package-attribute")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: v1_latency(data).update(package_value="v1.no_such_budget"))
    assert MC.check(root, package) == ["alert shadow-pipeline-faults condition 2: package_value v1.no_such_budget does not exist"]

    # A metric condition names a defined metric.
    root = _copy(tmp_path / "metric")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: v1_latency(data).update(metric="no-such-metric"))
    assert MC.check(root, package) == ["alert shadow-pipeline-faults condition 2: metric 'no-such-metric' is not defined"]
    root = _copy(tmp_path / "ratio")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: next(
        alert for alert in data["alerts"] if alert["id"] == "shadow-pipeline-faults")["conditions"][2].update(numerator="no-such-metric"))
    assert MC.check(root, package) == ["alert shadow-pipeline-faults condition 3: metric 'no-such-metric' is not defined"]

    # A burn condition's policies equal the package's page and ticket policies and their routing.
    def burn(data):
        return next(alert for alert in data["alerts"] if alert["id"] == "api-availability")["conditions"][0]

    root = _copy(tmp_path / "burn")
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: burn(data)["policies"]["page"].update(burn_rate="1"))
    assert MC.check(root, package) == [
        "infra/monitoring/alerts/slo.json differs from the package (run --write)",
        "alert api-availability condition 1: the burn policies must equal the package's page and ticket policies and their routing"]
    root = _copy(tmp_path / "burn-routing")
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: burn(data)["policies"]["ticket"].update(notification="sev1-page"))
    assert "alert api-availability condition 1: the burn policies must equal the package's page and ticket policies and their routing" in MC.check(root, package)


def test_check_names_a_missing_or_invalid_severity(package, tmp_path, capsys):
    # R-ALERT-01: a row with a breach policy takes that policy's routing from the row's severity. A severity that is not
    # one of the three is a named problem there too, not a crash that loses every collected message.
    slo, events = "infra/monitoring/alerts/slo.json", "infra/monitoring/alerts/events.json"
    generated = "infra/monitoring/alerts/slo.json differs from the package (run --write)"

    def planted(name, relative, row, change):
        root = _copy(tmp_path / name)
        _edit_json(root, relative, lambda data: change(next(alert for alert in data["alerts"] if alert["id"] == row)))
        assert MC.main(["--check"], root=root) == 1
        return capsys.readouterr().out.splitlines()

    def without_severity(alert):
        del alert["severity"]

    changes = {"invalid": lambda alert: alert.update(severity="SEV-4"), "missing": without_severity,
               "number": lambda alert: alert.update(severity=2), "list": lambda alert: alert.update(severity=["SEV-2"])}
    for row in ("api-availability", "answer-rate", "correct-abstention"):
        for case, change in changes.items():
            assert planted(f"{row}-{case}", slo, row, change) == [
                generated, f"alert {row}: severity must be SEV-1, SEV-2 or SEV-3",
                f"SLO row {row} needs an alert with its severity SEV-2 and runbook infra/cloudrun/runbooks/{row}.md"], (row, case)
    for case, change in changes.items():
        assert planted(f"event-{case}", events, "service-outage", change) == [
            "alert service-outage: severity must be SEV-1, SEV-2 or SEV-3"], case

    # The rules that do not need the severity still report their own problems.
    def two_faults(alert):
        del alert["severity"]
        alert["conditions"][1]["policies"]["ticket"]["burn_rate"] = "12"

    problems = planted("two-faults", slo, "correct-abstention", two_faults)
    where = "alert correct-abstention condition 2"
    assert "alert correct-abstention: severity must be SEV-1, SEV-2 or SEV-3" in problems
    assert f"{where}: the burn policies must equal the package's page and ticket policies and their routing" in problems
    assert f"{where}: the ticket policy cannot fire: it needs a bad share above 6/5, and the lint allows at most 9/10" in problems


def _printed_policies(text: str) -> dict[str, dict]:
    """The alert-policy bodies in the text of --plan, by file name."""
    found = re.findall(r"^cat > (\S+)\.policy\.json <<'JSON'\n(.*?)\nJSON$", text, flags=re.MULTILINE | re.DOTALL)
    policies = {name: json.loads(body) for name, body in found}
    assert len(policies) == len(found) == text.count("gcloud alpha monitoring policies create"), "two policies share a file name"
    return policies


def test_every_slo_alert_can_fire(package, tmp_path):
    # A burn condition compares the share of bad events with burn rate x error budget. That share is at most 1, so a
    # threshold near or above 1 is an alert that never fires (ALERT-01: the answer rate had 7.2 and 3).
    alerts = {alert["id"]: alert for alert in MC.read_definitions(REPO_ROOT)["slo_alerts_file"]["alerts"]}
    page, ticket = Fraction("14.4"), Fraction("6")
    expected = {
        "api-availability": {"page": page / 200, "ticket": ticket / 200},
        "frontend-ready-availability": {"page": page / 200, "ticket": ticket / 200},
        "latency-p95-read": {"page": page / 20, "ticket": ticket / 20},
        "latency-p95-search": {"page": page / 20, "ticket": ticket / 20},
        "latency-p95-answer": {"page": page / 20, "ticket": ticket / 20},
        # Budget 1/2: no burn above 2 exists, so the row alerts when it misses its own objective.
        "answer-rate": {"breach": Fraction(1, 2)},
        # Budget 1/10: no burn above 10 exists, so the page policy (14.4) cannot be met. The breach policy is there too:
        # the ticket alone would make a total failure (SEV-3) less severe than a missed objective (SEV-2).
        "correct-abstention": {"ticket": Fraction(6, 10), "breach": Fraction(1, 10)},
    }
    found = {}
    for name, alert in alerts.items():
        for condition in alert["conditions"]:
            if condition["kind"] in ("burn_rate", "uptime_burn_rate") and condition["error_budget"]:
                found[name] = {key: Fraction(policy["burn_rate"]) * Fraction(condition["error_budget"])
                               for key, policy in condition["policies"].items()}
    assert found == expected
    assert all(0 < share <= MC.GREATEST_ALERT_SHARE < 1 for shares in found.values() for share in shares.values())
    for name in ("answer-rate", "correct-abstention"):
        breach = alerts[name]["conditions"][1]["policies"]["breach"]
        assert breach == {"burn_rate": "1", "window_hours": 6, "confirm_minutes": 30, "severity": "SEV-2", "notification": "sev2-daily-digest"}
    # A total failure meets every defined policy of a row, and the most severe of them is at least the row's own severity.
    # This reads the definitions: --plan prints some of these policies disabled.
    for name in found:
        [policies] = [condition["policies"] for condition in alerts[name]["conditions"] if "policies" in condition]
        assert min(policy["severity"] for policy in policies.values()) <= alerts[name]["severity"], name

    # The definition before ALERT-01, planted: --check names both thresholds that cannot be reached.
    def answer_rate(data):
        return next(alert for alert in data["alerts"] if alert["id"] == "answer-rate")["conditions"][1]

    root = _copy(tmp_path / "answer-rate")
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: answer_rate(data).update(policies=MC._burn_policies(package)))
    problems = MC.check(root, package)
    for name, share in (("page", "36/5"), ("ticket", "3")):
        assert (f"alert answer-rate condition 2: the {name} policy cannot fire: it needs a bad share above {share}, and the lint"
                " allows at most 9/10") in problems, problems
    # An error budget that is not a number is a problem, not a crash.
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: answer_rate(data).update(error_budget="half"))
    assert "alert answer-rate condition 2: error_budget must be a number" in MC.check(root, package)

    # A later SLO row: its unusable policies are left out, and a row that no condition can serve fails the check.
    def with_target(numerator, denominator):
        entries = tuple(dataclasses.replace(entry, objective={**entry.objective, "target": {"numerator": numerator, "denominator": denominator}})
                        if entry.id == "api-availability" else entry for entry in package.operations.slo)
        return dataclasses.replace(package, operations=dataclasses.replace(package.operations, slo=entries))

    def generated(changed):
        return next(alert for alert in MC.generate_slo_alerts(changed)["alerts"] if alert["id"] == "api-availability")["conditions"][0]

    assert set(generated(with_target(15, 16))["policies"]) == {"page", "ticket"}  # 14.4/16 is 9/10, the greatest share allowed
    assert set(generated(with_target(14, 15))["policies"]) == {"ticket", "breach"}
    assert set(generated(with_target(4, 5))["policies"]) == {"breach"}
    root = _copy(tmp_path / "hopeless")
    hopeless = with_target(1, 20)
    MC.write_generated(root, hopeless)
    assert MC.check(root, hopeless) == [
        "alert api-availability condition 1: the breach policy cannot fire: it needs a bad share above 19/20, and the lint allows at most 9/10"]


def test_each_printed_policy_notifies_the_channel_of_its_own_severity(package):
    # docs/operations/incident-process.md, Routing: a fast burn uses the page policy (SEV-1) and pages, a slow burn uses
    # the ticket policy (SEV-3), and a breach of the objective is a SEV-2. A Cloud Monitoring policy notifies all its
    # channels for each of its conditions, so each severity needs its own policy.
    text = "\n".join(MC.plan_lines(REPO_ROOT, package))
    policies = _printed_policies(text)
    channels = {"CRITICAL": ["CHANNEL_ID_OF_sev1-page"], "ERROR": ["CHANNEL_ID_OF_sev2-daily-digest"], "WARNING": ["CHANNEL_ID_OF_sev3-ticket"]}
    for name, body in policies.items():
        assert body["notificationChannels"] == channels[body["severity"]], name
    burned = ("api-availability", "latency-p95-read", "latency-p95-search", "latency-p95-answer")
    for name in burned:
        assert name not in policies
        for suffix, severity, window, confirm in (("page", "CRITICAL", "3600s", "300s"), ("ticket", "WARNING", "21600s", "1800s")):
            body = policies[f"{name}-{suffix}"]
            [condition] = body["conditions"]
            threshold = condition["conditionThreshold"]
            assert body["severity"] == severity and threshold["duration"] == confirm, name
            assert [row["alignmentPeriod"] for row in threshold["aggregations"] + threshold["denominatorAggregations"]] == [window, window]
            assert f"infra/cloudrun/runbooks/{name}.md" in body["documentation"]["content"]
    assert policies["frontend-ready-availability-page"]["severity"] == "CRITICAL"
    # One event can meet a burn threshold at low traffic, and no minimum number of events is decided (D-06). A policy that
    # pages on a share of log lines is therefore printed disabled, with the reason beside it. The frontend page reads
    # five minutes of failing probes, not a share of events, so it is not one of them.
    for name in burned:
        start = "While neither /ready check (api-ready, frontend-ready) runs, one" if name in ("api-availability", "latency-p95-read") else "One"
        assert (f"# {name}: its page policy is printed disabled. {start} bad event can meet its threshold when there are few events,"
                " and the confirm time does not prevent this. Do not enable it before D-06 fixes a minimum number of learner requests"
                " and this script adds it to the policy. Until then a full failure opens at most a SEV-3 ticket from this row.") in text, name
    assert "# frontend-ready-availability: its page policy is printed disabled" not in text
    # The answer rate: the breach of its objective goes to the digest, and stays off while the row is report-first.
    answer = policies["answer-rate-breach"]
    [condition] = answer["conditions"]
    assert answer["severity"] == "ERROR" and condition["conditionThreshold"]["thresholdValue"] == 0.5
    assert {name for name, body in policies.items() if body.get("enabled") is False} == {
        "answer-rate-breach", *(f"{name}-page" for name in burned)}
    assert "# answer-rate: its breach policy is a proposed deviation from PD-79 that waits for D-06." in text
    assert ("# answer-rate: report first. Its policy is printed disabled. Enable it only after both: 28 days of reporting, and the D-06"
            " decision on this policy and on a minimum number of events") in text
    assert "# frontend-ready-availability: its ticket burn has no platform condition" in text


def _defined(relative: str, key: str) -> list[dict]:
    """One list of a definition file, read without monitoring_config.py."""
    return json.loads((REPO_ROOT / "infra/monitoring" / relative).read_text(encoding="utf-8"))[key]


# The clause each definition's "resource" stands for, written out here again.
RESOURCE_CLAUSES = {
    "api": 'resource.type="cloud_run_revision" AND resource.labels.service_name="qcai-api"',
    "job": 'resource.type="cloud_run_job"',
    "any": '((resource.type="cloud_run_revision" AND resource.labels.service_name="qcai-api") OR resource.type="cloud_run_job")',
}


def _expected_policies() -> dict[str, dict]:
    """The whole body of each policy the plan must print, by file name, built from the definition files. The names,
    filters, shares, routing and fixed fields are written out here again, not taken from monitoring_config.py."""
    metrics = {metric["id"]: metric["resource"] for name in ("metrics/events.json", "metrics/slo.json") for metric in _defined(name, "metrics")}
    routing = {"SEV-1": ("CRITICAL", "sev1-page", "300s"), "SEV-2": ("ERROR", "sev2-daily-digest", "86400s"),
               "SEV-3": ("WARNING", "sev3-ticket", "3600s")}

    def series(metric):
        resource = {"api": "cloud_run_revision", "job": "cloud_run_job"}[metrics[metric]]
        return f'resource.type="{resource}" AND metric.type="logging.googleapis.com/user/{metric}"'

    def failing_probes(title, check, minutes):
        # The approximation by probes: more than one place fails for some minutes. It is not a share of events.
        return {"displayName": title, "conditionThreshold": {
            "filter": 'resource.type="uptime_url" AND metric.type="monitoring.googleapis.com/uptime_check/check_passed"'
                      f' AND metric.labels.check_id="CHECK_ID_OF_{check}"',
            "comparison": "COMPARISON_GT", "thresholdValue": 1, "duration": f"{minutes * 60}s",
            "aggregations": [{"alignmentPeriod": "60s", "perSeriesAligner": "ALIGN_NEXT_OLDER", "crossSeriesReducer": "REDUCE_COUNT_FALSE"}]}}

    expected: dict[str, dict] = {}
    for alert in _defined("alerts/events.json", "alerts") + _defined("alerts/slo.json", "alerts"):
        row, own, title = alert["id"], alert["severity"], alert["title"]
        report_first = any(condition["kind"] == "report_first" for condition in alert["conditions"])
        plain: list[list[dict]] = []  # the conditions of the policies that are no burn policies, one list for each policy
        thresholds = None

        def expect(name, severity, conditions, disabled=False):
            assert name not in expected, name
            platform, channel, limit = routing[severity]
            expected[name] = {"displayName": f"{name}: {title}", "combiner": "OR", "severity": platform, "conditions": conditions,
                              "notificationChannels": [f"CHANNEL_ID_OF_{channel}"],
                              "documentation": {"content": f"{severity}. Runbook: infra/cloudrun/runbooks/{row}.md", "mimeType": "text/markdown"}}
            if "conditionMatchedLog" in conditions[0]:
                expected[name]["alertStrategy"] = {"notificationRateLimit": {"period": limit}}
            if disabled or report_first:
                expected[name]["enabled"] = False

        for condition in alert["conditions"]:
            kind = condition["kind"]
            if kind == "log_match":
                plain.append([{"displayName": title, "conditionMatchedLog": {
                    "filter": f"{RESOURCE_CLAUSES[condition['resource']]} AND {condition['filter']}"}}])
            elif kind in ("metric_threshold", "uptime_failure"):
                if thresholds is None:
                    thresholds = []
                    plain.append(thresholds)
                thresholds.append(failing_probes(title, condition["check"], condition["duration_minutes"]) if kind == "uptime_failure" else {
                    "displayName": title, "conditionThreshold": {
                        "filter": series(condition["metric"]), "comparison": {">": "COMPARISON_GT", "<": "COMPARISON_LT"}[condition["comparator"]],
                        "thresholdValue": float(condition["value"]), "duration": f"{condition['duration_minutes'] * 60}s",
                        "aggregations": [{"alignmentPeriod": "300s", "perSeriesAligner":
                                          {"p95": "ALIGN_PERCENTILE_95", "max": "ALIGN_PERCENTILE_99"}[condition["aggregation"]]}]}})
            elif kind == "uptime_burn_rate":  # the ticket burn of a probe has no platform condition
                expect(f"{row}-page", "SEV-1", [failing_probes(title, condition["check"], condition["policies"]["page"]["confirm_minutes"])])
            elif kind == "burn_rate" and condition["bad_metric"] and condition["error_budget"]:
                for name, policy in condition["policies"].items():
                    severity = {"page": "SEV-1", "ticket": "SEV-3", "breach": own}[name]
                    summed = {"alignmentPeriod": f"{policy['window_hours'] * 3600}s", "perSeriesAligner": "ALIGN_SUM", "crossSeriesReducer": "REDUCE_SUM"}
                    # A page on a share of events is disabled: one event can meet it (D-06).
                    expect(f"{row}-{name}", severity, [{
                        "displayName": f"{title}: {name} burn ({severity}, {routing[severity][1]})", "conditionThreshold": {
                            "filter": series(f"slo-{row}-bad"), "denominatorFilter": series(f"slo-{row}-total"), "comparison": "COMPARISON_GT",
                            "thresholdValue": float(Fraction(policy["burn_rate"]) * Fraction(condition["error_budget"])),
                            "duration": f"{policy['confirm_minutes'] * 60}s", "aggregations": [summed], "denominatorAggregations": [summed]}}],
                           disabled=name == "page")
            else:
                assert kind in ("burn_rate", "report_first", "incident_record", "external", "metric_ratio_threshold"), kind
        for number, conditions in enumerate(plain, start=1):
            expect(row if number == 1 else f"{row}-{number}", own, conditions)
    return expected


def _body_problems(printed, expected, where: str = "") -> list[str]:
    """Each place where the printed bodies differ from the expected ones, as "<name>.<field>...". The sets of keys are
    closed: a key that only one side has is a difference too."""
    if isinstance(printed, dict) and isinstance(expected, dict):
        return [problem for key in sorted(printed.keys() | expected.keys()) for problem in (
            _body_problems(printed[key], expected[key], f"{where}.{key}".lstrip(".")) if key in printed and key in expected
            else [f"{where}.{key}: {'not expected' if key in printed else 'missing'}".lstrip(".")])]
    if isinstance(printed, list) and isinstance(expected, list) and len(printed) == len(expected):
        return [problem for index, pair in enumerate(zip(printed, expected)) for problem in _body_problems(*pair, f"{where}[{index}]")]
    same = printed == expected and isinstance(printed, bool) == isinstance(expected, bool)
    return [] if same else [where]


def test_each_printed_policy_equals_its_definition(package):
    # R-ALERT-02: the other plan tests compare the channel with the printed severity, and they do not read most thresholds
    # or which metric is the numerator. Here the whole body is compared, and everything expected comes from the definitions.
    text = "\n".join(MC.plan_lines(REPO_ROOT, package))
    expected = _expected_policies()
    assert len(expected) > 40 and _body_problems(_printed_policies(text), expected) == []

    # Each fault alone, planted in the printed bodies in memory, is found and named.
    def faulty(name, change):
        printed = _printed_policies(text)
        change(printed[name])
        return _body_problems(printed, expected)

    def lower_severity(body):
        body.update(severity="ERROR", notificationChannels=["CHANNEL_ID_OF_sev2-daily-digest"])
        body["documentation"]["content"] = body["documentation"]["content"].replace("SEV-1", "SEV-2")

    def swap(threshold):
        threshold["filter"], threshold["denominatorFilter"] = threshold["denominatorFilter"], threshold["filter"]

    def in_threshold(change):
        return lambda body: change(body["conditions"][0]["conditionThreshold"])

    outage, ticket = "service-outage", "latency-p95-answer-ticket"
    first = "conditions[0].conditionThreshold"
    reducer = f"{outage}.{first}.aggregations[0].crossSeriesReducer"
    assert faulty(outage, lower_severity) == [f"{outage}.documentation.content", f"{outage}.notificationChannels[0]", f"{outage}.severity"]
    assert faulty(outage, lambda body: body.update(combiner="AND")) == [f"{outage}.combiner"]
    assert faulty(outage, lambda body: body.update(enabled=False)) == [f"{outage}.enabled: not expected"]
    assert faulty(outage, lambda body: body["conditions"].pop()) == [f"{outage}.conditions"]
    assert faulty(outage, in_threshold(lambda row: row["aggregations"][0].update(crossSeriesReducer="REDUCE_SUM"))) == [reducer]
    assert faulty(outage, in_threshold(lambda row: row["aggregations"][0].pop("crossSeriesReducer"))) == [f"{reducer}: missing"]
    assert faulty(ticket, in_threshold(lambda row: row.update(trigger={"count": 99}))) == [f"{ticket}.{first}.trigger: not expected"]
    assert faulty(ticket, in_threshold(lambda row: row.update(comparison="COMPARISON_LT"))) == [f"{ticket}.{first}.comparison"]
    assert faulty(ticket, in_threshold(lambda row: row.update(thresholdValue=1.5))) == [f"{ticket}.{first}.thresholdValue"]
    assert faulty(ticket, in_threshold(swap)) == [f"{ticket}.{first}.denominatorFilter", f"{ticket}.{first}.filter"]
    assert faulty("v3-queue-age", in_threshold(lambda row: row.update(thresholdValue=1.0))) == [f"v3-queue-age.{first}.thresholdValue"]
    printed = _printed_policies(text)
    del printed[outage]
    assert _body_problems(printed, expected) == [f"{outage}: missing"]


def _expected_plan() -> dict[str, tuple[str, dict] | None]:
    """Each command the plan must print, with the file it reads and that file's whole body, or None when it reads no file.
    Built from the definition files; the fixed parts are written out here again."""
    project = f"--project {MC.PROJECT}"
    plan: dict[str, tuple[str, dict] | None] = {
        f"gcloud beta monitoring channels create {project} --display-name={name} --type=email"
        " --channel-labels=email_address=CHOSEN_BY_THE_PLATFORM_OWNER": None for name in ("sev1-page", "sev2-daily-digest", "sev3-ticket")}
    for metric in _defined("metrics/events.json", "metrics") + _defined("metrics/slo.json", "metrics"):
        name, kind = metric["id"], metric["kind"]
        body = {"name": name, "description": metric["source"], "filter": f"{RESOURCE_CLAUSES[metric['resource']]} AND {metric['filter']}"}
        if metric["labels"]:
            body["labelExtractors"] = {label.replace(".", "_"): f"EXTRACT(jsonPayload.{label})" for label in metric["labels"]}
        if kind == "distribution":
            body |= {"valueExtractor": f"EXTRACT(jsonPayload.{metric['value_field']})",
                     "metricDescriptor": {"metricKind": "DELTA", "valueType": "DISTRIBUTION"},
                     "bucketOptions": {"exponentialBuckets": {"numFiniteBuckets": 64, "growthFactor": 1.4, "scale": 1}}}
        else:
            assert kind == "counter" and "value_field" not in metric, name
        plan[f"gcloud logging metrics create {name} {project} --config-from-file={name}.logmetric.json"] = (f"{name}.logmetric.json", body)
    for check in _defined("uptime/checks.json", "checks"):
        match = check["content_match"]
        assert match is None or "'" not in match, check["id"]
        plan[f"gcloud monitoring uptime create {check['id']} {project} --resource-type=uptime-url"
             f" --resource-labels=host={check['host']},project_id={MC.PROJECT} --path={check['path']} --protocol=https"
             f" --period={check['period_minutes']} --timeout={check['timeout_s']}"
             + (f" --matcher-content='{match}' --matcher-type=contains-string" if match else "")] = None
    for name, body in _expected_policies().items():
        plan[f"gcloud alpha monitoring policies create {project} --policy-from-file={name}.policy.json"] = (f"{name}.policy.json", body)
    return plan


def _plan_problems(text: str, expected: dict[str, tuple[str, dict] | None]) -> list[str]:
    """Each difference between the text of --plan and the expected commands and files. The plan is read line by line: a
    comment or an empty line is skipped, a here-document belongs to the line after it, and any other line is a command."""
    problems, printed, lines = [], [], iter(text.split("\n"))
    for line in lines:
        if not line or line.startswith("#"):
            continue
        opening = body = None
        if line.endswith("<<'JSON'"):
            opening, body, line = line, "\n".join(takewhile(lambda row: row != "JSON", lines)), next(lines, "")
        printed.append(line)
        if line not in expected:
            problems.append(f"not expected: {line}")
            continue
        file, wanted = expected[line] or (None, None)
        if opening != (file and f"cat > {file} <<'JSON'"):
            problems.append(f"{line}: after {opening}")
        elif file:
            value = json.loads(body)
            # The second comparison finds a key that is printed twice, which json.loads hides.
            problems += _body_problems(value, wanted, file) or ([] if json.dumps(value, indent=2) == body else [f"{file}: not plain JSON"])
    return problems + [f"printed {printed.count(command)} times: {command}" for command in expected if printed.count(command) != 1]


def test_every_line_of_the_plan_is_the_one_its_definition_asks_for(capsys):
    # R-ALERT-02: the whole printed plan, not only the policies: channels, log metrics, uptime checks and every command.
    # The project is the one the deployment runbook uses.
    assert f"gcloud builds triggers run qcai-api-image-main --project {MC.PROJECT} " in (REPO_ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    assert MC.main(["--plan"]) == 0
    text, expected = capsys.readouterr().out, _expected_plan()
    assert len(expected) > 100 and _plan_problems(text, expected) == []

    # Each fault alone, planted in the text, is found and named.
    bad = "slo-api-availability-bad"
    metric = f"gcloud logging metrics create {bad} --project {MC.PROJECT} --config-from-file={bad}.logmetric.json"
    [uptime] = [command for command in expected if " uptime create api-ready " in command]
    [page] = [command for command in expected if " --display-name=sev1-page " in command]
    policy = f"gcloud alpha monitoring policies create --project {MC.PROJECT} --policy-from-file=service-outage.policy.json"
    opening = f"cat > {bad}.logmetric.json <<'JSON'"
    unscoped = "gcloud monitoring policies create --policy-from-file=other.json"

    def other(command, old, new):
        changed = command.replace(old, new)
        return command, changed, [f"not expected: {changed}", f"printed 0 times: {command}"]

    for old, new, problems in (
        ("jsonPayload.status>=500\"", "jsonPayload.status>=600\"", [f"{bad}.logmetric.json.filter"]),
        (opening, opening.replace(">", ">>"), [f"{metric}: after {opening.replace('>', '>>')}"]),
        (opening, opening.replace(bad, "other"), [f"{metric}: after {opening.replace(bad, 'other')}"]),
        (f'{opening}\n{{', f'{opening}\n{{\n  "name": "other",', [f"{bad}.logmetric.json: not plain JSON"]),
        other(metric, f"={bad}", "=other"),
        other(metric, MC.PROJECT, "other"),
        other(policy, "service-outage", "red-main"),
        other(policy, MC.PROJECT, "other"),
        other(uptime, "--path=/ready", "--path=/"),
        other(page, "--type=email", "--type=sms"),
        (f"{uptime}\n", "", [f"printed 0 times: {uptime}"]),
        (f"{page}\n", f"{page}\n{page}\n", [f"printed 2 times: {page}"]),
        (f"{uptime}\n", f"{uptime}\n{unscoped}\n", [f"not expected: {unscoped}"]),
        (f"{metric}\n", f"{metric}\nsed -i s/500/600/ {bad}.logmetric.json\n", [f"not expected: sed -i s/500/600/ {bad}.logmetric.json"]),
    ):
        assert text.count(old) == 1, old
        assert _plan_problems(text.replace(old, new), expected) == problems, new


def test_each_printed_policy_has_the_shape_the_monitoring_api_asks_for(package, tmp_path):
    # From the Cloud Monitoring documentation (the pages and the open points are in infra/monitoring/README.md): a
    # log-match condition is alone in its policy, which then needs a notification rate limit; a threshold filter names a
    # resource type; a distribution is aligned to a percentile; a ratio aligns and reduces both sides alike.
    definitions = MC.read_definitions(REPO_ROOT)
    kinds = {metric["id"]: metric["kind"] for metric in definitions["event_metrics"] + definitions["slo_metrics_file"]["metrics"]}
    limits = {"CRITICAL": "300s", "ERROR": "86400s", "WARNING": "3600s"}
    text = "\n".join(MC.plan_lines(REPO_ROOT, package))
    printed = _printed_policies(text)
    for name, body in printed.items():
        matched = [condition for condition in body["conditions"] if "conditionMatchedLog" in condition]
        if matched:
            assert len(body["conditions"]) == 1, name
            assert body["alertStrategy"] == {"notificationRateLimit": {"period": limits[body["severity"]]}}, name
        else:
            assert "alertStrategy" not in body, name
        for condition in body["conditions"]:
            threshold = condition.get("conditionThreshold")
            if threshold is None:
                continue
            assert threshold["filter"].count("resource.type=") == 1 and threshold["filter"].count("metric.type=") == 1, name
            metric = re.search(r"logging\.googleapis\.com/user/([a-z0-9-]+)", threshold["filter"])
            if "denominatorFilter" in threshold:
                assert threshold["denominatorFilter"].count("resource.type=") == 1, name
                total = re.search(r"logging\.googleapis\.com/user/([a-z0-9-]+)", threshold["denominatorFilter"])
                assert kinds[metric[1]] == kinds[total[1]] == "counter", name
                assert threshold["aggregations"] == threshold["denominatorAggregations"], name
                assert threshold["aggregations"][0]["crossSeriesReducer"] == "REDUCE_SUM", name
            elif metric:
                assert kinds[metric[1]] == "distribution", name
                assert threshold["aggregations"][0]["perSeriesAligner"].startswith("ALIGN_PERCENTILE_"), name
            if "uptime_check" in threshold["filter"]:
                assert re.search(r'metric\.labels\.check_id="CHECK_ID_OF_[a-z-]+"', threshold["filter"]), name
    # The one exception, named: the ratio of two distribution metrics has no printed condition. The plan says so, and the
    # V1 latency condition of the same alert keeps its policy.
    [ratio] = [(alert["id"], condition) for alert in definitions["event_alerts"] + definitions["slo_alerts_file"]["alerts"]
               for condition in alert["conditions"] if condition["kind"] == "metric_ratio_threshold"]
    assert ratio[0] == "shadow-pipeline-faults" and kinds[ratio[1]["numerator"]] == kinds[ratio[1]["denominator"]] == "distribution"
    assert "# shadow-pipeline-faults: its metric_ratio_threshold condition has no platform condition (" in text
    [latency] = printed["shadow-pipeline-faults-2"]["conditions"]
    assert "user/v1-latency" in latency["conditionThreshold"]["filter"]
    assert "shadow-ratio-bound" not in json.dumps(printed) and "shadow-ratio-proposed" not in json.dumps(printed)

    # A metric that reads both the service and the jobs has two resource types, and whether one threshold filter may name
    # two is not confirmed: --check fails on it, and the plan refuses to print it.
    root = _copy(tmp_path)
    _edit_json(root, "infra/monitoring/metrics/events.json", lambda data: next(
        metric for metric in data["metrics"] if metric["id"] == "v1-latency").update(resource="any"))
    assert MC.check(root, package) == [
        "alert shadow-pipeline-faults condition 2: metric 'v1-latency' has two resource types; a threshold needs a metric with one"]
    with pytest.raises(MC.DefinitionError, match="v1-latency"):
        MC.plan_lines(root, package)

    # A counter has no percentile: --check fails on a threshold that would read one, whichever percentile it asks for.
    assert kinds["v1-runs"] == "counter"
    for aggregation in ("p95", "max"):
        root = _copy(tmp_path / aggregation)
        _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: next(
            alert for alert in data["alerts"] if alert["id"] == "shadow-pipeline-faults")["conditions"][1].update(
                metric="v1-runs", aggregation=aggregation))
        assert MC.check(root, package) == [
            "alert shadow-pipeline-faults condition 2: metric 'v1-runs' is a counter; a percentile threshold needs a distribution metric"]


def test_the_documents_state_what_the_uptime_checks_and_the_disabled_policies_hide(package):
    readme = (REPO_ROOT / "infra/monitoring/README.md").read_text(encoding="utf-8")
    text = "\n".join(MC.plan_lines(REPO_ROOT, package))
    # The plan creates three e-mail channels and four kinds of object. It creates no dashboard and no GitHub issue, and
    # the documents say that the digest issue and the tickets are written by hand.
    created = [line for line in text.splitlines() if line.startswith("gcloud ")]
    assert {re.sub(r"^gcloud (?:alpha |beta )?", "", line).split(" create ")[0] for line in created} == {
        "monitoring channels", "logging metrics", "monitoring uptime", "monitoring policies"}
    channels = [line for line in created if " channels create " in line]
    assert len(channels) == 3 and all(" --type=email " in line for line in channels)
    assert "# Not in this plan: a dashboard, the daily digest issue and the ticket issues." in text
    assert "**A policy sends an e-mail, not an issue.**" in readme
    assert "**The channels do not write the issues.**" in (REPO_ROOT / MC.CHANNELS_DOC).read_text(encoding="utf-8")
    # The stop-the-line triggers whose alert has no policy at all send no e-mail, and the documents name them.
    unpaged = [row["trigger"] for row in MC.stop_the_line_rows(REPO_ROOT)
               if not re.search(rf"^cat > {re.escape(row['alert'])}(-[0-9]+)?\.policy\.json ", text, flags=re.MULTILINE)]
    assert unpaged == ["privacy incident", "red main"]
    assert "**Two triggers send no e-mail: privacy incident and red main.**" in (REPO_ROOT / MC.STOP_THE_LINE_DOC).read_text(encoding="utf-8")
    assert "not for a privacy incident or a red main" in (REPO_ROOT / MC.CHANNELS_DOC).read_text(encoding="utf-8")
    definitions = MC.read_definitions(REPO_ROOT)
    alerts = {alert["id"]: alert for alert in definitions["slo_alerts_file"]["alerts"]}
    rows = {name: condition for name, alert in alerts.items() for condition in alert["conditions"] if condition["kind"] == "burn_rate"}
    spec = importlib.util.spec_from_file_location("slo_report_for_uptime_checks", REPO_ROOT / "scripts" / "slo_report.py")
    slo_report = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(slo_report)

    # Every uptime check causes requests on the API, and they enter the SLIs that read every route. The API's own checks
    # ask it directly. frontend-ready counts as one GET /ready on the API, because the website's /ready route asks the
    # API's /ready on each GET (a repeated attempt after no answer would add one more). A new check needs its entry here.
    api_routes = {"frontend-ready": "/ready", "api-ready": "/ready", "api-health": "/health"}
    checks = definitions["uptime"]
    assert {check["id"]: check["path"] for check in checks} == api_routes
    website_ready = (REPO_ROOT / "apps/frontend/src/app/ready/route.ts").read_text(encoding="utf-8")
    assert all(part in website_ready for part in ('dynamic = "force-dynamic"', "${normalizedPath}/ready`", "await fetch(readyUrl, {",
                                                  'cache: "no-store"', "API_READY_MAX_ATTEMPTS = 2;", "API_READY_TIMEOUT_MS = 6500;"))
    lines = [{"payload": {"event": "http.request", "method": "GET", "route": api_routes[check["id"]], "status": 200, "latency_ms": 5}} for check in checks]
    counted = set()
    for entry in package.operations.slo:
        if entry.id in rows and entry.id not in slo_report.NOT_COMPUTED:
            counts = slo_report.compute_sli(entry, lines, Fraction("14.4"))["counts"]
            if any(value == len(lines) for value in counts.values()):
                counted.add(entry.id)
    assert counted == {row for row in rows if MC.counts_uptime_checks(row)} == {"api-availability", "latency-p95-read"}
    for row in rows:
        assert (f"# {row}: its total also counts the requests that the three uptime checks cause on the API, as good requests" in text) == (row in counted), row

    # The README's arithmetic, with its assumption of 3 probing places: the least number of bad requests, when no other
    # request is good, whose share is above the threshold.
    hourly = {check["id"]: 60 // check["period_minutes"] for check in checks}
    per_place = sum(hourly.values())
    for check in checks:
        sent = ", sent by the website" if check["id"] == "frontend-ready" else ""
        assert f"| `{check['id']}` | GET `{api_routes[check['id']]}`{sent} | {hourly[check['id']]} |" in readme, check["id"]
    assert f"| All three | | {per_place} |" in readme and "\n- 3 places probe." in readme
    assert "\n- Production's website asks the `qcai-api` service." in readme and "a repeated attempt that reaches the API adds one more request" in readme
    for row in sorted(counted):
        for name, policy in rows[row]["policies"].items():
            good, share = 3 * per_place * policy["window_hours"], MC.alert_share(policy, rows[row]["error_budget"])
            bad = next(count for count in range(1, 10_000) if Fraction(count, count + good) > share)
            hours = "1 hour" if policy["window_hours"] == 1 else f"{policy['window_hours']} hours"
            state = " (disabled)" if name == "page" else ""
            assert f"| `{row}-{name}`{state} | {bad} | {hours} |" in readme, (row, name, bad)
    # One /ready check from one place is enough to end the "one event" case, and a slow /ready alone is above both read
    # latency thresholds.
    ready = [hourly[name] for name, route in api_routes.items() if route == "/ready"]
    for row in counted:
        assert all(Fraction(1, min(ready) * policy["window_hours"] + 1) < MC.alert_share(policy, rows[row]["error_budget"])
                   for policy in rows[row]["policies"].values()), row
    assert Fraction(sum(ready), per_place) > max(MC.alert_share(policy, "1/20") for policy in rows["latency-p95-read"]["policies"].values())

    # What each burn row has for a missed objective (docs/operations/slo.md) equals the printed policies: the frontend row
    # and the row without an error budget are in the list too.
    printed = _printed_policies(text)
    found = {}
    for name, alert in alerts.items():
        for condition in alert["conditions"]:
            if condition["kind"] in ("burn_rate", "uptime_burn_rate"):
                body = printed.get(f"{name}-breach")
                if body is not None:
                    found[name] = "enabled" if body.get("enabled", True) else "disabled"
                else:
                    found[name] = "no input" if condition["error_budget"] and "breach" in condition["policies"] else "none"
    assert found == MC.breach_states(package)
    assert found["panel-availability"] == "none" and "enabled" not in found.values()
    doc = MC.render_slo_doc(package)
    assert ("- no SEV-2 policy: `api-availability`, `frontend-ready-availability`, `latency-p95-read`, `latency-p95-search`,"
            " `latency-p95-answer`, `panel-availability`\n") in doc
    assert "because the row has no input: `correct-abstention`\n" in doc
    assert "- a breach policy that `--plan` prints disabled: `answer-rate`\n- a breach policy that `--plan` prints enabled: none\n" in doc
    # The rows slo.md says the report by hand does not compute.
    assert {row for row in found if row in slo_report.NOT_COMPUTED} == {"frontend-ready-availability", "correct-abstention", "panel-availability"}
    # The rows with a disabled page are named with its cost.
    disabled = [row for row in found if printed.get(f"{row}-page", {}).get("enabled") is False]
    assert f"a full failure of one of the rows with a disabled page ({', '.join(f'`{row}`' for row in disabled)}) opens at most a SEV-3 ticket" in doc


def test_check_rejects_a_runbook_severity_that_differs_from_its_alert(package, tmp_path):
    # The runbook's Severity section names its alert's severity (shadow-pipeline-faults is SEV-3; its section also
    # mentions SEV-1 for another alert, so naming SEV-2 instead of SEV-3 is the only change).
    root = _copy(tmp_path)
    _edit_text(root, "infra/cloudrun/runbooks/shadow-pipeline-faults.md", "\nSEV-3, a ticket", "\nSEV-2, a ticket")
    assert MC.check(root, package) == ["infra/cloudrun/runbooks/shadow-pipeline-faults.md: the Severity section must name SEV-3"]
    # The rule reads the Severity section only: SEV-3 elsewhere in the runbook does not satisfy it.
    path = root / "infra/cloudrun/runbooks/shadow-pipeline-faults.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nSEV-3 appears here, outside the Severity section.\n", encoding="utf-8")
    assert MC.check(root, package) == ["infra/cloudrun/runbooks/shadow-pipeline-faults.md: the Severity section must name SEV-3"]


def test_check_rejects_an_slo_row_without_its_alert(package, tmp_path):
    # Every package SLO row that names a runbook has an alert with its severity and runbook; a report-only row has none.
    entry = next(entry for entry in package.operations.slo if entry.id == "api-availability")
    message = f"SLO row api-availability needs an alert with its severity {entry.severity} and runbook {entry.runbook}"
    root = _copy(tmp_path / "removed")
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: data.update(
        alerts=[alert for alert in data["alerts"] if alert["id"] != "api-availability"]))
    problems = MC.check(root, package)
    assert message in problems and "infra/monitoring/alerts/slo.json differs from the package (run --write)" in problems, problems
    root = _copy(tmp_path / "severity")
    _edit_json(root, "infra/monitoring/alerts/slo.json", lambda data: next(
        alert for alert in data["alerts"] if alert["id"] == "api-availability").update(severity="SEV-3", notification="sev3-ticket"))
    assert message in MC.check(root, package)
    report_only = next(entry for entry in package.operations.slo if entry.runbook is None)
    root = _copy(tmp_path / "report-only")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: data["alerts"].append(
        {**data["alerts"][0], "id": report_only.id, "runbook": f"infra/cloudrun/runbooks/{report_only.id}.md"}))
    assert f"SLO row {report_only.id} is report only and has no alert" in MC.check(root, package)


def test_check_rejects_a_search_only_filter_as_a_metric(package, tmp_path):
    # A frontend diagnostic filter is search only: copied into a metric, --check fails on it.
    root = _copy(tmp_path / "metric")
    _edit_json(root, "infra/monitoring/metrics/events.json", lambda data: data["metrics"].append(
        {**data["metrics"][0], "id": "frontend-digest", "filter": 'jsonPayload.digest="<digest>"'}))
    assert "search_only 2: a search-only filter is never a metric" in MC.check(root, package)
    # A search-only entry is a frontend filter marked search only.
    root = _copy(tmp_path / "marked")
    _edit_json(root, "infra/monitoring/alerts/events.json", lambda data: data["search_only"][0].update(note="finds frontend errors"))
    assert MC.check(root, package) == ["search_only 1: a frontend diagnostic filter, marked search only"]


def test_check_rejects_a_dashboard_tile_with_an_undefined_metric(package, tmp_path):
    relative = "infra/monitoring/dashboards/operations-overview.json"
    root = _copy(tmp_path / "undefined")
    _edit_json(root, relative, lambda data: data["tiles"].append({"title": "Planted", "metrics": ["no-such-metric"]}))
    assert MC.check(root, package) == [f"{relative}: tile 'Planted' names metrics that are not defined (no-such-metric)"]
    root = _copy(tmp_path / "empty")
    _edit_json(root, relative, lambda data: data["tiles"].append({"title": "Planted", "metrics": []}))
    assert MC.check(root, package) == [f"{relative}: tile 'Planted' names metrics that are not defined (none)"]


def _registered_routes() -> set[tuple[str, str]]:
    # ROUTE_INDEX is the route list the http.request line takes its template from (app.main.log_http_request).
    from app.main import ROUTE_INDEX

    return {(method, route.path) for route in ROUTE_INDEX for method in (getattr(route, "methods", None) or ())}


def test_the_slo_route_classes_are_one_list_of_registered_routes():
    # The latency SLO metrics (monitoring_config.py) and slo_report.py select the answer and search routes by their
    # http.request route templates. Both scripts hold the same classes, and each class route is a route the application
    # registers with the method the SLO reads (POST for an answer, GET for /search): a renamed route would otherwise drop
    # out of its SLI with every check still green.
    spec = importlib.util.spec_from_file_location("slo_report_for_routes", REPO_ROOT / "scripts" / "slo_report.py")
    slo_report = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(slo_report)
    assert (slo_report.ANSWER_ROUTES, slo_report.SEARCH_ROUTE) == (MC.ANSWER_ROUTES, MC.SEARCH_ROUTE)
    routes = _registered_routes()
    assert MC.ANSWER_ROUTES and all(("POST", route) in routes for route in MC.ANSWER_ROUTES), sorted(routes)
    assert ("GET", MC.SEARCH_ROUTE) in routes
    # The answer metric's filter names exactly the class routes.
    answer = MC.SLO_SIGNALS["latency-p95-answer"]["total"]
    assert all(f'"{route}"' in answer for route in MC.ANSWER_ROUTES), answer
    # Control: a renamed route is not registered.
    assert ("POST", "/tutor/turn") not in routes and ("GET", "/searches") not in routes


def test_the_spend_cap_alert_selects_the_budget_exhausted_event():
    # AC-11-8 "Spend at cap refuses calls and alerts": the cap's one-per-window line is an alert, with a runbook.
    alerts = {alert["id"]: alert for alert in MC.read_definitions(REPO_ROOT)["event_alerts"]}
    spend = alerts["gateway-spend-cap"]
    filters = [condition["filter"] for condition in spend["conditions"]]
    assert 'jsonPayload.event="gateway.budget_exhausted"' in filters and spend["severity"] == "SEV-2"
    assert "gateway.budget_exhausted" in log_events.EVENTS and (REPO_ROOT / spend["runbook"]).is_file()


def test_every_alerting_event_of_the_observability_runbook_has_an_alert():
    # The events infra/cloudrun/observability.md says to alert on (Phases 1 to 11), each selected by an alert condition.
    expected = {
        "event": {"startup", "citations.unresolved_on_read", "tutor.ledger.append_failed", "tutor.ledger.conflict",
                  "tutor.ledger.append_deferred", "tutor.evidence.non_public_excluded", "tutor.two_pass.shadow_failed",
                  "tutor.two_pass.render_failed", "db.connect.timeout", "db.connect.keepalive_unset", "tutor.v1.checker_unavailable",
                  "tutor.v1.legacy_guard_withheld", "tutor.v1.unavailable", "gateway.budget_alert", "gateway.stopped",
                  "gateway.stop_unshared", "gateway.stop_unread", "gateway.budget_unavailable", "gateway.egress_refused",
                  "tutor.v2.on_downgraded", "gateway.retired_setting", "tutor.v2.unavailable", "v3.stop", "v3.stop_unread",
                  "v3.x5_event", "v3.gold_verified", "v3.unavailable", "ranking.stop", "gateway.budget_exhausted",
                  "gateway.rate_limit_unavailable"},
        "event_type": {"config.override", "gateway.stop_cleared", None},
        "job": {"security_log", "retention", "response_ledger"},
    }
    selected: dict[str, set] = {"event": set(), "event_type": set(), "job": set()}
    for _, filter_text in _all_filters():
        for kind, values in MC._discriminators(filter_text)[0].items():
            selected[kind].update(values)
    for kind, names in expected.items():
        assert names <= selected[kind], (kind, sorted(map(str, names - selected[kind])))


def _tutor_failure_definitions():
    definitions = MC.read_definitions(REPO_ROOT)
    alerts = [a for a in definitions["event_alerts"] if a["id"] == "claude-tutor-failures"]
    assert len(alerts) == 1
    metrics = [m for m in definitions["event_metrics"] if m["id"].startswith("claude-tutor-")]
    assert len(metrics) == 5
    return alerts[0], metrics


@pytest.mark.parametrize("event,fields,expected", [
    ("call", {"decision": "none", "reason": "error", "error": "connection"}, "call-errors"),
    ("call", {"decision": "none", "reason": "error", "error": "status_503"}, "call-errors"),
    ("call", {"decision": "none", "reason": "error", "error": "deadline"}, "call-errors"),
    ("call", {"decision": "none", "reason": "deadline"}, "call-errors"),
    ("failed", {"error": "RuntimeError"}, "internal-failures"),
    ("failed", {"reason": "recover_late_usage", "error": "ValueError"}, "internal-failures"),
    ("warmup", {"status": "failed", "error": "ImportError", "latency_ms": 250}, "warmup-failures"),
    ("settings_invalid", {"error": "ValidationError"}, "invalid-settings"),
    ("gate_closed", {"reason": "no_key"}, "gate-closed"),
    ("gate_closed", {"reason": "adapter_disabled"}, "gate-closed"),
    ("gate_closed", {"reason": "egress_not_opted_in"}, "gate-closed"),
    ("gate_closed", {}, None),
    ("gate_closed", {"reason": "unknown"}, None),
    ("gate_closed", {"reason": "expired"}, None),
    ("gate_closed", {"reason": "kill_switch"}, None),
    ("gate_closed", {"reason": "retrieval_kill_switch"}, None),
    ("call", {"decision": "none", "reason": "no_key"}, None),
    ("warmup", {"status": "ready", "latency_ms": 200}, None),
    ("warmup", {"status": "incomplete", "latency_ms": 3000}, None),
    ("call", {"decision": "answer", "reason": "claude_grounded_answer", "stop_reason": "end_turn"}, None),
    ("call", {"decision": "abstain", "reason": "model_abstained", "stop_reason": "end_turn"}, None),
    ("call", {"decision": "abstain", "reason": "refusal", "stop_reason": "refusal"}, None),
    ("call", {"decision": "none", "reason": "daily_cap"}, None),
    ("call", {"decision": "none", "reason": "principal_cap"}, None),
    ("call", {"decision": "abstain", "reason": "max_tokens"}, None),
    ("call", {"decision": "abstain", "reason": "unparsable"}, None),
    ("call", {"decision": "abstain", "reason": "no_citation"}, None),
    ("call", {"decision": "abstain", "reason": "citation_not_sent"}, None),
    ("call", {"decision": "abstain", "reason": "accounting_overrun"}, None),
    ("call", {"decision": "none", "reason": "kill_switch"}, None),
    ("call", {"decision": "none", "reason": "expired"}, None),
    ("call", {"decision": "none", "reason": "submission_closed"}, None),
])
def test_tutor_failure_filters_on_structured_log_lines(event, fields, expected):
    import logging
    from app.core.structured_logging import FIELDS, JsonLineFormatter

    alert, metrics = _tutor_failure_definitions()
    name = "claude_tutor." + event
    level = logging.WARNING if event in ("failed", "settings_invalid", "gate_closed") else logging.INFO
    record = logging.LogRecord("qcai.gateway", level, "", 0, "Synthetic tutor event", (), None)
    if event == "call":
        fields = {"mode": "grounded", **fields}
    assert fields.keys() <= log_events.EVENTS[name]
    setattr(record, FIELDS, {"event": name, **fields})
    payload = json.loads(JsonLineFormatter().format(record))
    assert payload["event"] == name and all(payload[field] == value for field, value in fields.items())

    def matches(expression):
        # Evaluate only the exact equality / OR-list grammar used by these filters.
        for clause in expression.split(" AND "):
            field, op, value = MC.CLAUSE.fullmatch(clause).groups()
            choices = MC.QUOTED.findall(value)
            assert op == "=" and choices
            quoted = [json.dumps(choice) for choice in choices]
            assert value == (quoted[0] if len(choices) == 1 else "(" + " OR ".join(quoted) + ")")
            if payload.get(field) not in choices:
                return False
        return True

    selected = [metric["id"] for metric in metrics if matches(metric["filter"])]
    assert selected == ([] if expected is None else ["claude-tutor-" + expected])
    # DI-433 counts observations only. D-06 has set no alert threshold for this event.
    alerts = int(expected not in (None, "gate-closed"))
    assert sum(matches(condition["filter"]) for condition in alert["conditions"]) == alerts


def test_tutor_failure_policies_are_api_only_and_link_the_provisional_procedure():
    alert, metrics = _tutor_failure_definitions()
    assert (alert["severity"], alert["notification"]) == ("SEV-2", "sev2-daily-digest")
    assert "provisional" in alert["origin"].lower() and "D-06" in alert["origin"]
    assert all(m["resource"] == "api" and m["kind"] == "counter" and m["labels"] == [] for m in metrics)
    assert all(c["resource"] == "api" and c["kind"] == "log_match" for c in alert["conditions"])
    gate, = [m for m in metrics if m["id"] == "claude-tutor-gate-closed"]
    assert set(gate) == {"id", "kind", "resource", "filter", "labels", "source"}
    assert "D-06" in gate["source"] and "no threshold" in gate["source"]
    assert MC._log_metric_body(gate)["filter"] == (
        'resource.type="cloud_run_revision" AND resource.labels.service_name="qcai-api" AND ' + gate["filter"]
    )
    definitions = MC.read_definitions(REPO_ROOT)
    for key in ("event_alerts", "slo_alerts_file"):
        policies = json.dumps(definitions[key])
        assert "claude_tutor.gate_closed" not in policies and gate["id"] not in policies
    filters = {m["filter"] for m in metrics if m is not gate}
    assert len(filters) == 4 and filters == {c["filter"] for c in alert["conditions"]}
    policies = MC._alert_policies(alert, {})
    assert len(policies) == 4
    assert {policy["conditions"][0]["conditionMatchedLog"]["filter"] for _, policy in policies} == {
        'resource.type="cloud_run_revision" AND resource.labels.service_name="qcai-api" AND ' + expr for expr in filters
    }
    assert alert["runbook"] == "infra/cloudrun/runbooks/claude-tutor-failures.md"
    runbook = (REPO_ROOT / alert["runbook"]).read_text(encoding="utf-8")
    for phrase in ("D-06", "provisional", "not created", "revision name", "replay-only", "daily_cap", "refusal",
                   "claude_tutor.call", "claude_tutor.failed", "claude_tutor.warmup", "claude_tutor.settings_invalid"):
        assert phrase in runbook
    guide = (REPO_ROOT / "infra/cloudrun/observability.md").read_text(encoding="utf-8")
    for phrase in ("claude_tutor.gate_closed", "no threshold", "D-06", "no_key", "adapter_disabled", "egress_not_opted_in"):
        assert phrase in runbook and phrase in guide
    for phrase in ("Do not create a new key", "MODEL_GATEWAY_DISABLED_ADAPTERS", "MODEL_EGRESS_PROVIDERS",
                   "owner's decision", "Never enable egress"):
        assert phrase in runbook
    assert "runbooks/claude-tutor-failures.md" in guide
    for metric in metrics:
        assert f"| `{metric['id']}` | `{metric['filter']}` |" in guide.splitlines()
    for phrase in ("Roll back **by revision name**", "Never restore unprotected paid dispatch",
                   "Do not increase a cap", "`principal_cap`"):
        assert phrase in runbook
    deployment = (REPO_ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    slugs = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#{1,6} (.+)$", deployment, re.M)}
    anchors = re.findall(r"\]\(\.\./deployment\.md#([^)]+)\)", runbook)
    assert anchors and set(anchors) <= slugs
