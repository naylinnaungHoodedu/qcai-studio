"""Phase 11 slice 11-C (plan C6; design E6a-d; AC-11-1 checker use): the offline checker on exports made of strict samples.

Each sample is the payload the browser's reporter sends since plan C4 (apps/frontend/src/lib/web-vitals.ts; the field set
apps/frontend/scripts/audit-lib.mjs names STRICT_VITAL_FIELDS), validated by the API's PublicWebVitalCreate, then reduced
to the export row the runbook (infra/cloudrun/deployment.md) describes. scripts/check_web_vitals_budget.py runs as the
runbook runs it, as a process: one export within budget (exit 0), one whose mobile CLS p75 is 0.104 (exit 1), and one
holding a CI build's sample, which the API accepts and the checker never counts. Synthetic exports prove the mechanism
only, never the production window.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from app.schemas import PublicWebVitalCreate

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "check_web_vitals_budget.py"
AUDIT_LIB = REPO_ROOT / "apps" / "frontend" / "scripts" / "audit-lib.mjs"
BUILD = "95336ed886c620d9a639ef0250daa99c1fcf1549"
EVIDENCE = date(2026, 12, 14)
ROUTE = "/lessons/[slug]"
PER_CELL = 210
GOOD = {"CLS": 0.05, "LCP": 1800.0, "INP": 120.0}
# web-vitals' rating thresholds: good up to the first value, poor above the second.
RATING = {"CLS": (0.1, 0.25), "LCP": (2500.0, 4000.0), "INP": (200.0, 500.0)}


def _strict_fields() -> list[str]:
    source = AUDIT_LIB.read_text(encoding="utf-8")
    block = source.split("export const STRICT_VITAL_FIELDS = Object.freeze([", 1)[1].split("]);", 1)[0]
    return re.findall(r'"([a-z_]+)"', block)


def _payload(metric: str, form: str, value: float, build: str = BUILD) -> dict:
    """The strict payload the reporter sends for one document load: the route template in route and path, the build, the
    load's form factor, the value unrounded."""
    good, poor = RATING[metric]
    rating = "good" if value <= good else "poor" if value > poor else "needs-improvement"
    return {"metric_id": f"v6-{uuid4().hex}", "metric_name": metric, "path": ROUTE, "route": ROUTE, "build_sha": build,
            "form_factor": form, "value": value, "delta": value, "rating": rating, "navigation_type": "navigate",
            "connection_type": "4g"}


def _row(payload: dict, day: date) -> dict:
    sample = PublicWebVitalCreate.model_validate(payload)
    assert not sample.is_legacy
    return {"metric_name": sample.metric_name, "form_factor": sample.form_factor, "build_sha": sample.build_sha,
            "value": sample.value, "day": day.isoformat()}


def _export(values: dict[tuple[str, str], list[float]] | None = None) -> dict:
    """PER_CELL strict samples per metric and form factor, spread over the 14 days ending at the evidence date."""
    rows = []
    for metric in ("CLS", "LCP", "INP"):
        for form in ("desktop", "mobile"):
            cell = (values or {}).get((metric, form), [GOOD[metric]] * PER_CELL)
            for index, value in enumerate(cell):
                rows.append(_row(_payload(metric, form, value), EVIDENCE - timedelta(days=index % 14)))
    return {"build": BUILD, "evidence_date": EVIDENCE.isoformat(), "samples": rows}


def _check(tmp_path: Path, export: dict) -> tuple[int, dict]:
    path = tmp_path / f"export-{uuid4().hex[:8]}.json"
    path.write_text(json.dumps(export), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), str(path)], cwd=REPO_ROOT, capture_output=True, text=True,
                            timeout=300, check=False)
    assert result.stdout.strip(), result.stderr
    return result.returncode, json.loads(result.stdout)


def test_the_strict_payload_is_the_reporter_s_field_set():
    payload = _payload("CLS", "mobile", 0.05)
    assert sorted(payload) == _strict_fields() and len(_strict_fields()) == 11
    sample = PublicWebVitalCreate.model_validate(payload)
    assert (sample.build_sha, sample.form_factor, sample.route, sample.value) == (BUILD, "mobile", ROUTE, 0.05)


def test_an_export_of_strict_samples_within_budget_exits_0(tmp_path):
    code, verdict = _check(tmp_path, _export())
    assert code == 0, verdict["problems"]
    assert verdict["problems"] == [] and verdict["build"] == BUILD and verdict["window_days"] == 14
    assert len(verdict["cells"]) == 6
    assert all(cell["within_budget"] and cell["sample_count"] == PER_CELL for cell in verdict["cells"])


def test_an_export_whose_mobile_cls_p75_is_0_104_exits_1(tmp_path):
    # Seven in ten mobile CLS samples are 0.05 and three in ten 0.104: the median is within the budget, the nearest-rank
    # p75 (sorted[ceil(0.75 n) - 1]) is 0.104, which is not below 0.1.
    low = round(PER_CELL * 0.7)
    cls_mobile = [0.05] * low + [0.104] * (PER_CELL - low)
    code, verdict = _check(tmp_path, _export({("CLS", "mobile"): cls_mobile}))
    assert code == 1
    assert verdict["problems"] == ["CLS mobile: p75 0.104 is not below 0.1"]
    cells = {(cell["metric_name"], cell["form_factor"]): cell for cell in verdict["cells"]}
    assert cells[("CLS", "mobile")]["p75_value"] == 0.104 and not cells[("CLS", "mobile")]["within_budget"]
    assert all(cell["within_budget"] for key, cell in cells.items() if key != ("CLS", "mobile"))


def test_a_ci_build_sample_is_accepted_by_the_api_and_never_counted_by_the_checker(tmp_path):
    ci_payload = _payload("LCP", "desktop", 1800.0, build=f"ci-{BUILD}")
    assert PublicWebVitalCreate.model_validate(ci_payload).build_sha == f"ci-{BUILD}"
    export = _export()
    export["samples"].append(_row(ci_payload, EVIDENCE))
    code, verdict = _check(tmp_path, export)
    assert code == 1
    assert verdict["problems"] == [f"sample {len(export['samples']) - 1} is not of the window's build (no build, 'unknown', a CI build or another build)"]
