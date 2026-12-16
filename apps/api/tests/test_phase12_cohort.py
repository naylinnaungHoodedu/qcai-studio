"""PD-253 admits only the explicit development fixture, with no subject or database state."""

import ast
from io import StringIO
import json
from pathlib import Path
import sys

import pytest


@pytest.mark.parametrize("environment", ["development", "test", "staging", "production", "preview"])
@pytest.mark.parametrize("setting", ["on", "off"])
@pytest.mark.parametrize("fixture", [None, "opted-in", "declined"])
def test_phase12_only_the_enabled_development_opt_in_fixture_is_eligible(environment, setting, fixture):
    from app.services.rollout.cohort import cohort_observation

    result = cohort_observation(environment, setting, fixture)
    eligible = (environment, setting, fixture) == ("development", "on", "opted-in")
    assert result["product_opt_in"] is eligible
    assert result["disposition"] == ("eligible" if eligible else "held")
    assert set(result) == {"setting", "fixture", "product_opt_in", "disposition", "reason"}
    if environment != "development":
        assert (result["reason"], result["fixture"], result["setting"]) == ("H10, D-27", None, setting)


@pytest.mark.parametrize("value", [True, {"subject": "fixture"}, {"product_opt_in": True}, "other"])
def test_phase12_arbitrary_cohort_inputs_refuse_without_echo(value):
    from app.services.rollout.cohort import cohort_observation

    with pytest.raises(ValueError, match="^unknown synthetic cohort fixture$"):
        cohort_observation("development", "on", value)


@pytest.mark.parametrize("outcome", ["passed", "held", "rolled_back"])
def test_phase12_cohort_history_refuses_extraneous_fields_in_every_outcome(outcome):
    from test_phase12_stage_order import ORDER, _check, _record

    history = [_record(name) for name in ORDER[:3]]
    stage = history[-1]["services"][0]["stage"]
    stage["outcome"] = outcome
    stage["cohort"]["subject"] = "synthetic-extra-field"
    result = _check(history)
    assert result["problems"] and "synthetic-extra-field" not in json.dumps(result)


def test_phase12_stage_cli_offers_only_a_synthetic_cohort_and_keeps_it_separate_from_history(monkeypatch, capsys):
    from scripts import rollout_stage
    from test_phase12_stage_order import SERVICE, TARGET, _record

    for environment, eligible in (("development", True), ("production", False)):
        history = [_record(stage, environment=environment) for stage in ("shadow", "internal")]
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"stage_records": history})))
        args = ["--check-stage-order", "--environment", environment, "--stage", "opt-in-cohort",
                "--cohort-setting", "on", "--cohort-fixture", "opted-in", "--service", SERVICE,
                "--revision", TARGET["revision"], "--commit", TARGET["commit"], "--digest", TARGET["digest"]]
        assert rollout_stage.main(args) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["cohort"]["product_opt_in"] is eligible
        assert result["next_stage"] == "opt-in-cohort" and result["recorded_passes"] == ["shadow", "internal"]
        assert result["promotion_authorized"] is False


def test_phase12_cohort_component_cannot_import_consent_or_write_any_table():
    from sqlalchemy import event, inspect
    from sqlalchemy.engine import Engine
    from app.core.db import Base, engine
    from app.core.config import Settings
    from app.services.rollout import cohort

    # Keep the evaluator independent of the application and its storage and research dependencies.
    source = ast.parse(Path(cohort.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(source):
        if isinstance(node, ast.Import):
            assert all(alias.name.split(".")[0] in sys.stdlib_module_names for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in sys.stdlib_module_names
    options = Settings(_env_file=None, environment="development", rollout_cohort="on")
    before = set(inspect(engine).get_table_names()), set(Base.metadata.tables)

    def unexpected_sql(*args):
        pytest.fail("cohort evaluation issued SQL")

    event.listen(Engine, "before_cursor_execute", unexpected_sql)
    try:
        result = cohort.cohort_observation(options.environment, options.rollout_cohort, "opted-in")
        assert result["product_opt_in"] is True
        assert cohort.cohort_observation("production", options.rollout_cohort, "opted-in")["product_opt_in"] is False
    finally:
        event.remove(Engine, "before_cursor_execute", unexpected_sql)
    assert before == (set(inspect(engine).get_table_names()), set(Base.metadata.tables))


def test_phase12_rollout_modules_register_no_new_tables_in_a_fresh_interpreter(tmp_path):
    import os
    import subprocess
    from textwrap import dedent
    from scripts.phase12_harness_db import in_memory_child_environment

    api = Path(__file__).resolve().parents[1]
    check = dedent("""
        import importlib, pkgutil, sys
        sys.path[:0] = sys.argv[1:]
        from phase12_harness_db import prepare_or_exit
        prepare_or_exit()
        from sqlalchemy import Table, event
        from sqlalchemy.engine import Engine
        from app import db_models
        from app.core.db import Base
        known = set(Base.metadata.tables)
        assert known
        def storage_call(*args):
            raise AssertionError("Phase 12 module registered a table or issued SQL at import")
        event.listen(Table, "after_parent_attach", storage_call)
        event.listen(Engine, "before_cursor_execute", storage_call)
        from app.services import rollout
        for module in pkgutil.walk_packages(rollout.__path__, prefix=rollout.__name__ + "."):
            importlib.import_module(module.name)
        from app.services.rollout.cohort import cohort_observation
        assert cohort_observation("development", "on", "opted-in")["product_opt_in"]
        assert set(Base.metadata.tables) == known
    """)
    environment = in_memory_child_environment(os.environ)
    proc = subprocess.run([sys.executable, "-I", "-B", "-c", check, str(api), str(api.parents[1] / "scripts")], cwd=tmp_path,
                          env=environment, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr[-500:]
