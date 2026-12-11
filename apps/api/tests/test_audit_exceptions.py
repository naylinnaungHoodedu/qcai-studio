"""The pip-audit advisory exceptions (P2-12-D-46): scripts/check_audit_exceptions.py and the test-suite advisory guard.

The exception for orjson 3.13.0 (PYSEC-2026-4403 to PYSEC-2026-4406, no fixed release) holds only while it is dated,
bound to the lock's pin, wired into exactly CI's pip-audit steps, and while no API path reaches orjson. Each check
below has a control that plants the break it exists to find.
"""

from __future__ import annotations

import copy
from datetime import date
import importlib.util
import json
from pathlib import Path
import sys

import pytest
import yaml

import advisory_guard

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("check_audit_exceptions", REPO_ROOT / "scripts" / "check_audit_exceptions.py")
checker = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("check_audit_exceptions", checker)
_spec.loader.exec_module(checker)

DOCUMENT = json.loads(checker.EXCEPTIONS_FILE.read_text(encoding="utf-8"))
LOCK_TEXT = checker.LOCK_FILE.read_text(encoding="utf-8")
WORKFLOW = yaml.safe_load(checker.CI_WORKFLOW.read_text(encoding="utf-8"))
IDS = ["PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406"]
RECORDED, EXPIRES = date(2026, 12, 10), date(2026, 12, 24)


def test_the_exceptions_are_exactly_the_four_orjson_advisories_for_two_weeks():
    entries = DOCUMENT["exceptions"]
    assert [entry["id"] for entry in entries] == IDS
    assert {(entry["package"], entry["version"], entry["recorded"], entry["expires"]) for entry in entries} == {
        ("orjson", "3.13.0", RECORDED.isoformat(), EXPIRES.isoformat())}
    assert DOCUMENT["max_window_days"] == 14  # the owner approved two weeks
    record = DOCUMENT["reachability"]["orjson"]
    assert record["forbidden_imports"] == ["orjson"]
    assert record["forbidden_prefixes"] == ["langchain", "langgraph", "langsmith"]
    assert record["allowed_imports"] == ["langchain_text_splitters"]
    assert record["forbidden_names"] == ["ORJSONResponse"]


@pytest.mark.parametrize("today", [RECORDED, date(2026, 12, 17), EXPIRES])
def test_the_repository_passes_inside_the_window(today):
    assert checker.check(today) == []


def test_the_repository_fails_the_day_after_expiry():
    problems = checker.check(date(2026, 12, 25))
    assert problems == [f"{name}: expired on {EXPIRES} (today 2026-12-25); re-record it or remove it" for name in IDS]


def _entries(change) -> list[str]:
    document = copy.deepcopy(DOCUMENT)
    change(document)
    return checker.entry_problems(document, LOCK_TEXT, RECORDED)


def test_entry_controls():
    assert checker.entry_problems(DOCUMENT, LOCK_TEXT, RECORDED) == []

    def longer(document):
        document["exceptions"][0]["expires"] = "2027-01-10"

    assert _entries(longer) == ["PYSEC-2026-4403: a window of 31 days is longer than 14"]

    def one_day_more(document):  # moving the expiry alone by a day past the approved two weeks
        document["exceptions"][0]["expires"] = "2026-12-25"

    assert _entries(one_day_more) == ["PYSEC-2026-4403: a window of 15 days is longer than 14"]

    def stale(document):
        for entry in document["exceptions"]:
            entry["version"] = "3.12.9"

    assert all("is not the lock's pin (orjson==3.13.0); the entry is stale" in problem for problem in _entries(stale))
    assert len(_entries(stale)) == 4
    assert checker.entry_problems(DOCUMENT, LOCK_TEXT.replace("orjson==3.13.0", "orjson==3.13.1"), RECORDED)[0].endswith(
        "is not the lock's pin (orjson==3.13.1); the entry is stale")

    def duplicate(document):
        document["exceptions"].append(copy.deepcopy(document["exceptions"][0]))

    assert _entries(duplicate) == ["PYSEC-2026-4403: listed twice"]

    def future(document):
        document["exceptions"][1]["recorded"] = "2026-12-11"

    assert _entries(future) == ["PYSEC-2026-4404: recorded 2026-12-11, after today 2026-12-10"]

    def backwards(document):
        document["exceptions"][2]["expires"] = "2026-12-09"

    assert _entries(backwards) == ["PYSEC-2026-4405: expires 2026-12-09 before it was recorded 2026-12-10",
                                   "PYSEC-2026-4405: expired on 2026-12-09 (today 2026-12-10); re-record it or remove it"]

    def not_an_id(document):
        document["exceptions"][3]["id"] = "orjson-bug"

    assert _entries(not_an_id) == ["audit exceptions: 'orjson-bug' is not an advisory id"]

    def extra_key(document):
        document["exceptions"][0]["owner"] = "x"

    assert _entries(extra_key)[0].startswith("audit exceptions: an entry does not have exactly the keys")

    def no_reachability(document):
        del document["reachability"]["orjson"]["runtime_guard"]

    assert len(_entries(no_reachability)) == 4

    def scan_switched_off(document):
        document["reachability"]["orjson"]["forbidden_imports"] = []

    assert _entries(scan_switched_off) == [
        f"{name}: the orjson reachability record does not forbid importing orjson" for name in IDS]

    def scan_dropped(document):
        del document["reachability"]["orjson"]["forbidden_imports"]

    assert len(_entries(scan_dropped)) == 4

    def not_a_list(document):
        document["reachability"]["orjson"]["allowed_imports"] = "langchain_core"

    assert len(_entries(not_a_list)) == 4

    def wide_window(document):
        document["max_window_days"] = 90

    assert _entries(wide_window)[0] == "audit exceptions: max_window_days 90 is not an integer from 1 to 31"


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def test_the_repository_imports_nothing_the_record_forbids():
    assert checker.import_problems(DOCUMENT) == []
    scanned = [path.relative_to(REPO_ROOT).as_posix() for path in checker._scanned_files(REPO_ROOT)]
    assert any(name.startswith("apps/api/app/") for name in scanned) and "scripts/check_audit_exceptions.py" in scanned
    assert not any("/tests/" in f"/{name}" for name in scanned)


def test_import_controls(tmp_path):
    root = _tree(tmp_path, {
        "apps/api/app/a.py": "import orjson\nfrom langchain_text_splitters import RecursiveCharacterTextSplitter\n",
        "apps/api/app/b.py": "from fastapi.responses import ORJSONResponse\n",
        "apps/api/app/c.py": "import fastapi.responses\nx = fastapi.responses.ORJSONResponse\n",
        "apps/api/app/workers/d.py": "import importlib\nm = importlib.import_module('langsmith.client')\n",
        "scripts/e.py": "from langgraph_sdk import get_client\nimport langchain.agents\nimport langchain_core\n",
        "evaluation/f.py": "__import__('langchain_openai')\n",
        "evaluation/tests/g.py": "import orjson\n",
        "apps/api/app/h.py": "from . import orjson\nfrom .responses import ORJSONResponse\n",
        "apps/api/app/i.py": "import builtins, importlib\nbuiltins.__import__('orjson')\nimportlib.import_module(name='langgraph')\n"
                             "importlib.import_module(computed)\nimport langchain_text_splitters.character\n",
    })
    assert checker.import_problems(DOCUMENT, root) == [
        "apps/api/app/a.py:1: imports orjson (forbidden by the orjson exception)",
        "apps/api/app/b.py:1: imports ORJSONResponse (forbidden by the orjson exception)",
        "apps/api/app/c.py:2: names ORJSONResponse (forbidden by the orjson exception)",
        "apps/api/app/h.py:2: imports ORJSONResponse (forbidden by the orjson exception)",
        "apps/api/app/i.py:2: imports orjson (forbidden by the orjson exception)",
        "apps/api/app/i.py:3: imports langgraph (forbidden by the orjson exception)",
        "apps/api/app/workers/d.py:2: imports langsmith.client (forbidden by the orjson exception)",
        "scripts/e.py:1: imports langgraph_sdk (forbidden by the orjson exception)",
        "scripts/e.py:2: imports langchain.agents (forbidden by the orjson exception)",
        "scripts/e.py:3: imports langchain_core (forbidden by the orjson exception)",
        "evaluation/f.py:1: imports langchain_openai (forbidden by the orjson exception)",
    ]
    # A relative `from . import orjson` names a sibling module, not the package; a computed name is the runtime test's.


def test_workflow_controls():
    assert checker.workflow_problems(DOCUMENT, WORKFLOW) == []
    steps = WORKFLOW["jobs"]["api-and-evaluation"]["steps"]
    audits = [index for index, step in enumerate(steps) if str(step.get("run", "")).startswith("pip-audit ")]
    assert len(audits) == 2

    def broken(change) -> list[str]:
        planted = copy.deepcopy(WORKFLOW)
        change(planted)
        return checker.workflow_problems(DOCUMENT, planted)

    def drop_one(planted):
        step = planted["jobs"]["api-and-evaluation"]["steps"][audits[0]]
        step["run"] = step["run"].replace(" --ignore-vuln PYSEC-2026-4406", "")

    assert len(broken(drop_one)) == 1 and "ignores ['PYSEC-2026-4403', 'PYSEC-2026-4404', 'PYSEC-2026-4405']" in broken(drop_one)[0]

    def add_one(planted):
        step = planted["jobs"]["api-and-evaluation"]["steps"][audits[1]]
        step["run"] = step["run"].replace("--disable-pip", "--disable-pip --ignore-vuln=GHSA-aaaa-bbbb-cccc")

    assert len(broken(add_one)) == 1

    def other_job(planted):
        planted["jobs"]["frontend"]["steps"].append({"run": "pip-audit -r x.txt --ignore-vuln PYSEC-2026-4403"})

    assert broken(other_job) == ["frontend: pip-audit ignores ['PYSEC-2026-4403'] outside api-and-evaluation"]

    def continued(planted):  # a second audit whose ignore sits on a backslash continuation line
        planted["jobs"]["api-and-evaluation"]["steps"].append(
            {"run": "pip-audit -r apps/api/requirements.lock \\\n  --ignore-vuln GHSA-zzzz-zzzz-zzzz\n"})

    assert broken(continued) == ["api-and-evaluation: pip-audit ignores ['GHSA-zzzz-zzzz-zzzz'], not the exceptions "
                                 f"{IDS}: pip-audit -r apps/api/requirements.lock --ignore-vuln GHSA-zzzz-zzzz-zzzz"]

    def wrapped(planted):  # run another way: after a cd, with an assignment, as a module, abbreviated
        planted["jobs"]["api-and-evaluation"]["steps"].append(
            {"run": "cd apps/api && FOO=1 python -m pip_audit -r requirements.lock --ignore-v GHSA-zzzz-zzzz-zzzz"})

    command = "FOO=1 python -m pip_audit -r requirements.lock --ignore-v GHSA-zzzz-zzzz-zzzz"
    assert broken(wrapped) == [
        f"api-and-evaluation: pip-audit abbreviates --ignore-vuln (['--ignore-v']): {command}",
        f"api-and-evaluation: pip-audit ignores [], not the exceptions {IDS}: {command}"]

    def elsewhere(planted):
        planted["jobs"]["frontend"]["steps"].append({"run": "echo audit; pip-audit -r x.txt --ignore-vuln=GHSA-q # note"})

    assert broken(elsewhere) == ["frontend: pip-audit ignores ['GHSA-q'] outside api-and-evaluation"]

    def unparsable(planted):
        planted["jobs"]["api-and-evaluation"]["steps"].append({"run": "pip-audit -r 'x.txt --ignore-vuln GHSA-q"})

    assert broken(unparsable)[0].startswith("api-and-evaluation: a run block that mentions pip-audit cannot be parsed")

    def no_audit(planted):
        planted["jobs"]["api-and-evaluation"]["steps"] = [step for index, step in enumerate(steps) if index not in audits]

    assert broken(no_audit) == ["api-and-evaluation: runs no pip-audit step"]


def test_ci_runs_the_check_once_before_both_audits():
    runs = [str(step.get("run", "")) for step in WORKFLOW["jobs"]["api-and-evaluation"]["steps"]]
    command = "python scripts/check_audit_exceptions.py --check"
    assert runs.count(command) == 1
    assert all(runs.index(command) < index for index, run in enumerate(runs) if run.startswith("pip-audit "))
    assert sum(run.count(command) for job in WORKFLOW["jobs"].values() for run in
               (str(step.get("run", "")) for step in job.get("steps", []))) == 1


def test_main_exits_one_on_a_problem_and_zero_inside_the_window(capsys):
    assert checker.main(["--check", "--today", "2026-12-12"]) == 0
    assert capsys.readouterr().out.strip().endswith("audit exceptions (2026-12-12): 0 problem(s)")
    assert checker.main(["--check", "--today", "2026-12-31"]) == 1


# --- The runtime guard -------------------------------------------------------------------------------------------------

orjson = pytest.importorskip("orjson")


def test_the_guard_is_installed_and_refuses_both_functions():
    assert advisory_guard.install() is True
    for name in advisory_guard.GUARDED:
        with pytest.raises(advisory_guard.AdvisoryReached):
            getattr(orjson, name)(b"[1]" if name == "loads" else [1])
    assert advisory_guard.take_reached() == ["orjson.dumps", "orjson.loads"]
    assert advisory_guard.take_reached() == []
    # The unguarded functions still work, so the guard, not a broken install, is what refuses.
    assert advisory_guard.original("loads")(advisory_guard.original("dumps")([1, "a"])) == [1, "a"]


def test_copies_taken_before_install_are_rebound():
    # langsmith's pytest plugin imports langsmith._internal._orjson (`from orjson import dumps, loads`) before any
    # conftest runs; install() must reach those copies too.
    import types

    planted = types.ModuleType("planted_early_orjson_user")
    planted.dumps, planted.loads = advisory_guard.original("dumps"), advisory_guard.original("loads")
    sys.modules[planted.__name__] = planted
    try:
        assert sorted(advisory_guard.rebind_loaded()) == ["planted_early_orjson_user.dumps", "planted_early_orjson_user.loads"]
        with pytest.raises(advisory_guard.AdvisoryReached):
            planted.loads(b"{}")
        assert advisory_guard.take_reached() == ["orjson.loads"]
    finally:
        del sys.modules[planted.__name__]
    assert advisory_guard.rebind_loaded() == []  # nothing in this session still holds an original
    early = sys.modules.get("langsmith._internal._orjson")
    if early is not None:
        assert early.dumps is orjson.dumps and early.loads is orjson.loads


def test_a_late_from_import_gets_the_guard():
    from orjson import dumps

    with pytest.raises(advisory_guard.AdvisoryReached):
        dumps({"a": 1})
    assert advisory_guard.take_reached() == ["orjson.dumps"]


@pytest.mark.filterwarnings("ignore:ORJSONResponse is deprecated")
def test_fastapi_orjson_response_is_guarded_and_the_app_does_not_use_it():
    from fastapi.responses import ORJSONResponse

    with pytest.raises(advisory_guard.AdvisoryReached):
        ORJSONResponse({"a": 1})
    assert advisory_guard.take_reached() == ["orjson.dumps"]
    from app.main import app

    def unwrap(value):  # FastAPI wraps defaults in a DefaultPlaceholder
        return getattr(value, "value", value)

    classes = [unwrap(app.router.default_response_class)] + [unwrap(getattr(route, "response_class", None))
                                                             for route in app.routes]
    assert ORJSONResponse not in classes and len(classes) > 10


def test_the_application_and_its_workers_load_no_langsmith_or_langgraph():
    # The runtime half of the import scan: a clean interpreter (no pytest plugin, no conftest) imports the application
    # and every worker module, including the lazily resolved names the static scan cannot follow, and reports what it
    # loaded. orjson itself is loaded (fastapi.responses imports it optionally); langsmith, which would call it from its
    # tracing client, and every LangGraph or LangChain module other than the text splitter and its langchain_core
    # dependency must not be.
    import os
    import subprocess

    probe = (
        "import importlib, pkgutil, sys\n"
        "import app.main, app.workers\n"
        "for info in pkgutil.iter_modules(app.workers.__path__):\n"
        "    importlib.import_module('app.workers.' + info.name)\n"
        "print(' '.join(sorted({name.split('.')[0] for name in sys.modules})))\n"
    )
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("LANGSMITH", "LANGCHAIN", "OPENAI", "ANTHROPIC", "PINECONE"))}
    environment.update(DATABASE_URL="sqlite:///:memory:", ENVIRONMENT="development", PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run([sys.executable, "-B", "-c", probe], cwd=REPO_ROOT / "apps" / "api", env=environment,
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-2000:]
    loaded = set(result.stdout.split())
    assert "app" in loaded and "langchain_text_splitters" in loaded
    family = {name for name in loaded if name.startswith(("langchain", "langgraph", "langsmith"))}
    assert family <= {"langchain_text_splitters", "langchain_core"}, family
