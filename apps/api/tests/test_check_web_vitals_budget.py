"""scripts/check_web_vitals_budget.py: the offline AC-11-1 checker (Phase 11 design E6c-d; build plan C9).

The checker judges an exported sample set against package v9's operations.vitals: 14 consecutive days ending at the
evidence date, each holding a sample; one 40-hex build (no NULL, "unknown", CI or other build in the export); CLS, LCP
and INP per form factor by the nearest-rank p75, unrounded and strictly below the budget, on at least 200 samples each.
Synthetic exports only: this proves the mechanism, not the production window (a deferred item recorded in the Phase 11
spec).
"""

from __future__ import annotations

from datetime import date, timedelta
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

from app.services.v3.metrics import nearest_rank
from app.services.web_vitals_routes import nearest_rank_index, nearest_rank_p75

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "check_web_vitals_budget.py"
EVIDENCE = date(2026, 12, 14)
GOOD = {"CLS": 0.05, "LCP": 1800.0, "INP": 120.0}


def _checker():
    spec = importlib.util.spec_from_file_location("check_web_vitals_budget", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _export(*, days: int = 14, count: int = 200, build: str | None = None, values: dict | None = None,
            override: dict | None = None) -> dict:
    """count samples per metric and form factor, spread over the last `days` days ending at the evidence date."""
    build = build or uuid4().hex + uuid4().hex[:8]
    values = {**GOOD, **(values or {})}
    samples = []
    for metric in ("CLS", "LCP", "INP"):
        for form in ("desktop", "mobile"):
            value = (override or {}).get((metric, form), values[metric])
            for index in range(count):
                day = EVIDENCE - timedelta(days=index % days)
                samples.append({"metric_name": metric, "form_factor": form, "build_sha": build, "value": value, "day": day.isoformat()})
    return {"build": build, "evidence_date": EVIDENCE.isoformat(), "samples": samples}


def _run(tmp_path: Path, export: dict, capsys) -> tuple[int, dict | None]:
    path = tmp_path / f"export-{uuid4().hex[:8]}.json"
    path.write_text(json.dumps(export), encoding="utf-8")
    code = _checker().main([str(path)])
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else None


def test_nearest_rank_p75_indices():
    assert [nearest_rank_index(n) for n in (1, 4, 7, 203, 207)] == [0, 2, 5, 152, 155]
    for n in range(1, 400):
        values = list(range(n, 0, -1))
        assert nearest_rank_p75(values) == nearest_rank(values, 0.75) == sorted(values)[nearest_rank_index(n)], n
    assert nearest_rank_p75([]) is None
    with pytest.raises(ValueError):
        nearest_rank_index(0)


def test_fourteen_good_days_pass(tmp_path, capsys):
    code, verdict = _run(tmp_path, _export(), capsys)
    assert code == 0 and verdict["passes"] and verdict["problems"] == []
    assert len(verdict["cells"]) == 6 and all(cell["within_budget"] and cell["sample_count"] == 200 for cell in verdict["cells"])
    assert (verdict["window_first_day"], verdict["window_days"], verdict["min_samples"]) == ("2026-12-01", 14, 200)
    # Older samples are excluded, not counted; FCP and TTFB are accepted and not judged.
    export = _export()
    export["samples"] += [{**export["samples"][0], "value": 9.0, "day": "2026-11-01"},
                          {**export["samples"][0], "metric_name": "TTFB", "value": 99999.0}]
    code, verdict = _run(tmp_path, export, capsys)
    assert code == 0 and verdict["excluded_before_window"] == 1
    # The command line itself, as CI or an operator runs it.
    path = tmp_path / "good.json"
    path.write_text(json.dumps(_export()), encoding="utf-8")
    completed = subprocess.run([sys.executable, str(SCRIPT), str(path)], cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
    assert completed.returncode == 0 and json.loads(completed.stdout)["passes"], completed.stderr


def _with_sample_build(export: dict, build: object) -> dict:
    export["samples"][5]["build_sha"] = build
    return export


@pytest.mark.parametrize(
    ("name", "export", "problem"),
    [
        ("13 days", lambda: _export(days=13), "of the 14 window days hold no sample"),
        ("too few samples", lambda: _export(count=199), "fewer than 200"),
        ("CLS 0.27", lambda: _export(override={("CLS", "mobile"): 0.27}), "CLS mobile: p75 0.27 is not below 0.1"),
        ("CLS 0.1 is not below 0.1", lambda: _export(values={"CLS": 0.1}), "p75 0.1 is not below 0.1"),
        ("INP 250", lambda: _export(values={"INP": 250.0}), "INP desktop: p75 250.0 is not below 200"),
        ("mixed builds", lambda: _with_sample_build(_export(), uuid4().hex + uuid4().hex[:8]), "is not of the window's build"),
        ("NULL build", lambda: _with_sample_build(_export(), None), "is not of the window's build"),
        ("unknown build", lambda: _with_sample_build(_export(), "unknown"), "is not of the window's build"),
        ("ci- build", lambda: (lambda e: _with_sample_build(e, "ci-" + e["build"]))(_export()), "is not of the window's build"),
        ("a CI window", lambda: (lambda e: {**e, "build": "ci-" + e["build"],
                                          "samples": [{**s, "build_sha": "ci-" + e["build"]} for s in e["samples"]]})(_export()),
         "build must be one deployed build's"),
    ],
)
def test_failing_fixtures_exit_nonzero(tmp_path, capsys, name, export, problem):
    code, verdict = _run(tmp_path, export(), capsys)
    assert code == 1 and not verdict["passes"], name
    assert any(problem in line for line in verdict["problems"]), (name, verdict["problems"])


def test_a_non_finite_value_fails_the_export_and_never_reaches_the_p75(tmp_path, capsys):
    # A JSON export can carry NaN and the infinities (json.loads reads them). NaN passed `value < 0`, counted towards
    # min_samples and broke the sort the p75 is read from, so a cell over budget could be judged within it.
    for bad in (float("nan"), float("inf")):
        export = _export()
        export["samples"][0]["value"] = bad
        code, verdict = _run(tmp_path, export, capsys)
        assert code == 1 and "sample 0 has no finite non-negative numeric value" in verdict["problems"], bad
    # The review's case: CLS mobile's true nearest-rank p75 is 0.5 (80 samples of 0.05, 120 of 0.5), with NaN samples
    # interleaved; the cell is judged over budget on its 200 real values and every NaN sample is a problem.
    export = _export()
    cell = [s for s in export["samples"] if (s["metric_name"], s["form_factor"]) == ("CLS", "mobile")]
    for index, sample in enumerate(cell):
        sample["value"] = 0.05 if index % 5 < 2 else 0.5
    nan_samples = [{**cell[index], "value": float("nan")} for index in range(0, 200, 5)]
    position = export["samples"].index(cell[0])
    for offset, sample in enumerate(nan_samples):
        export["samples"].insert(position + 3 * offset + 1, sample)
    code, verdict = _run(tmp_path, export, capsys)
    assert code == 1
    assert "CLS mobile: p75 0.5 is not below 0.1" in verdict["problems"], verdict["problems"]
    assert sum("has no finite non-negative numeric value" in line for line in verdict["problems"]) == len(nan_samples)
    cls_mobile = next(c for c in verdict["cells"] if (c["metric_name"], c["form_factor"]) == ("CLS", "mobile"))
    assert cls_mobile["sample_count"] == 200 and cls_mobile["p75_value"] == 0.5


def test_an_unreadable_export_exits_2(tmp_path, capsys):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert _checker().main([str(path)]) == 2
    path.write_text(json.dumps({"build": "x", "evidence_date": "2026-12-14"}), encoding="utf-8")
    assert _checker().main([str(path)]) == 2
