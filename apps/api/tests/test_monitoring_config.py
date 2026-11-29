"""scripts/monitoring_config.py: monitoring as code (Phase 11 design E19; build plan C11; plan Phase 11 I and F, 13.8;
AC-11-8 "the alert definitions are linted"; exit P "SLOs, runbooks, RACI filed").

The committed definitions under infra/monitoring/ pass --check, and each rule is shown to fail on a planted copy in
tmp_path: an unregistered field, event or security detail and a denylisted field; a missing or incomplete runbook and
a runbook with no alert; a bare severity>=ERROR filter; generated files or docs/operations/slo.md that differ from the
package; a stop-the-line trigger without its row. --plan prints the gcloud commands and runs none: the module imports
no process API, and a run with every process API replaced by a recorder records no call.

Nothing here writes into the checkout or creates anything in the cloud.
"""

from __future__ import annotations

import ast
import importlib.util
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
