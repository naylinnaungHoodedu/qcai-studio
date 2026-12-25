"""Standalone Phase 12 programs must select a disposable SQLite target before application imports."""

import ast
import os
from pathlib import Path
import subprocess
import sys
from textwrap import dedent

import pytest


ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
ENTRY_POINTS = ("check_schema_window.py", "export_request_counts.py", "post_release_smoke.py", "recommission_check.py",
                "rollout_drill.py", "rollout_guard.py", "rollout_plan.py", "rollout_stage.py")
MEMORY = "sqlite:///:memory:"


def test_phase12_each_standalone_rollout_entry_has_a_fresh_process_database_probe():
    found = set()
    for path in SCRIPTS.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "rollout" not in source and "phase12_settings" not in source:
            continue
        tree = ast.parse(source)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
                imports.update(f"{node.module}.{alias.name}" for alias in node.names)
        if any(name == "app.core.phase12_settings" or name == "app.services.rollout"
               or name.startswith("app.services.rollout.") for name in imports):
            found.add(path.name)
    assert found == set(ENTRY_POINTS)


def _url(path):
    return "sqlite:///" + path.as_posix()


def _probe_cli(tmp_path, entry, database, test_database, expected):
    # This hook stops even an unguarded binary before its first application import can bind an engine.
    code = dedent("""
        import io, os, runpy, sys
        path, expected = sys.argv[1:3]
        seen = []
        class CheckBeforeImport:
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "app" or fullname.startswith("app."):
                    assert expected != "refuse", "application import reached for a refused database"
                    assert os.environ.get("DATABASE_URL") == expected, "DATABASE_URL was not selected before app import"
                    assert os.environ.get("TEST_DATABASE_URL") == expected, "TEST_DATABASE_URL was not selected before app import"
                    seen.append(fullname)
        sys.meta_path.insert(0, CheckBeforeImport())
        sys.stdin = io.StringIO('{"stage_records":[]}')
        sys.argv = [path] + sys.argv[3:]
        try:
            runpy.run_path(path, run_name="__main__")
        except SystemExit as stop:
            if expected == "refuse":
                assert stop.code == 2 and not seen, "expected an explicit pre-import refusal"
            else:
                assert stop.code == 0 and seen, "successful probe must reach an application import"
        else:
            raise AssertionError("CLI did not finish through its normal entry point")
    """)
    env = dict(os.environ)
    for key in ("DATABASE_URL", "TEST_DATABASE_URL"):
        env.pop(key, None)
    if database is not None:
        env["DATABASE_URL"] = database
    if test_database is not None:
        env["TEST_DATABASE_URL"] = test_database
    env.update(TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path))
    args = {
        "check_schema_window.py": ["fingerprint"],
        "export_request_counts.py": ["--help"],
        "post_release_smoke.py": ["--check"],
        "recommission_check.py": ["--help"],
        "rollout_drill.py": ["--help"],
        "rollout_guard.py": ["--help"],
        "rollout_plan.py": ["--help"],
        "rollout_stage.py": ["--check-stage-order", "--service", "qcai-api", "--revision", "qcai-api-00001-new",
                             "--commit", "a"*40, "--digest", "sha256:" + "b"*64, "--environment", "development"],
    }[entry]
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(SCRIPTS / entry), expected, *args],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr[-900:]


@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("mode", ["unset", "memory", "scratch", "test-only", "repository", "test-repository"])
def test_phase12_standalone_entry_selects_scratch_and_refuses_checkout_before_any_app_import(tmp_path, entry, mode):
    safe = _url(tmp_path / "disposable.db")
    # Model a linked worktree inside a permitted temp root. Never use the real developer database for a refusal test.
    repo = tmp_path / "worktree"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: fixture\n", encoding="utf-8")
    forbidden = _url(repo / "data.db")
    cases = {"unset": (None, None, MEMORY), "memory": (MEMORY, None, MEMORY),
             "scratch": (safe, None, safe), "test-only": (None, safe, safe),
             "repository": (forbidden, MEMORY, "refuse"), "test-repository": (MEMORY, forbidden, "refuse")}
    _probe_cli(tmp_path, entry, *cases[mode])
    assert not (repo / "data.db").exists()


@pytest.mark.parametrize("case", ["checkout", "relative", "dot-dot", "uri", "outside", "url-with-options",
                                  "non-sqlite", "repository-root", "hard-link"])
def test_phase12_harness_rejects_unsafe_paths_without_opening_them(tmp_path, case):
    from scripts.phase12_harness_db import HarnessDatabaseError, safe_database_urls

    repo = tmp_path / "repo"
    scratch = tmp_path / "scratch"
    repo.mkdir()
    scratch.mkdir()
    (repo / ".git").mkdir()
    marker = repo / "data.db"
    marker.write_bytes(b"synthetic fixture")
    if case == "hard-link":
        os.link(marker, scratch / "alias.db")
    url = {"checkout": _url(ROOT / "apps/api/unused-harness-fixture.db"), "relative": "sqlite:///data.db",
           "dot-dot": _url(scratch / ".." / "repo" / "data.db"), "repository-root": _url(repo / "data.db"),
           "uri": "sqlite:///file:data.db?uri=true", "outside": _url(tmp_path.parent / "outside.db"),
           "url-with-options": _url(scratch / "data.db") + "?mode=rwc",
           "non-sqlite": "postgresql://127.0.0.1/synthetic", "hard-link": _url(scratch / "alias.db")}[case]
    root = tmp_path if case in {"checkout", "dot-dot", "repository-root"} else scratch
    with pytest.raises(HarnessDatabaseError):
        safe_database_urls({"DATABASE_URL": url}, scratch_root=root)
    assert marker.read_bytes() == b"synthetic fixture"


def test_phase12_harness_accepts_memory_and_canonical_disposable_files(tmp_path):
    from scripts.phase12_harness_db import safe_database_urls

    target = _url(tmp_path / "new.db")
    assert safe_database_urls({}, scratch_root=tmp_path) == (MEMORY, MEMORY)
    assert safe_database_urls({"DATABASE_URL": target}, scratch_root=tmp_path) == (target, target)
    assert safe_database_urls({"TEST_DATABASE_URL": target}, scratch_root=tmp_path) == (target, target)
    assert not (tmp_path / "new.db").exists()


def test_phase12_guard_refuses_to_run_after_application_import(monkeypatch):
    from scripts.phase12_harness_db import HarnessDatabaseError, prepare_harness_database

    monkeypatch.setitem(sys.modules, "app.synthetic_phase12_probe", object())
    with pytest.raises(HarnessDatabaseError, match="before"):
        prepare_harness_database()


def test_phase12_harness_resolves_a_scratch_alias_before_selecting_the_database(tmp_path):
    from scripts.phase12_harness_db import HarnessDatabaseError, safe_database_urls

    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    repo.mkdir()
    (repo / ".git").mkdir()
    scratch.mkdir()
    alias = scratch / "alias"
    if os.name == "nt":
        # A junction exercises Windows path resolution without requiring elevation for a symlink.
        import _winapi
        _winapi.CreateJunction(str(repo), str(alias))
    else:
        alias.symlink_to(repo, target_is_directory=True)
    with pytest.raises(HarnessDatabaseError, match="repository"):
        safe_database_urls({"DATABASE_URL": _url(alias / "state.db")}, scratch_root=tmp_path)
    assert not (repo / "state.db").exists()


def test_phase12_harness_refuses_a_scratch_wal_linked_to_another_file(tmp_path):
    from scripts.phase12_harness_db import HarnessDatabaseError, safe_database_urls

    data = tmp_path / "synthetic-file"
    data.write_bytes(b"synthetic")
    os.link(data, tmp_path / "state.db-wal")
    with pytest.raises(HarnessDatabaseError, match="sidecar"):
        safe_database_urls({"DATABASE_URL": _url(tmp_path / "state.db")}, scratch_root=tmp_path)


def test_phase12_child_uses_memory_on_postgres_legs_and_never_masks_a_repository_target(tmp_path):
    from scripts.phase12_harness_db import HarnessDatabaseError, in_memory_child_environment

    parent = {"DATABASE_URL": "postgresql+pg8000://127.0.0.1/disposable", "TEST_DATABASE_URL": MEMORY}
    assert in_memory_child_environment(parent) == {"DATABASE_URL": MEMORY, "TEST_DATABASE_URL": MEMORY}
    (tmp_path / ".git").mkdir()
    parent["TEST_DATABASE_URL"] = _url(tmp_path / "state.db")
    with pytest.raises(HarnessDatabaseError, match="repository"):
        in_memory_child_environment(parent)
