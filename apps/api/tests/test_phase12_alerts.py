"""W12-18. Compare the operator instructions with the offline readers and monitoring definitions."""

import ast
import json
from datetime import UTC, datetime
from pathlib import Path
import re

import pytest

from app.core import log_events, phase12_settings
from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
from app.services.rollout import decision, records, rollback_freeze, stop_events
from app.services.rollout.stage_order import OrderRefused
from scripts import post_release_smoke, rollout_guard
import test_phase12_rollback_freeze as freeze_cases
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


DEPLOY = Path("infra/cloudrun/deployment.md")
OBSERVE = Path("infra/cloudrun/observability.md")
EVENT_HEADER = "| Event | Read by | Alert |"
VERDICT_HEADER = "| Verdict | Tool and exit code | Procedure |"


def _named_selections(definitions):
    metrics = {m["id"]: m["filter"] for group in (definitions["event_metrics"], definitions["slo_metrics_file"]["metrics"])
               for m in group if "filter" in m}
    references = {"metric_threshold": ("metric",), "metric_ratio_threshold": ("numerator", "denominator"),
                  "burn_rate": ("bad_metric", "total_metric")}
    selected = {}
    for alert in definitions["event_alerts"] + definitions["slo_alerts_file"]["alerts"]:
        for condition in alert["conditions"]:
            filters = [condition["filter"]] if condition["kind"] == "log_match" else []
            for key in references.get(condition["kind"], ()):
                if condition.get(key) in metrics:
                    filters.append(metrics[condition[key]])
            for expression in filters:
                names, problems = MC._discriminators(expression)
                assert not problems
                for kind in ("event", "event_type"):
                    for name in names.get(kind, ()):
                        if name is not None:  # event_type:* is a wildcard, not a name.
                            selected.setdefault(name, set()).add(alert["id"])
    return selected


def _event_table(text, definitions):
    chart = set(rollout_guard.CHART_EVENTS)
    stops = {*stop_events.STOP_EVENTS, stop_events.STOP_EVENT_TYPE}
    names = chart | stops | {"retrieval.decision"}
    rows = _rows(text, EVENT_HEADER)
    assert set(rows) == {f"`{name}`" for name in names}
    selected = _named_selections(definitions)
    absent = set()
    for name in names:
        reader, entry = rows[f"`{name}`"]
        readers = [label for group, label in ((chart, "canary chart"), (stops, "stop reader")) if name in group]
        assert reader == (" and ".join(readers) or "operator"), name
        alerts = selected.get(name, set())
        if alerts:
            assert entry == ", ".join(f"`{item}`" for item in sorted(alerts)), name
        else:
            assert entry.startswith("none — ") and entry.removeprefix("none — ").strip(), name
            absent.add(name)
    assert absent == {"ranking.alarm", "tutor.ledger.appended", "retrieval.decision"}
    assert "normal receipt" in rows["`tutor.ledger.appended`"][1]
    assert "`config-override`" in rows["`retrieval.decision`"][1]
    assert "`x5-event` through `v3.x5_event`" in rows["`ranking.alarm`"][1]
    assert "event_type:*" in text and "recorded=false" in text and "`chain-integrity`" in text


def test_named_events_and_readers_include_only_conditions_and_their_used_metrics():
    text = _read(OBSERVE)
    definitions = MC.read_definitions(ROOT)
    _event_table(text, definitions)
    line = next(row for row in text.splitlines() if row.startswith("| `ranking.alarm`"))
    for edit in ("", line.replace("none", "`sustained-cusum-alarm`")):
        with pytest.raises(AssertionError):
            _event_table(text.replace(line, edit), definitions)
    with pytest.raises(AssertionError):
        _event_table(text.replace("| `x5-event` |", "| none — uncovered |"), definitions)
    for key in ("event_metrics", "event_alerts"):
        changed = MC.read_definitions(ROOT)
        if key == "event_metrics":
            changed[key] = [item for item in changed[key] if item["id"] != "v1-latency"]
        else:
            next(row for row in changed[key] if row["id"] == "config-override")["conditions"].clear()
        with pytest.raises(AssertionError):
            _event_table(text, changed)


def _x5_filter(definitions):
    # test_ranking_units.test_lines_describing_a_transaction_s_writes_are_logged_only_when_it_commits
    # shows that the X5 event and ranking alarm leave the same transaction together.
    alert = next(row for row in definitions["event_alerts"] if row["id"] == "x5-event")
    assert alert["conditions"] == [
        {"kind": "log_match", "resource": "any", "filter": 'jsonPayload.event="v3.x5_event"'}
    ]


def test_ranking_alarm_is_covered_by_the_unrestricted_x5_event():
    definitions = MC.read_definitions(ROOT)
    _x5_filter(definitions)
    condition = next(row for row in definitions["event_alerts"] if row["id"] == "x5-event")["conditions"][0]
    condition["filter"] += ' AND jsonPayload.kind="model_change"'
    with pytest.raises(AssertionError):
        _x5_filter(definitions)


def _links(text, parent, deployment):
    targets = re.findall(r"\[[^\]\n]+\]\(([^)\n]+)\)", text)
    assert targets and len(targets) == text.count("](")
    for target in targets:
        path, marker, anchor = target.partition("#")
        assert re.fullmatch(r"(?:\.\./){0,2}(?:[\w-]+/)*[\w-]+\.md", path)
        absolute = (ROOT / parent / path).resolve()
        assert absolute.is_relative_to(ROOT / "infra") and absolute.is_file(), target
        if marker:
            assert absolute == ROOT / DEPLOY
            headings = re.findall(r"^#{1,6} (.+)$", deployment, re.M)
            assert anchor in {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}, target
    return targets


def _plan_codes(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from scripts import rollout_plan
    from test_phase12_rollback_plan import _bound_api, _call_plan

    packet, scope, manifest = _bound_api(tmp_path)

    def decide(data, target=manifest, *, operator=False):
        return _call_plan(monkeypatch, capsys, data, scope, target, operator=operator)[0]

    rollback = (decide(packet, operator=True), decide(packet, tmp_path / "missing.json", operator=True),
                decide({k: v for k, v in packet.items() if k != "ready"}), decide(packet), decide(b"{"))

    def admission(verdict):
        answer = SimpleNamespace(decision=verdict, causes=[verdict], breached={}, problems=[], record=None, warnings=[])
        return rollout_plan._admission_plan(SimpleNamespace(admit="internal"), answer)[0]

    with monkeypatch.context() as patch:
        patch.setattr(rollout_plan, "_admit", Mock(side_effect=OSError))
        unreadable = rollout_plan.main(["--admit", "internal"])
        capsys.readouterr()
    return rollback, (admission("refused"), admission("admitted"), unreadable)


def _stage_codes(monkeypatch, capsys):
    from io import StringIO
    import sys
    from scripts import rollout_stage
    from test_phase12_rollback_plan import _guard_args, _stage_input

    def run(tool, args, packet):
        monkeypatch.setattr(sys, "stdin", StringIO(packet))
        code = tool.main(args)
        capsys.readouterr()
        return code

    def check(outcome):
        monkeypatch.setattr(rollout_guard, "_check_window", lambda *_, **kwargs: {"decision": outcome})
        return run(rollout_guard, ["--check-canary-window", *_guard_args()[1:]], "{}")

    hold = check("hold")
    assert hold == check("rollback")
    args, valid = _stage_input("--check")
    stage = run(rollout_stage, args, "{}"), run(rollout_stage, args, valid.decode())

    def freeze(files):
        args = ["--check-freeze", "--action", "canary", "--service", freeze_cases.SERVICE,
                "--records-tree", freeze_cases._pin(files)]
        return run(rollout_stage, args, json.dumps({"record_files": files}))

    first = freeze_cases._event(1)
    return (hold, check("pass")), stage, (freeze(first | freeze_cases._event(3, release=3)), freeze(first))


def _report_codes(tmp_path, monkeypatch, capsys):
    import test_phase12_recommission_check as reports

    with monkeypatch.context() as patch:
        data, scope, _, args, _, _ = reports._setup(patch, tmp_path)

        def report(packet):
            return reports._command(patch, capsys, args, packet, now=scope["now"])[0]

        return report({k: v for k, v in data.items() if k != "ready"}), report(data), report(b"{")


def _sample_codes(tmp_path, monkeypatch, capsys):
    import test_phase12_corpus_refresh as corpus
    import test_phase12_x6_audit as audit
    from scripts import phase12_packet, rollout_drill

    def unreadable(tool, *args):
        def fail(*args):
            raise phase12_packet.Unreadable("input")

        with monkeypatch.context() as patch:
            patch.setattr(phase12_packet, "read_file", fail)
            patch.setattr(phase12_packet, "read_stdin", fail)
            patch.setattr(rollout_drill, "rehearse", fail)
            result = tool.main(list(args))
            capsys.readouterr()
            return result

    covered, empty = (audit.judged(monkeypatch, change)[0] for change in (audit.nothing, audit.empty))
    x6 = covered, empty, unreadable(audit.command, "--check")
    refresh = (corpus.refresh.plan(corpus.OLD, corpus.NEW)[0], corpus.refresh.plan(corpus.OLD, corpus.OLD)[0],
               unreadable(corpus.refresh, "--plan", "--from-manifest", "old", "--to-manifest", "new"))
    monkeypatch.setattr(phase12_packet, "now", lambda: corpus.NOW)
    export = corpus.small_export(corpus.built_spans()[:1])
    clean = corpus.citations.check(export)[0]
    corpus._other_text(export)
    citations = clean, corpus.citations.check(export)[0], unreadable(corpus.citations, "--environment", "development")

    # Exercise the offline result reader only. Never inject a drill fault into the pytest database.
    sample = json.loads(rollout_drill.SAMPLE.read_bytes())
    match = rollout_drill._result(sample, "check")[0]
    changed = tmp_path / "drift.json"
    changed.write_bytes(b"drift")
    monkeypatch.setattr(rollout_drill, "SAMPLE", changed)
    drift = rollout_drill._result(sample, "check")[0]
    sample["control"]["repeated"] = False
    sample["state"] = "failed"
    drill = match, drift, rollout_drill._result(sample, "check")[0], unreadable(rollout_drill, "--check")
    return x6, refresh, citations, drill


def _procedures(text, deployment, book, expected):
    rows = _rows(text, VERDICT_HEADER)
    assert rows.keys() == expected.keys()
    assert "Exit 2 indicates incorrect arguments or a refused harness database." in text
    for source in (deployment, book):
        assert "fresh live traffic export and repeat `--decide`" in source
        assert "until the tagged `/health` responses of both revisions confirm the same mode" in source
        assert "with approval for that revision, and with the same manual checks as below" in source
        assert "Only the project owner may act outside that release or without the required approval" in source
    for name, (tool, link) in rows.items():
        command, target, codes = expected[name]
        assert tool.startswith(f"`{command}` "), name
        # Codes follow the order of outcomes in the row, including repetitions. A set would hide swaps.
        assert tuple(map(int, re.findall(r"\b\d+\b", tool))) == codes, name
        assert _links(link, OBSERVE.parent, deployment) == [target], name
    assert "exit 1 for both hold and rollback" in rows["Canary check"][0]
    assert "`decision`" in rows["Canary check"][0] and "`--decide`" in rows["Canary check"][0]
    links = _links(book, BOOKS, deployment)
    assert {"../deployment.md#rollback", "../../monitoring/stop-the-line.md", "../FREEZE.md",
            "../deployment.md"} <= set(links)
    assert links.count("../deployment.md#rollback") == 2
    assert "must not delay an approved return by name" in deployment
    assert "remains a rollback trigger even if `--decide` holds" in deployment


def test_verdict_and_runbook_links_resolve_and_canary_exit_one_is_ambiguous(tmp_path, monkeypatch, capsys):
    rollback, admission = _plan_codes(tmp_path, monkeypatch, capsys)
    with monkeypatch.context() as local:
        window, stage, freeze = _stage_codes(local, capsys)
    report = _report_codes(tmp_path, monkeypatch, capsys)
    x6, refresh, citations, drill = _sample_codes(tmp_path, monkeypatch, capsys)
    smoke = (post_release_smoke.EXIT_FAILED, post_release_smoke.EXIT_REFUSED,
             post_release_smoke.EXIT_OK, post_release_smoke.EXIT_UNREADABLE)
    corpus = "deployment.md#corpus-refresh-and-stored-citations-w12-13-pd-263"
    expected = {
        "Rollback decision": ("rollout_plan.py --decide", "runbooks/canary-rollback.md", rollback),
        "Failed smoke": ("post_release_smoke.py --judge", "runbooks/canary-rollback.md", smoke),
        "Canary check": ("rollout_guard.py --check-canary-window", "deployment.md#decide-the-current-stage-offline", window),
        "Refused admission": ("rollout_plan.py --admit", "deployment.md#admission-to-the-next-stage-w12-05", admission),
        "Stage record check": ("rollout_stage.py --check", "deployment.md#verify-the-committed-history-offline", stage),
        "Freeze": ("rollout_stage.py --check-freeze", "deployment.md#freeze-after-two-rollbacks", freeze),
        "Re-commissioning check": ("recommission_check.py --report", "deployment.md#re-commissioning-check-w12-10-w12-11", report),
        "X6 audit": ("x6_quarterly_audit.py", "deployment.md#quarterly-x6-audit-w12-12-ac-12-5", x6),
        "Corpus refresh": ("corpus_refresh.py", corpus, refresh),
        "Stored citations": ("check_citations_resolvable.py", corpus, citations),
        "Fault drill": ("rollout_drill.py --check", "deployment.md#fault-drills-in-ci-w12-17", drill),
    }
    text, deployment, book = map(_read, (OBSERVE, DEPLOY, BOOK))
    _procedures(text, deployment, book, expected)
    for name, (tool, link) in _rows(text, VERDICT_HEADER).items():
        row = f"| {name} | {tool} | {link} |"
        assert text.count(row) == 1
        first, second, *_ = expected[name][2]
        swap = {str(first): str(second), str(second): str(first)}
        changed = re.sub(r"\b\d+\b", lambda m: swap.get(m[0], m[0]), tool)
        wrong = "deployment.md#rollback"
        for fault in (row.replace(tool, changed), row.replace(expected[name][1], wrong)):
            with pytest.raises(AssertionError, match=name):
                _procedures(text.replace(row, fault), deployment, book, expected)
    with pytest.raises(AssertionError):
        _procedures(text, deployment.replace("### Freeze after two rollbacks", "### Renamed"), book, expected)
    for link, wrong in (("#rollback)", "#missing)"), ("../FREEZE.md", "../deployment.md"),
                        ("../../monitoring/stop-the-line.md", "../deployment.md")):
        with pytest.raises(AssertionError):
            _procedures(text, deployment, book.replace(link, wrong), expected)
    with pytest.raises(AssertionError):
        _procedures(text.replace("exit 1 for both hold and rollback", "exit 1 for hold"), deployment, book, expected)


def _phase12_tables(text):
    [_, section] = text.split("\n## Phase 12 ")
    headers = []
    width = None
    for line in section.split("\n## ", 1)[0].splitlines():
        if not line.startswith("|"):
            width = None
            continue
        columns = re.split(r"(?<!\\)\|", line)
        assert columns[0] == columns[-1] == "" and all(cell.strip() for cell in columns[1:-1])
        if width is None:
            headers.append(line)
            width = len(columns)
        assert len(columns) == width, "uneven rollout table"
    assert EVENT_HEADER in headers and VERDICT_HEADER in headers


def test_phase12_table_widths_exclude_escaped_pipes():
    text = _read(OBSERVE)
    _phase12_tables(text)
    _phase12_tables(text + "\n## Another section\n| Outside | Scope |\n| a | b | c |")
    for header in (EVENT_HEADER, VERDICT_HEADER):
        row = text.split(header + "\n")[1].splitlines()[1]
        _phase12_tables(text.replace(row, row[:-1] + r"\| example |"))
        with pytest.raises(AssertionError, match="uneven rollout table"):
            _phase12_tables(text.replace(row, row + " extra |"))


def _book_codes(text, planned, unsafe):
    signal = _section(text, "Signal")
    assert re.findall(r"`rollout_plan.py --decide` returns exit (\d+) or (\d+)\.", signal) == [
        (str(planned), str(unsafe))]
    assert re.findall(r"`post_release_smoke.py --judge` returns exit (\d+)\.", signal) == [
        str(post_release_smoke.EXIT_FAILED)]
    labels = re.findall(r"^- Exit (\d+)([^.]*?)\.", _section(text, "Mitigate"), re.M)
    assert labels == [(str(planned), " with a plan"), (str(planned), " with an empty plan"),
                      (str(unsafe), " with an unsafe target"), (str(unsafe), " with incomplete evidence")]
    first = _section(text, "First 15 minutes")
    assert "`--operator-rollback`" in first and "`record.stop_basis`" in first
    assert "`versions.cloud_run_revision`" in first and "`sustained_cusum_alarm`" in first
    assert "remains a rollback trigger" in signal and "without a failed smoke" in signal
    assert "immediately before" in _section(text, "Mitigate")
    assert "`/health`" in _section(text, "Verify")


def test_failed_smoke_survives_a_hold_in_the_operator_procedure(tmp_path, monkeypatch, capsys):
    from test_phase12_rollback_plan import _bound_api, _call_plan

    packet, scope, manifest = _bound_api(tmp_path)
    packet["smoke"]["out_of_scope"]["cited"] = 1
    planned, known = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert planned == 3 and known["cause"] == "smoke_failed" and known["plan"]
    health = packet.pop("health")
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == planned and result["cause"] == "smoke_failed" and result["plan"] == known["plan"]
    packet["health"] = health
    health["body"]["claude_tutor"] = "grounded"  # A known difference, not a lost answer.
    held, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert held == 1 and result["cause"] == "evidence_missing" and not result["plan"]
    assert any("smoke: other_candidate: tutor_mode" in reason for reason in result["problems"])
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest, operator=True)
    assert code == planned and result["cause"] == "operator_decision" and result["plan"] == known["plan"]
    unsafe, result = _call_plan(monkeypatch, capsys, packet, scope, tmp_path / "missing.json", operator=True)
    assert unsafe == 4 and not result["plan"] and result["record"] is None

    text = _read(BOOK)
    _book_codes(text, planned, unsafe)
    for old, new in (("exit 3 or 4", "exit 4 or 3"), ("--judge` returns exit 3", "--judge` returns exit 1"),
                     ("Exit 3 with a plan", "Exit 4 with a plan"), ("Exit 4 with an unsafe", "Exit 3 with an unsafe")):
        with pytest.raises(AssertionError):
            _book_codes(text.replace(old, new), planned, unsafe)


def _switch_table(text):
    rows = _rows(text, "| Switch | Safe value | What stops | How to confirm |")
    assert rows.keys() == {f"`{key}`" for key in phase12_settings.KILL_SWITCHES}
    details = log_events.SECURITY_EVENT_TYPES["config.override"]
    active = set()
    for name, switch in phase12_settings.KILL_SWITCHES.items():
        values, effect, evidence = rows[f"`{name}`"]
        assert values == " or ".join(f"`{value}`" for value in switch.safe_values)
        assert effect.strip()
        keys = {name.lower() + "_" + v for v in switch.safe_values} & details
        if keys:
            [key] = keys
            assert f"`{key}`" in evidence and "`config.override`" in evidence
            active.add(name)
        else:
            assert evidence == "No startup line for the safe value. Compare revision settings by name."
    assert active == {"RETRIEVAL_KILL_SWITCH"}


def test_stop_switch_values_and_startup_evidence_match_the_inventory(monkeypatch):
    text = _read(DEPLOY)
    _switch_table(text)
    row = next(line for line in text.splitlines() if line.startswith("| `TUTOR_CLAUDE_MODE` |"))
    with pytest.raises(AssertionError):
        _switch_table(text.replace(row, row.replace("No startup line", "A startup line")))
    monkeypatch.setitem(phase12_settings.KILL_SWITCHES, "EXTRA_SWITCH", phase12_settings.KILL_SWITCHES["TUTOR_CLAUDE_MODE"])
    with pytest.raises(AssertionError):
        _switch_table(text)


def _clearance(text, sample):
    section = text.split("### Freeze after two rollbacks\n", 1)[1]
    fields = _rows(section, "| Clearance field | Required value |")
    assert {f"`{key}`" for key in sample} == fields.keys()
    for name in ("kind", "owner_role"):
        assert f"`{sample[name]}`" in fields[f"`{name}`"][0]
    [filename] = re.findall(r"`([^`\n]+\.freeze-clearance)`", section)
    assert f"(../../docs/evaluation/phase12/{filename})" in section
    assert "rollout_stage.py --check-freeze --service" in section
    assert "--action canary --records-tree" in section
    assert '{"record_files": {...}}' in section
    assert "Exit 1 with `frozen` null or absent" in section
    files = freeze_cases._event(1) | freeze_cases._event(3, release=3)

    def assess():
        history = rollback_freeze.committed_history(files, freeze_cases._pin(files), datetime(2026, 11, 2, tzinfo=UTC))
        return rollback_freeze.assess_freeze(history, sample["service"])

    before = assess()
    assert before["frozen"] is True and before["trigger_record"] == "2026-11-01T000003Z.json"
    files[filename] = json.dumps(sample)
    assert assess()["frozen"] is False, "clearance did not lift the freeze"


def test_documented_clearance_reopens_only_the_named_service_and_trigger():
    text = _read(DEPLOY)
    sample = json.loads(_read(freeze_cases.SAMPLES / freeze_cases.CLEAR))
    _clearance(text, sample)
    with pytest.raises(AssertionError):
        _clearance(text.replace("| `clears` |", "| `omitted` |"), sample)
    with pytest.raises(AssertionError, match="clearance did not lift"):
        _clearance(text, sample | {"clears": "2026-11-01T000001Z.json"})
    with pytest.raises(AssertionError):
        _clearance(text.replace("null or absent", "null"), sample)
    with pytest.raises(OrderRefused):
        _clearance(text.replace(freeze_cases.CLEAR, "2026-11-01T00:00:04Z.freeze-clearance"), sample)


def _public_copy(text):
    assert MC.PROJECT.lower() not in text.lower()
    assert not re.search(r"(?i)@|https?://|www\.|\b(?:\d{1,3}\.){3}\d{1,3}\b|\bgcloud\b", text)
    assert not re.search(r"(?i)\b(?:is|are|now|already)\s+(?:live|deployed|active|paging|running in production)\b", text)
    assert not re.search(r"(?i)\b(?:is|are) (?:enabled|created) (?:in|on) (?:the )?(?:cloud|platform)\b", text)
    # These two paths identify fields on an observation and a decision, not event names.
    fields = {"versions.cloud_run_revision", "record.stop_basis"}
    known = set(log_events.EVENTS) | set(log_events.SECURITY_EVENT_TYPES)
    for name in re.findall(r"\b[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+\b", text):
        if not name.endswith((".py", ".md", ".json", ".freeze")):
            assert name in known or name in fields, "unregistered event"


def test_additions_name_only_registered_events_and_make_no_live_claim():
    alert = json.dumps(_alert(ROOT))
    coverage = _section(_read("infra/monitoring/README.md"), "What the definitions cover")
    [bullet] = [line for line in coverage.splitlines() if ALERT in line]
    text = "\n".join((_read(BOOK), alert, LINK, bullet,
                       _read(OBSERVE).split("### Signals during a canary\n", 1)[1].split("\n## ", 1)[0],
                       _read(DEPLOY).split("### Stop switches\n", 1)[1].split("\n## ", 1)[0]))
    _public_copy(text)
    for fault in ("rollout.smoke_failed", MC.PROJECT, "192.0.2.1", "the alert is active"):
        with pytest.raises(AssertionError):
            _public_copy(text + "\n" + fault)
