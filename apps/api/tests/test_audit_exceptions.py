"""The pip-audit advisory exceptions: scripts/check_audit_exceptions.py, and the end of P2-12-D-46.

apps/api/audit-exceptions.json lists no exception: P2-12-D-46's four orjson 3.13.0 advisories (PYSEC-2026-4403 to
PYSEC-2026-4406, no fixed release) ended before their 2026-12-24 expiry, when orjson left the API's runtime tree (the span
splitter vendored, the LangChain pins dropped, the lock regenerated). The checker stays: with no entry, every pip-audit
invocation must ignore nothing. Its checks are exercised on a planted copy of the P2-12-D-46 record, each with a control
that plants the break it exists to find.
"""

from __future__ import annotations

import copy
from datetime import date
import importlib.util
import json
from pathlib import Path
import re
import sys

import pytest
import yaml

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
LAST_DAY = date(2026, 12, 23)  # "expires" is exclusive: the grant ended at 00:00 UTC on December 24 (R82-02)
# The LangChain family, orjson and the packages only they brought in: none is in the lock or imported any more.
REMOVED_PACKAGES = re.compile(r"^(orjson|langsmith|langchain[a-z-]*|langgraph[a-z-]*)==", re.MULTILINE)

# P2-12-D-46's record as it was committed (four entries and the orjson reachability record), planted against a lock
# that still pins orjson 3.13.0: the material every check of the checker is exercised on.
PLANTED = {
    "version": 1,
    "max_window_days": 14,
    "exceptions": [
        {"id": name, "aliases": [], "package": "orjson", "version": "3.13.0", "affects": "orjson.loads or orjson.dumps",
         "recorded": RECORDED.isoformat(), "expires": EXPIRES.isoformat()} for name in IDS],
    "reachability": {"orjson": {
        "why_installed": "planted", "why_unreached": "planted", "runtime_guard": "planted",
        "forbidden_imports": ["orjson"], "forbidden_prefixes": ["langchain", "langgraph", "langsmith"],
        "allowed_imports": ["langchain_text_splitters"], "forbidden_names": ["ORJSONResponse"]}},
}
PLANTED_LOCK = LOCK_TEXT + "orjson==3.13.0 \\\n    --hash=sha256:" + "0" * 64 + "\n"


def test_no_advisory_is_excepted_since_orjson_left_the_runtime_tree():
    assert DOCUMENT["version"] == 1 and DOCUMENT["max_window_days"] == 14
    assert DOCUMENT["exceptions"] == [] and DOCUMENT["reachability"] == {}
    assert "P2-12-D-46" in DOCUMENT["about"] and "ended before its expiry" in DOCUMENT["about"]
    # The image and every CI job install the lock: no orjson, no langsmith, nothing of the LangChain family.
    assert REMOVED_PACKAGES.findall(LOCK_TEXT) == []
    assert re.search(r"(?m)^websockets==16\.1\.1 \\$", LOCK_TEXT)  # held at the release it had (requirements.txt)
    requirements = (REPO_ROOT / "apps" / "api" / "requirements.txt").read_text(encoding="utf-8")
    assert REMOVED_PACKAGES.findall(requirements) == [] and "langchain" not in requirements
    # The control: the lock as it was before the end of P2-12-D-46.
    assert REMOVED_PACKAGES.findall("langchain-core==1.4.8 \\\norjson==3.13.0 \\\nlangsmith==0.16.6 \\\n") == [
        "langchain-core", "orjson", "langsmith"]


@pytest.mark.parametrize("today", [date(2026, 12, 14), EXPIRES, date(2027, 6, 1)])
def test_the_repository_passes_on_any_date_with_no_exception(today):
    assert checker.check(today) == []


def _entries(change, lock_text: str = PLANTED_LOCK, today: date = RECORDED) -> list[str]:
    document = copy.deepcopy(PLANTED)
    change(document)
    return checker.entry_problems(document, lock_text, today)


def test_the_planted_record_holds_exactly_fourteen_utc_dates():
    accepted = [day for day in (date(2026, 12, 9 + offset) for offset in range(17))
                if checker.entry_problems(PLANTED, PLANTED_LOCK, day) == []]
    assert accepted[0] == RECORDED and accepted[-1] == LAST_DAY and len(accepted) == 14
    for today in (EXPIRES, date(2026, 12, 25)):
        assert checker.entry_problems(PLANTED, PLANTED_LOCK, today) == [
            f"{name}: expired on {EXPIRES} (today {today}); re-record it or remove it" for name in IDS]


def test_entry_controls():
    assert checker.entry_problems(PLANTED, PLANTED_LOCK, RECORDED) == []
    assert checker.entry_problems(DOCUMENT, LOCK_TEXT, RECORDED) == []

    def longer(document):
        document["exceptions"][0]["expires"] = "2027-01-10"

    assert _entries(longer) == ["PYSEC-2026-4403: a window of 31 days is longer than 14"]

    def one_day_more(document):  # moving the expiry alone by a day past the approved two weeks
        document["exceptions"][0]["expires"] = "2026-12-25"

    assert _entries(one_day_more) == ["PYSEC-2026-4403: a window of 15 days is longer than 14"]

    # The real lock pins no orjson any more: every planted entry is stale against it.
    stale = _entries(lambda document: None, lock_text=LOCK_TEXT)
    assert stale == [f"{name}: the lock pins no orjson; the entry is stale" for name in IDS]
    assert checker.entry_problems(PLANTED, PLANTED_LOCK.replace("orjson==3.13.0", "orjson==3.13.1"), RECORDED)[0].endswith(
        "is not the lock's pin (orjson==3.13.1); the entry is stale")

    # One entry: a version string equal to the pin passes; a null version is no pin, and must not equal the missing
    # lock line of a package the lock does not pin (None == None) (ORJ-03).
    def only_the_first(version):
        def change(document):
            document["exceptions"] = [dict(document["exceptions"][0], version=version)]
        return change

    assert _entries(only_the_first("3.13.0")) == []
    assert _entries(only_the_first(None), lock_text=LOCK_TEXT) == [
        "PYSEC-2026-4403: version None is not a nonempty string",
        "PYSEC-2026-4403: the lock pins no orjson; the entry is stale"]
    assert _entries(only_the_first(None)) == [
        "PYSEC-2026-4403: version None is not a nonempty string",
        "PYSEC-2026-4403: orjson==None is not the lock's pin (orjson==3.13.0); the entry is stale"]
    assert _entries(only_the_first(""), lock_text=LOCK_TEXT) == [
        "PYSEC-2026-4403: version '' is not a nonempty string",
        "PYSEC-2026-4403: the lock pins no orjson; the entry is stale"]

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

    def wrong_version(document):
        document["version"] = 2

    assert _entries(wrong_version) == ["audit exceptions: version 2 is not 1"]


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def test_the_repository_imports_nothing_of_the_langchain_family_or_orjson():
    # The planted record with no allowed import: the API image's code and the scripts import no orjson, no LangChain,
    # LangGraph or LangSmith module (the vendored splitter included) and name no ORJSONResponse.
    strict = copy.deepcopy(PLANTED)
    strict["reachability"]["orjson"]["allowed_imports"] = []
    recorder = "scripts/record_text_splitter_fixture.py"
    line = next(number for number, text in enumerate((REPO_ROOT / recorder).read_text(encoding="utf-8").splitlines(), 1)
                if '__import__("langchain_text_splitters"' in text)
    # The one reference is the fixture recorder's --record mode, which imports the package where it is still installed.
    assert checker.import_problems(strict) == [
        f"{recorder}:{line}: imports langchain_text_splitters (forbidden by the orjson exception)"]
    assert checker.import_problems(DOCUMENT) == []
    scanned = [path.relative_to(REPO_ROOT).as_posix() for path in checker._scanned_files(REPO_ROOT)]
    assert "apps/api/app/services/text_splitter.py" in scanned and "scripts/check_audit_exceptions.py" in scanned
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
    assert checker.import_problems(PLANTED, root) == [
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
    # A relative `from . import orjson` names a sibling module, not the package; a computed name is not resolved.
    assert checker.import_problems(DOCUMENT, root) == []  # no record, nothing forbidden


def test_workflow_controls():
    assert checker.workflow_problems(DOCUMENT, WORKFLOW) == []
    steps = WORKFLOW["jobs"]["api-and-evaluation"]["steps"]
    audits = [index for index, step in enumerate(steps) if str(step.get("run", "")).startswith("pip-audit ")]
    assert len(audits) == 2
    assert not any("--ignore-vuln" in str(step.get("run", "")) for job in WORKFLOW["jobs"].values()
                   for step in job.get("steps", []))
    # Entries without their flags: each audit must ignore exactly the entries, so a record alone ignores nothing.
    assert checker.workflow_problems(PLANTED, WORKFLOW) == [
        f"api-and-evaluation: pip-audit ignores [], not the exceptions {IDS}: {' '.join(checker._commands(steps[index]['run'])[0])}"
        for index in audits]

    def broken(change) -> list[str]:
        planted = copy.deepcopy(WORKFLOW)
        change(planted)
        return checker.workflow_problems(DOCUMENT, planted)

    def add_one(planted):
        step = planted["jobs"]["api-and-evaluation"]["steps"][audits[1]]
        step["run"] = step["run"].replace("--disable-pip", "--disable-pip --ignore-vuln=PYSEC-2026-4403")

    assert len(broken(add_one)) == 1 and "ignores ['PYSEC-2026-4403'], not the exceptions []" in broken(add_one)[0]

    def other_job(planted):
        planted["jobs"]["frontend"]["steps"].append({"run": "pip-audit -r x.txt --ignore-vuln PYSEC-2026-4403"})

    assert broken(other_job) == ["frontend: pip-audit ignores ['PYSEC-2026-4403'] outside api-and-evaluation"]

    def continued(planted):  # a third audit whose ignore sits on a backslash continuation line
        planted["jobs"]["api-and-evaluation"]["steps"].append(
            {"run": "pip-audit -r apps/api/requirements.lock \\\n  --ignore-vuln GHSA-zzzz-zzzz-zzzz\n"})

    assert broken(continued) == ["api-and-evaluation: pip-audit ignores ['GHSA-zzzz-zzzz-zzzz'], not the exceptions "
                                 "[]: pip-audit -r apps/api/requirements.lock --ignore-vuln GHSA-zzzz-zzzz-zzzz"]

    def wrapped(planted):  # run another way: after a cd, with an assignment, as a module, abbreviated
        planted["jobs"]["api-and-evaluation"]["steps"].append(
            {"run": "cd apps/api && FOO=1 python -m pip_audit -r requirements.lock --ignore-v GHSA-zzzz-zzzz-zzzz"})

    command = "FOO=1 python -m pip_audit -r requirements.lock --ignore-v GHSA-zzzz-zzzz-zzzz"
    assert broken(wrapped) == [f"api-and-evaluation: pip-audit abbreviates --ignore-vuln (['--ignore-v']): {command}"]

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


def test_main_exits_zero_with_no_problem_and_one_on_a_problem(capsys, monkeypatch):
    assert checker.main(["--check", "--today", "2026-12-24"]) == 0  # the old expiry date: nothing is excepted
    assert capsys.readouterr().out.strip().endswith("audit exceptions (2026-12-24): 0 problem(s)")
    monkeypatch.setattr(checker, "check", lambda today: ["planted problem"])
    assert checker.main(["--check", "--today", "2026-12-24"]) == 1
    assert capsys.readouterr().out.splitlines() == ["planted problem", "audit exceptions (2026-12-24): 1 problem(s)"]


# A clean interpreter (no pytest plugin, no conftest) installs the network guard before the first application import,
# imports the application and every worker module (including the lazily resolved names a static scan cannot follow),
# starts the application, serves /health, splits text with the vendored splitter, and runs the retention job and the
# ledger verification job on a scratch SQLite database. It reports the top-level modules loaded over all of that.
# QCAI_PROBE_PLANT=1 loads a stand-in langsmith module during start-up, the control that one is seen.
ENTRY_POINT_PROBE = """
import importlib, json, os, pkgutil, sys, types
sys.path.insert(0, os.environ["QCAI_PROBE_GUARDS"])
import network_guard
network_guard.install()
import app.main, app.workers
if os.environ.get("QCAI_PROBE_PLANT") == "1":
    sys.modules["langsmith"] = types.ModuleType("langsmith")
for info in pkgutil.iter_modules(app.workers.__path__):
    importlib.import_module("app.workers." + info.name)
app.main._initialize_database()
from fastapi.testclient import TestClient
with TestClient(app.main.app) as client:
    health = client.get("/health").status_code
from app.services.text_splitter import RecursiveCharacterTextSplitter
chunks = RecursiveCharacterTextSplitter(chunk_size=60, chunk_overlap=0).split_text("Synthetic probe text. " * 12)
from app.workers import response_ledger, retention
statuses = [retention.main(), response_ledger.main(["--coverage-since", "2026-01-01T00:00:00+00:00",
                                                    "--coverage-horizon-s", "0"])]
print(json.dumps({"health": health, "chunks": len(chunks), "statuses": statuses, "blocked": network_guard.take_blocked(),
                  "modules": sorted({name.split(".")[0] for name in sys.modules})}))
"""
FAMILY = ("langchain", "langgraph", "langsmith")


def _run_entry_point_probe(tmp_path: Path, plant: bool) -> dict:
    import os
    import subprocess

    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("LANGSMITH", "LANGCHAIN", "OPENAI", "ANTHROPIC", "PINECONE", "TEST_DATABASE"))}
    environment.update(DATABASE_URL=f"sqlite:///{(tmp_path / 'probe.db').as_posix()}", ENVIRONMENT="development",
                       PYTHONDONTWRITEBYTECODE="1", QCAI_PROBE_GUARDS=str(Path(__file__).resolve().parent),
                       QCAI_PROBE_PLANT="1" if plant else "0")
    result = subprocess.run([sys.executable, "-B", "-c", ENTRY_POINT_PROBE], cwd=REPO_ROOT / "apps" / "api",
                            env=environment, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_application_and_its_jobs_load_no_langchain_langgraph_or_langsmith_module(tmp_path):
    report = _run_entry_point_probe(tmp_path, plant=False)
    assert (report["health"], report["statuses"], report["blocked"]) == (200, [0, 0], [])
    assert report["chunks"] > 1
    loaded = set(report["modules"])
    assert "app" in loaded
    assert {name for name in loaded if name.startswith(FAMILY)} == set()


def test_the_entry_point_probe_sees_a_family_module(tmp_path):
    report = _run_entry_point_probe(tmp_path, plant=True)
    assert {name for name in report["modules"] if name.startswith(FAMILY)} == {"langsmith"}
    assert report["statuses"] == [0, 0]
