"""Check the advisory exceptions the pip-audit steps ignore (first recorded by P2-12-D-46; none at present).

apps/api/audit-exceptions.json lists each advisory that CI's pip-audit steps pass with --ignore-vuln: one advisory of one
package version with no fixed release, the date it was recorded and the date it expires. This check fails (exit 1) when:

- an entry has expired (the run's UTC date is on or after its "expires": the grant runs from 00:00 UTC on "recorded"
  to 00:00 UTC on "expires", exclusive, so a 14-day window passes on 14 UTC dates), or its window from "recorded" to
  "expires" is longer than "max_window_days" (an exception is renewed only by a new dated record, never by moving the
  expiry alone);
- its version is not a nonempty string, or its package is not pinned at that version in apps/api/requirements.lock
  (the lock pins no such package, or the lock moved: the entry is stale and must be removed, or re-recorded against
  the new version);
- the package's reachability record does not forbid importing the package itself, or a module of the API image or of
  the repository's scripts imports a module, or names an attribute, that the record forbids (forbidden_imports,
  forbidden_prefixes less allowed_imports, forbidden_names; the record's argument is that no API path reaches the
  affected code). Imports whose module name is computed at run time are not resolved here: the runtime half
  (test_audit_exceptions.py imports the application and its workers in a clean interpreter) covers them;
- a pip-audit invocation in .github/workflows/ci.yml (as `pip-audit` or `python -m pip_audit`, anywhere in a command,
  across backslash continuations) ignores advisories other than exactly the entries' ids, abbreviates --ignore-vuln,
  cannot be parsed, or runs outside api-and-evaluation with any ignore.

With no entry, every pip-audit invocation must ignore nothing. P2-12-D-46's four orjson 3.13.0 advisories were the
only entries; they ended before their expiry when orjson left the API's runtime tree, and with them the reachability
record and its test-suite guard (docs/security/advisory-exceptions.md). A new exception needs a new dated record, its
reachability argument and a guard of its own.

Run: python scripts/check_audit_exceptions.py --check [--today YYYY-MM-DD]
Nothing is written.
"""

from __future__ import annotations

import argparse
import ast
from datetime import UTC, date, datetime
import json
from pathlib import Path
import re
import shlex
import sys

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
EXCEPTIONS_FILE = REPO_ROOT / "apps" / "api" / "audit-exceptions.json"
LOCK_FILE = REPO_ROOT / "apps" / "api" / "requirements.lock"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
AUDIT_JOB = "api-and-evaluation"
# The code that runs in the API image and its jobs, and the repository's scripts. Tests are excluded: a test may import
# a forbidden module on purpose (a guard or a planted control).
SCANNED = ("apps/api/app", "apps/api/alembic", "scripts", "evaluation")
EXCLUDED_PARTS = frozenset({"tests", "__pycache__", "node_modules"})
ENTRY_KEYS = {"id", "aliases", "package", "version", "affects", "recorded", "expires"}
ADVISORY_ID = re.compile(r"^(PYSEC|GHSA|CVE)-[\w-]+$")


def _date(value: object, what: str, problems: list[str]) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        problems.append(f"{what}: {value!r} is not an ISO date")
        return None


def _locked_versions(lock_text: str) -> dict[str, str]:
    pins = {}
    for line in lock_text.splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)", line)
        if match:
            pins[re.sub(r"[-_.]+", "-", match.group(1)).lower()] = match.group(2)
    return pins


def entry_problems(document: dict, lock_text: str, today: date) -> list[str]:
    problems = []
    if document.get("version") != 1:
        return [f"audit exceptions: version {document.get('version')!r} is not 1"]
    window = document.get("max_window_days")
    if not isinstance(window, int) or isinstance(window, bool) or not 1 <= window <= 31:
        problems.append(f"audit exceptions: max_window_days {window!r} is not an integer from 1 to 31")
        window = 0
    entries = document.get("exceptions")
    if not isinstance(entries, list):
        return problems + ["audit exceptions: exceptions is not a list"]
    pins = _locked_versions(lock_text)
    reachability = document.get("reachability") or {}
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
            problems.append(f"audit exceptions: an entry does not have exactly the keys {sorted(ENTRY_KEYS)}: {entry!r}")
            continue
        name = entry["id"]
        if not isinstance(name, str) or not ADVISORY_ID.match(name):
            problems.append(f"audit exceptions: {name!r} is not an advisory id")
            continue
        if name in seen:
            problems.append(f"{name}: listed twice")
        seen.add(name)
        recorded = _date(entry["recorded"], f"{name} recorded", problems)
        expires = _date(entry["expires"], f"{name} expires", problems)
        if recorded and expires:
            if expires < recorded:
                problems.append(f"{name}: expires {expires} before it was recorded {recorded}")
            elif window and (expires - recorded).days > window:
                problems.append(f"{name}: a window of {(expires - recorded).days} days is longer than {window}")
            if recorded > today:
                problems.append(f"{name}: recorded {recorded}, after today {today}")
            if today >= expires:  # "expires" is the exclusive end: the grant ends at its 00:00 UTC
                problems.append(f"{name}: expired on {expires} (today {today}); re-record it or remove it")
        package = re.sub(r"[-_.]+", "-", str(entry["package"])).lower()
        version = entry["version"]
        # A pin is a present lock line and a nonempty version string equal to it: a null version must not equal the
        # missing line of a package the lock does not pin (None == None) (ORJ-03).
        if not isinstance(version, str) or not version:
            problems.append(f"{name}: version {version!r} is not a nonempty string")
        if package not in pins:
            problems.append(f"{name}: the lock pins no {package}; the entry is stale")
        elif pins[package] != version:
            problems.append(f"{name}: {package}=={version} is not the lock's pin ({package}=={pins[package]}); "
                            "the entry is stale")
        record = reachability.get(entry["package"])
        if not isinstance(record, dict) or not record.get("why_unreached") or not record.get("runtime_guard"):
            problems.append(f"{name}: {entry['package']} has no reachability record with why_unreached and runtime_guard")
        elif not isinstance(record.get("forbidden_imports"), list) or \
                str(entry["package"]).replace("-", "_").lower() not in record["forbidden_imports"]:
            problems.append(f"{name}: the {entry['package']} reachability record does not forbid importing "
                            f"{str(entry['package']).replace('-', '_').lower()}")
        elif not all(isinstance(record.get(key, []), list) for key in ("forbidden_prefixes", "allowed_imports",
                                                                        "forbidden_names")):
            problems.append(f"{name}: the {entry['package']} reachability record has a list field that is not a list")
    return problems


def _scanned_files(root: Path):
    for top in SCANNED:
        base = root / top
        if base.is_file():
            yield base
        elif base.is_dir():
            for path in sorted(base.rglob("*.py")):
                if not EXCLUDED_PARTS & set(path.relative_to(root).parts):
                    yield path


def _constant_module(node: ast.Call) -> str | None:
    argument = node.args[0] if node.args else next((keyword.value for keyword in node.keywords
                                                    if keyword.arg == "name"), None)
    return str(argument.value) if isinstance(argument, ast.Constant) and isinstance(argument.value, str) else None


def _is_import_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    function = node.func
    name = function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else ""
    return name in {"__import__", "import_module"}


def import_problems(document: dict, root: Path = REPO_ROOT) -> list[str]:
    forbidden_modules, forbidden_prefixes, allowed, forbidden_names = {}, {}, set(), {}
    for package, record in (document.get("reachability") or {}).items():
        for module in record.get("forbidden_imports") or []:
            forbidden_modules[module] = package
        for prefix in record.get("forbidden_prefixes") or []:
            forbidden_prefixes[prefix] = package
        allowed.update(record.get("allowed_imports") or [])
        for attribute in record.get("forbidden_names") or []:
            forbidden_names[attribute] = package

    def forbidding(top: str) -> str | None:
        if top in forbidden_modules:
            return forbidden_modules[top]
        if top in allowed:
            return None
        return next((package for prefix, package in forbidden_prefixes.items() if top.startswith(prefix)), None)
    problems = []
    for path in _scanned_files(root):
        where = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=where)
        except SyntaxError as error:
            problems.append(f"{where}: does not parse ({error.msg}); its imports are unchecked")
            continue
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""] if not node.level else []
                for alias in node.names:
                    if alias.name in forbidden_names:
                        problems.append(f"{where}:{node.lineno}: imports {alias.name} "
                                        f"(forbidden by the {forbidden_names[alias.name]} exception)")
            elif _is_import_call(node) and _constant_module(node) is not None:
                modules = [_constant_module(node)]
            elif isinstance(node, ast.Attribute) and node.attr in forbidden_names:
                problems.append(f"{where}:{node.lineno}: names {node.attr} "
                                f"(forbidden by the {forbidden_names[node.attr]} exception)")
            elif isinstance(node, ast.Name) and node.id in forbidden_names:
                problems.append(f"{where}:{node.lineno}: names {node.id} "
                                f"(forbidden by the {forbidden_names[node.id]} exception)")
            for module in modules:
                package = forbidding(module.split(".")[0])
                if package:
                    problems.append(f"{where}:{node.lineno}: imports {module} (forbidden by the {package} exception)")
    return problems


IGNORE_OPTION = "--ignore-vuln"
COMMAND_SEPARATORS = frozenset({";", "&&", "||", "|", "&"})


def _commands(run: str) -> list[list[str]] | None:
    """The simple commands of a run block: backslash continuations joined, comments dropped, split on ; && || | &.
    None when the block cannot be parsed."""
    joined = re.sub(r"\\\r?\n", " ", run)
    commands = []
    for line in joined.splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        try:
            tokens = list(lexer)
        except ValueError:
            return None
        current = []
        for token in tokens:
            if token in COMMAND_SEPARATORS:
                commands.append(current)
                current = []
            else:
                current.append(token)
        commands.append(current)
    return [command for command in commands if command]


def _audit_arguments(command: list[str]) -> list[str] | None:
    """The arguments after pip-audit when the command runs it (directly, after VAR=value assignments or a wrapper, or
    as python -m pip_audit), else None."""
    for index, token in enumerate(command):
        if token.rsplit("/", 1)[-1] == "pip-audit":
            return command[index + 1:]
        if token == "-m" and index + 1 < len(command) and command[index + 1] == "pip_audit":
            return command[index + 2:]
    return None


def workflow_problems(document: dict, workflow: dict) -> list[str]:
    expected = sorted(entry.get("id") for entry in document.get("exceptions") or [] if isinstance(entry, dict))
    problems, audited = [], 0
    for job_name, job in (workflow.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            run = str(step.get("run", ""))
            commands = _commands(run)
            if commands is None:
                if "pip-audit" in run or "pip_audit" in run:
                    problems.append(f"{job_name}: a run block that mentions pip-audit cannot be parsed: {run[:120]!r}")
                continue
            for command in commands:
                arguments = _audit_arguments(command)
                if arguments is None:
                    continue
                ignored, abbreviated = [], []
                for index, argument in enumerate(arguments):
                    option = argument.split("=", 1)[0]
                    if option == IGNORE_OPTION:
                        if "=" in argument:
                            ignored.append(argument.split("=", 1)[1])
                        elif index + 1 < len(arguments):
                            ignored.append(arguments[index + 1])
                    elif option.startswith("--ig") and IGNORE_OPTION.startswith(option):
                        abbreviated.append(argument)
                text = " ".join(command)
                if abbreviated:
                    problems.append(f"{job_name}: pip-audit abbreviates {IGNORE_OPTION} ({abbreviated}): {text}")
                if job_name != AUDIT_JOB:
                    if ignored or abbreviated:
                        problems.append(f"{job_name}: pip-audit ignores {ignored or abbreviated} outside {AUDIT_JOB}")
                    continue
                audited += 1
                if sorted(ignored) != expected:
                    problems.append(f"{job_name}: pip-audit ignores {sorted(ignored)}, not the exceptions {expected}: {text}")
    if not audited:
        problems.append(f"{AUDIT_JOB}: runs no pip-audit step")
    return problems


def check(today: date, root: Path = REPO_ROOT) -> list[str]:
    document = json.loads((root / EXCEPTIONS_FILE.relative_to(REPO_ROOT)).read_text(encoding="utf-8"))
    lock_text = (root / LOCK_FILE.relative_to(REPO_ROOT)).read_text(encoding="utf-8")
    workflow = yaml.safe_load((root / CI_WORKFLOW.relative_to(REPO_ROOT)).read_text(encoding="utf-8"))
    return entry_problems(document, lock_text, today) + import_problems(document, root) + workflow_problems(document, workflow)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the pip-audit advisory exceptions.")
    parser.add_argument("--check", action="store_true", required=True, help="check, write nothing")
    parser.add_argument("--today", type=date.fromisoformat, default=None, help="the date to check expiry against (UTC)")
    args = parser.parse_args(argv)
    today = args.today or datetime.now(UTC).date()
    problems = check(today)
    for problem in problems:
        print(problem)
    print(f"audit exceptions ({today}): {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
