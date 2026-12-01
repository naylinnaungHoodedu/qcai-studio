"""Judge an exported web-vitals sample set against the configuration package's vitals budgets, offline (Phase 11 design
E6c-d; AC-11-1).

Run: python scripts/check_web_vitals_budget.py EXPORT.json [--package PATH]
         reads EXPORT.json and prints the verdict as JSON; exits 0 when the window passes, 1 when it does not, 2 when
         the export or the package cannot be read

The export is one JSON object: {"build": "<40 hex>", "evidence_date": "YYYY-MM-DD", "samples": [{"metric_name": "CLS",
"form_factor": "mobile", "build_sha": "<40 hex>", "value": 0.05, "day": "YYYY-MM-DD"}, ...]}. The package is the shipped
one (DEFAULT_PACKAGE_PATH) unless --package names another; it must hold operations.vitals (package v9 or later).

The rules are package v9's operations.vitals: the window is window_days consecutive days ending at the evidence date
and every one of them holds a sample; every sample is of the one build named (a sample with no build, "unknown", a CI
build "ci-<sha>" or another build fails the export: builds_per_window 1, CI builds never counted) and holds a finite
non-negative value (a NaN or an infinity, which a JSON export can carry, fails the export and is never judged); CLS, LCP and INP are
judged per form factor (desktop and mobile, both must pass) by the nearest-rank p75, sorted[ceil(0.75 n) - 1], unrounded
and strictly below the budget, on at least min_samples samples each. Samples before the window are excluded and counted.
FCP and TTFB samples are accepted and not judged. Pure: no database, no network, no subprocess; it writes nothing.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.config_package import DEFAULT_PACKAGE_PATH, ConfigPackageError, VitalsParams, load_config_package  # noqa: E402
from app.services.web_vitals_routes import nearest_rank_p75  # noqa: E402

BUILD_SHA = re.compile(r"^[0-9a-f]{40}$")
UNJUDGED = ("FCP", "TTFB")


class ExportError(ValueError):
    """The export cannot be judged at all (exit 2)."""


def _day(value: Any, where: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ExportError(f"{where} must be a date YYYY-MM-DD") from exc


def judge(export: Any, vitals: VitalsParams) -> dict:
    """The verdict on one export: {"passes": bool, "problems": [...], "cells": [...], ...}. Raises ExportError when the
    export's shape is wrong."""
    if not isinstance(export, dict) or not isinstance(export.get("samples"), list):
        raise ExportError("the export must be an object with a samples array")
    build = export.get("build")
    evidence = _day(export.get("evidence_date"), "evidence_date")
    problems: list[str] = []
    if not isinstance(build, str) or not BUILD_SHA.match(build):
        problems.append("build must be one deployed build's 40-character lowercase hex commit SHA")
    first = evidence - timedelta(days=vitals.window_days - 1)
    values: dict[tuple[str, str], list[float]] = {(metric, form): [] for metric in sorted(vitals.budgets) for form in vitals.form_factors}
    days_seen: set[date] = set()
    excluded = 0
    for index, sample in enumerate(export["samples"]):
        if not isinstance(sample, dict):
            raise ExportError(f"sample {index} is not an object")
        name, form, value = sample.get("metric_name"), sample.get("form_factor"), sample.get("value")
        day = _day(sample.get("day"), f"sample {index} day")
        if sample.get("build_sha") != build or not isinstance(build, str):
            problems.append(f"sample {index} is not of the window's build (no build, 'unknown', a CI build or another build)")
            continue
        if name in UNJUDGED and name in vitals.accepted_names:
            continue
        if (name, form) not in values:
            problems.append(f"sample {index} names an unknown metric or form factor")
            continue
        # NaN and the infinities are not values: NaN would also break the sort the p75 is read from.
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            problems.append(f"sample {index} has no finite non-negative numeric value")
            continue
        if day > evidence:
            problems.append(f"sample {index} is dated after the evidence date")
            continue
        if day < first:
            excluded += 1
            continue
        days_seen.add(day)
        values[(name, form)].append(float(value))
    missing_days = [first + timedelta(days=offset) for offset in range(vitals.window_days) if first + timedelta(days=offset) not in days_seen]
    if missing_days:
        problems.append(f"{len(missing_days)} of the {vitals.window_days} window days hold no sample (first: {missing_days[0].isoformat()})")
    cells = []
    for (metric, form), cell_values in values.items():
        budget = vitals.budgets[metric]
        p75 = nearest_rank_p75(cell_values)
        enough = len(cell_values) >= vitals.min_samples
        # Strictly below and unrounded: the stored float against the package's Decimal, compared exactly.
        within = enough and p75 is not None and p75 < budget.p75_below
        if not enough:
            problems.append(f"{metric} {form}: {len(cell_values)} samples, fewer than {vitals.min_samples}")
        elif not within:
            problems.append(f"{metric} {form}: p75 {p75!r} is not below {budget.p75_below}")
        cells.append({"metric_name": metric, "form_factor": form, "sample_count": len(cell_values), "p75_value": p75,
                      "p75_below": str(budget.p75_below), "unit": budget.unit, "provisional": budget.provisional,
                      "within_budget": within})
    return {"passes": not problems, "build": build, "evidence_date": evidence.isoformat(), "window_first_day": first.isoformat(),
            "window_days": vitals.window_days, "min_samples": vitals.min_samples, "statistic": vitals.statistic,
            "excluded_before_window": excluded, "problems": problems, "cells": cells}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export", type=Path, help="the exported samples (JSON)")
    parser.add_argument("--package", type=Path, default=DEFAULT_PACKAGE_PATH, help="the configuration package (default: the shipped one)")
    args = parser.parse_args(argv)
    try:
        package = load_config_package(args.package, governed=True)
        if package.operations is None:
            raise ConfigPackageError(f"{args.package} holds no operations.vitals block (package v9 or later)")
        export = json.loads(args.export.read_text(encoding="utf-8"))
        verdict = judge(export, package.operations.vitals)
    except (OSError, ValueError, ConfigPackageError) as exc:
        print(f"check_web_vitals_budget: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(verdict, indent=2, sort_keys=True))
    return 0 if verdict["passes"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
