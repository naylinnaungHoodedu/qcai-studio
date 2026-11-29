"""scripts/slo_report.py: each SLI per Cloud Run revision from exported log lines (Phase 11 design E19; build plan C11;
plan Phase 11 I, the SLIs Phase 12's triggers use).

Synthetic lines only, in both shapes the report reads (a line as the API writes it, and a Cloud Logging entry holding
it under jsonPayload). A canary with a burst of 5xx responses is flagged and its incumbent is not; the report names
both revisions and their commits; the latency rows are the nearest-rank p95 over their route classes; the rows the log
lines cannot hold say why. No database, no network.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path

import pytest

from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "slo_report.py"
START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
CANARY, CANARY_COMMIT = "qcai-api-00042-can", "c" * 40
INCUMBENT, INCUMBENT_COMMIT = "qcai-api-00041-inc", "a" * 40


def _load():
    spec = importlib.util.spec_from_file_location("slo_report", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SR = _load()


@pytest.fixture(scope="module")
def package():
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def _line(revision: str, commit: str, index: int, **fields) -> dict:
    """One line as app/core/structured_logging.py writes it (fields at the top level, the versions object beside them)."""
    return {"severity": "INFO", "message": "HTTP request", "logger": "qcai.api", "time": (START + timedelta(seconds=index)).isoformat(),
            "versions": {"commit": commit, "cloud_run_revision": revision, "schema_revision": "20261128_phase11_operations",
                         "config_package_version": "9.0.0", "config_package_sha256": "0" * 64, "corpus_version": "public-v1"}, **fields}


def _requests(revision: str, commit: str, *, ok: int, server_errors: int = 0, not_found: int = 0) -> list[dict]:
    lines = []
    for status, count in ((200, ok), (500, server_errors), (404, not_found)):
        for _ in range(count):
            lines.append(_line(revision, commit, len(lines), event="http.request", method="GET", route="/lessons/{slug}",
                               status=status, latency_ms=120.0))
    return lines


def test_canary_5xx_burst_is_flagged_and_the_incumbent_is_not(package, tmp_path, capsys):
    lines = _requests(INCUMBENT, INCUMBENT_COMMIT, ok=400, not_found=20) + _requests(CANARY, CANARY_COMMIT, ok=360, server_errors=40, not_found=10)
    result = SR.report(lines, package, canary=CANARY, incumbent=INCUMBENT)
    by_revision = {row["revision"]: row for row in result["revisions"]}
    canary = by_revision[CANARY]["slis"]["api-availability"]
    incumbent = by_revision[INCUMBENT]["slis"]["api-availability"]
    # 4xx lines are not eligible; the canary's 40 server errors in 400 eligible lines are 9/10 against 199/200.
    assert canary["counts"] == {"eligible": 400, "good": 360, "server_errors": 40}
    assert canary["value"] == "9/10" and canary["meets"] is False and canary["flagged"] is True
    assert canary["burn_rate"] == "20/1" and canary["page_burn"] is True  # 1/10 over the 1/200 budget, above 14.4
    assert incumbent["value"] == "1/1" and incumbent["meets"] is True and incumbent["flagged"] is False
    assert result["comparison"]["canary"]["flagged"] == ["api-availability"]
    assert result["comparison"]["incumbent"]["flagged"] == []
    # The command line exits 1 for a flagged canary and 0 when the clean revision is the canary.
    path = tmp_path / "lines.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    assert SR.main([str(path), "--canary", CANARY, "--incumbent", INCUMBENT]) == 1
    assert SR.main([str(path), "--canary", INCUMBENT, "--incumbent", CANARY]) == 0
    capsys.readouterr()
    assert SR.main([str(path), "--canary", CANARY]) == 2


def test_report_names_both_revisions_and_commits(package):
    lines = _requests(INCUMBENT, INCUMBENT_COMMIT, ok=10) + _requests(CANARY, CANARY_COMMIT, ok=10)
    # A Cloud Logging entry: the line under jsonPayload; its revision read from the resource labels when the line has none.
    entry = {"jsonPayload": {**_line("", CANARY_COMMIT, 99, event="http.request", method="GET", route="/health", status=200, latency_ms=5.0)},
             "resource": {"type": "cloud_run_revision", "labels": {"revision_name": CANARY}}, "timestamp": START.isoformat()}
    entry["jsonPayload"]["versions"] = {**entry["jsonPayload"]["versions"], "cloud_run_revision": None}
    result = SR.report(lines + [entry], package, canary=CANARY, incumbent=INCUMBENT)
    assert result["comparison"]["canary"] == {"revision": CANARY, "commits": [CANARY_COMMIT], "lines": 11, "flagged": [], "present": True}
    assert result["comparison"]["incumbent"] == {"revision": INCUMBENT, "commits": [INCUMBENT_COMMIT], "lines": 10, "flagged": [], "present": True}
    assert [(row["revision"], row["commits"]) for row in result["revisions"]] == [(INCUMBENT, [INCUMBENT_COMMIT]), (CANARY, [CANARY_COMMIT])]  # sorted by revision
    assert result["package_version"] == package.package_version and result["package_sha256"] == package.sha256
    # The window bounds the lines (inclusive start, exclusive end) and counts what it leaves out.
    bounded = SR.report(lines, package, since=START + timedelta(seconds=5), until=START + timedelta(seconds=8))
    assert bounded["window"]["lines"] == 6 and bounded["window"]["excluded"] == 14
    # A revision that served no line is reported absent, and a canary that is absent fails the command.
    missing = SR.report(lines, package, canary="qcai-api-00099-new", incumbent=INCUMBENT)
    assert missing["comparison"]["canary"] == {"revision": "qcai-api-00099-new", "commits": [], "lines": 0, "flagged": [], "present": False}


def test_latency_rows_are_the_nearest_rank_p95_of_their_route_class(package):
    lines = []
    for index in range(20):
        lines.append(_line(CANARY, CANARY_COMMIT, index, event="http.request", method="GET", route="/search", status=200, latency_ms=float(100 + index * 30)))
        lines.append(_line(CANARY, CANARY_COMMIT, index, event="http.request", method="POST", route="/qa/ask", status=200, latency_ms=1000.0))
        lines.append(_line(CANARY, CANARY_COMMIT, index, event="http.request", method="GET", route="/lessons/{slug}", status=200, latency_ms=50.0))
    slis = SR.report(lines, package)["revisions"][0]["slis"]
    # Search: 20 values 100..670; k = ceil(0.95 * 20) - 1 = 18, so the p95 is 640, above the 500 ms objective.
    assert slis["latency-p95-search"]["value"] == "640/1" and slis["latency-p95-search"]["meets"] is False
    assert slis["latency-p95-search"]["counts"] == {"requests": 20, "over_objective": 6}
    assert slis["latency-p95-answer"]["value"] == "1000/1" and slis["latency-p95-answer"]["meets"] is True
    assert slis["latency-p95-read"]["counts"]["requests"] == 20 and slis["latency-p95-read"]["meets"] is True


def test_rows_the_log_lines_cannot_hold_say_why(package):
    slis = SR.report(_requests(CANARY, CANARY_COMMIT, ok=3), package)["revisions"][0]["slis"]
    assert set(slis) == {entry.id for entry in package.operations.slo}
    for sli_id in ("frontend-ready-availability", "correct-abstention", "privacy-incidents", "panel-availability"):
        assert slis[sli_id]["computed"] is False and slis[sli_id]["reason"], sli_id
    # A row with no line in the window is computed with no value: no evidence, never a pass.
    assert slis["verification-completion"] == {**slis["verification-completion"], "computed": True, "value": None, "meets": None, "flagged": False}
