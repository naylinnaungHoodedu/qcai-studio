"""W12-18. Compare the operator instructions with the offline readers and monitoring definitions."""

import ast
from pathlib import Path
import re

import pytest

from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
from app.services.rollout import decision, records
from scripts import post_release_smoke
from test_monitoring_config import MC, _copy, _edit_json


ROOT = Path(__file__).resolve().parents[3]
BOOKS = Path("infra/cloudrun/runbooks")
EVENTS = "infra/monitoring/alerts/events.json"
ALERT = "canary-rollback"
BOOK = BOOKS / f"{ALERT}.md"
LINK = "- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md)."


def _read(path):
    return (ROOT / path).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def package():
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def _alert(root):
    alerts = MC.read_definitions(root)["event_alerts"]
    [item] = [row for row in alerts if row["id"] == ALERT]
    return item


def _section(text, heading):
    marker = "## " + heading + "\n"
    assert text.splitlines().count(marker.rstrip()) == 1
    return text.split(marker, 1)[1].split("\n## ", 1)[0].strip()


def _rows(text, header):
    assert text.splitlines().count(header) == 1
    rows = MC._table_rows(text, header)
    assert rows and all(len(row) == header.count("|") - 1 and all(row) for row in rows)
    index = {row[0]: row[1:] for row in rows}
    assert len(index) == len(rows)
    return index


def _operator_check(root):
    alert = _alert(root)
    assert "operator check" in alert["title"].lower()
    assert "PD-256" in alert["origin"] and "observability.md" in alert["origin"]
    assert alert["severity"] == "SEV-2" and alert["notification"] == "sev2-daily-digest"
    assert alert["runbook"] == BOOK.as_posix()
    assert [row["kind"] for row in alert["conditions"]] == ["external", "external"]
    assert all(set(row) == {"kind", "source", "query"} for row in alert["conditions"])
    severity = _section((root / BOOK).read_text(encoding="utf-8"), "Severity")
    assert severity.startswith("SEV-2") and "act at once" in severity.lower()
    coverage = _section((root / "infra/monitoring/README.md").read_text(encoding="utf-8"), "What the definitions cover")
    [line] = [line for line in coverage.splitlines() if ALERT in line]
    assert "two external sources" in line and "no platform policy" in line


@pytest.mark.parametrize("fault", ["missing book", "missing alert", "severity"])
def test_operator_check_has_one_matching_runbook_and_severity(package, tmp_path, fault):
    assert MC.check(ROOT, package) == []
    _operator_check(ROOT)
    root = _copy(tmp_path)
    if fault == "missing book":
        (root / BOOK).unlink()
        wanted = "does not exist"
    elif fault == "missing alert":
        _edit_json(root, EVENTS, lambda doc: doc["alerts"].remove(_alert(root)))
        wanted = "has no alert"
    else:
        _edit_json(root, EVENTS, lambda doc: next(a for a in doc["alerts"] if a["id"] == ALERT).update(severity="SEV-1"))
        wanted = "notifies"
        with pytest.raises(AssertionError):
            _operator_check(root)
    assert any(ALERT in p and wanted in p for p in MC.check(root, package))


def _plan(root, package):
    lines = MC.plan_lines(root, package)
    selected = [line for line in lines if ALERT in line]
    assert len(selected) == 2 and all(line.startswith(f"# {ALERT}: its external condition") for line in selected)
    assert any("policies create" in line and "x5-event.policy.json" in line for line in lines)


def test_external_conditions_generate_comments_only(tmp_path, package):
    root = _copy(tmp_path)
    _plan(root, package)

    def log_match(doc):
        item = next(row for row in doc["alerts"] if row["id"] == ALERT)
        item["conditions"][0] = {"kind": "log_match", "resource": "api", "filter": 'jsonPayload.event="startup"'}

    _edit_json(root, EVENTS, log_match)
    with pytest.raises(AssertionError):
        _plan(root, package)


def _causes(text):
    section = _section(text, "First 15 minutes")
    rows = _rows(section, "| Cause | Action |")
    rollback = set(records.EXTERNAL_STOPS) | set(records.ROLLBACK_ORDER) | {"operator_decision"}
    assert set(rows) == {f"`{name}`" for name in rollback}
    assert rollback == set(decision.CAUSES[:7])
    holds = section.rsplit("\n\n", 1)[1]
    assert re.findall(r"`(\w+)`", holds) == list(records.HOLD_ORDER)
    assert "hold" in holds and "rollback" in holds
    assert "website-request-success" in rows["`ot_sli_miss`"][0]


def test_rollback_rows_exclude_holds_and_follow_the_reader(monkeypatch):
    text = _read(BOOK)
    _causes(text)
    row = next(line for line in text.splitlines() if line.startswith("| `cusum_alarm`"))
    for changed in ("", row + "\n| `shared_ot_miss` | Return |"):
        with pytest.raises(AssertionError):
            _causes(text.replace(row, changed))
    monkeypatch.setattr(records, "EXTERNAL_STOPS", (*records.EXTERNAL_STOPS, "another_stop"))
    with pytest.raises(AssertionError):
        _causes(text)


def _options(source):
    return {arg.value for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
            for arg in node.args if isinstance(arg, ast.Constant)}


def _queries(conditions, scripts):
    sources = {item["query"]: item["source"] for item in conditions}
    assert set(sources) == {"python scripts/rollout_plan.py --decide STAGE", "python scripts/post_release_smoke.py --judge"}
    for query, signal in sources.items():
        _, path, option, *_ = query.split()
        source = scripts[path]
        assert option in _options(source)
        if option == "--judge":
            assert re.findall(r"exit (\d+)", signal) == [str(post_release_smoke.EXIT_FAILED)]
        else:
            assert re.findall(r"exit (\d+)", signal) == ["3", "4"]


def test_sources_match_real_options_and_smoke_failure_code():
    conditions = _alert(ROOT)["conditions"]
    scripts = {name: _read(name) for name in ("scripts/rollout_plan.py", "scripts/post_release_smoke.py")}
    _queries(conditions, scripts)
    for key, option in zip(scripts, ("--decide", "--judge"), strict=True):
        with pytest.raises(AssertionError):
            _queries(conditions, scripts | {key: scripts[key].replace(option, "--other")})
    with pytest.raises(AssertionError):
        _queries([row | {"source": row["source"].replace("exit 3", "exit 1")}
                  if "--judge" in row["query"] else row for row in conditions], scripts)


def _canary_links(root):
    required = {row["alert"] for row in MC.stop_the_line_rows(root)}
    required.update(row["id"] for row in MC.read_definitions(root)["slo_alerts_file"]["alerts"])
    linked = set()
    for path in (root / BOOKS).glob("*.md"):
        text = path.read_text(encoding="utf-8")
        if LINK in text:
            assert text.count(LINK) == 1 and _section(text, "Mitigate").splitlines()[-1] == LINK
            linked.add(path.stem)
    assert linked == required


@pytest.mark.parametrize("fault", ["missing", "moved", "extra SLO", "unrelated"])
def test_every_stop_and_slo_runbook_links_from_mitigation(tmp_path, fault):
    root = _copy(tmp_path)
    _canary_links(root)
    if fault == "extra SLO":
        _edit_json(root, "infra/monitoring/alerts/slo.json", lambda doc: doc["alerts"].append({"id": "new-slo"}))
    else:
        path = root / BOOKS / ("gateway-stop.md" if fault == "unrelated" else "provenance.md")
        text = path.read_text(encoding="utf-8").replace(LINK, "")
        if fault == "moved":
            text += "\n" + LINK
        if fault == "unrelated":
            text = text.replace("\n## Verify", LINK + "\n\n## Verify")
        path.write_text(text, encoding="utf-8")
    with pytest.raises(AssertionError):
        _canary_links(root)
