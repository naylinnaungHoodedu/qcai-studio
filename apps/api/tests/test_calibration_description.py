"""V1-R2-03: the calibration script describes the governed configuration it measures (the span-bearing view of the
committed manifest), not the pre-V-1 manifest. The committed record keeps the pre-V-1 string until it is next
regenerated with a package bump; --check accepts exactly that string, for governed_as_configured only."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "calibrate_abstention.py"
RECORD = REPO_ROOT / "docs" / "evaluation" / "phase2" / "calibration_record_v1.json"


def _script():
    spec = importlib.util.spec_from_file_location("calibrate_abstention_v1r203", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_the_script_writes_the_span_view_description():
    script = _script()
    source = SCRIPT.read_text(encoding="utf-8")
    assert '"governed_as_configured",\n            GOVERNED_DESCRIPTION,' in source.replace("\r\n", "\n")
    assert "span_corpus_view" in script.GOVERNED_DESCRIPTION and "no video approved" in script.GOVERNED_DESCRIPTION
    assert "zero approved" not in script.GOVERNED_DESCRIPTION


def test_check_accepts_only_the_legacy_governed_string():
    script = _script()
    committed = json.loads(RECORD.read_text(encoding="utf-8"))
    governed = next(config for config in committed["configurations"] if config["name"] == "governed_as_configured")
    assert governed["description"] == script.LEGACY_GOVERNED_DESCRIPTION

    fresh = copy.deepcopy(committed)
    next(config for config in fresh["configurations"] if config["name"] == "governed_as_configured")["description"] = (
        script.GOVERNED_DESCRIPTION)
    assert script._strip_volatile(committed) == script._strip_volatile(fresh)

    other = copy.deepcopy(committed)
    next(config for config in other["configurations"] if config["name"] == "governed_as_configured")["description"] = "x"
    assert script._strip_volatile(other) != script._strip_volatile(fresh)

    renamed = copy.deepcopy(committed)
    for config in renamed["configurations"]:
        if config["name"] != "governed_as_configured":
            config["description"] = script.LEGACY_GOVERNED_DESCRIPTION
    assert script._strip_volatile(renamed) != script._strip_volatile(committed)
