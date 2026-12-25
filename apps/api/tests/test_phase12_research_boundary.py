"""Plan H. Check what each image could copy and what the offline release tools can see."""

import ast
from collections import Counter
from datetime import UTC, datetime
from functools import cache
from importlib.util import resolve_name
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys

import pytest

from app.core import data_planes
from scripts import check_supply_chain_pins as pins, scan_boundary
from scripts.phase12_harness_db import in_memory_child_environment


ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
API = ("apps/api/Dockerfile", ".")
WEB = ("apps/frontend/Dockerfile", "apps/frontend")
BASE = {API[0]: "python", WEB[0]: "node"}
RESEARCH = ("evaluation", "lqs", "docs/evaluation/phase10")
HARNESS = {"run_evaluation", "validate_ulqs", "validate_lqs", "migrate_ulqs_rc1", "build_licensed_fingerprints",
           "scan_research_logs", "check_research_harness"}
WORDS = re.compile(r"(?<!\w)(?:" + "|".join(sorted(HARNESS | {"lqs", "ulqs", "qcai_eval"})) + r")(?!\w)", re.I)
PROBES = {"evaluation/x", "lqs/x", "lqs/private/x", "corpus/private/x", "docs/evaluation/phase10/x",
          "docs/thesis/ethics/private/x", "x.private.json", "x.pdf"}
# Deliberately pin the only command before the build. A legitimate edit needs review here too.
REQUIRE = '[[ "${_GIT_SHA}" =~ ^[0-9a-f]{40}$ ]] || { echo "_GIT_SHA must be a full 40-character commit"; exit 1; }'


@cache
def _policy():
    return scan_boundary.policy()


def _forbidden(name):
    policy = _policy()
    path = name.lower()
    return (any((path + "/").startswith(folder + "/") for folder in RESEARCH)
            or path in {f"scripts/{script}.py" for script in HARNESS}
            or (name not in policy.public_exceptions
                and any(data_planes.glob_match(path, pat.lower()) for pat in policy.private_plane_globs))
            or any(data_planes.glob_match(path, pat.lower()) for pat in policy.licensed_volume_globs))


def _mentions(text):
    """A command, option, or path literal. Check traversal both as written and after normalization."""
    if WORDS.search(text):
        return True
    for token in re.findall(r"[\w./*-]+", text.replace("\\", "/")):
        if token.lower() == "evaluation" and token != text.strip():
            continue  # A word in a sentence, not a path component.
        for path in (token, posixpath.normpath(token)):
            parts = [part for part in path.split("/") if part and part != "."]
            for i, part in enumerate(parts):
                if part.lower() == "evaluation":
                    if (not i or parts[i-1].lower() != "docs" or i+1 == len(parts)
                            or parts[i+1].lower() in {"phase10", ".."}):
                        return True
                elif _forbidden("/".join(parts[i:])):
                    return True
    return False


def _build(path, text):
    problems = set()
    if pins.check_infra_yaml(path, text):
        problems.add("pins")
    steps = []
    inside = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if _mentions(pins._code_part(line)):
            problems.add("research")
        if not line.startswith((" ", "-")):
            inside = line == "steps:"
        elif inside:
            key, arg = pins.STEP_KEY.match(line), pins.STEP_ARGUMENT.match(line)
            if key:
                if key["first"].strip():
                    steps.append(({}, []))
                if steps:
                    steps[-1][0][key["key"]] = pins._unquote(pins._split_comment(key["rest"] or "")[0])
            elif arg and steps:
                steps[-1][1].append(pins._unquote(pins._split_comment(arg["rest"])[0]))
    if len(steps) != 2:
        return None, problems | {"steps"}
    (check, command), (build, args) = steps
    if (check.get("id") != "require-commit" or pins.split_image(check.get("name", ""))[0] != pins.SCRIPT_STEP_IMAGE
            or command != ["-c", REQUIRE]):
        problems.add("script")
    context = build.get("dir", ".")
    if (build.get("id") != "build" or pins.split_image(build.get("name", ""))[0] != pins.BUILD_STEP_IMAGE
            or len(args) < 6 or args[:2] != ["build", "-f"] or args[-1] != "."):
        return None, problems | {"pair"}
    pair = ((PurePosixPath(context) / args[2]).as_posix(), context)
    if pair not in (API, WEB):
        problems.add("pair")
    return pair, problems


@cache
def _forbidden_names(context):
    # Only names, never contents. Deliberately independent of the ignore file.
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, timeout=90).decode().split("\0")
    assert "apps/api/Dockerfile" in tracked and "apps/frontend/Dockerfile" in tracked
    prefix = "" if context == "." else context + "/"
    names = set()
    for name in set(tracked) | PROBES:
        if name.startswith(prefix) and _forbidden(name):
            file = PurePosixPath(name.removeprefix(prefix).lower())
            names.update(p.as_posix() for p in (file, *file.parents))
    return names


def _image(pair, text):
    path, context = pair
    problems = set()
    if pins.check_dockerfile(path, text):
        problems.add("pins")
    for _, _, line, image, kind, _ in pins._dockerfile_images(text):
        if line.startswith("COPY "):
            if kind != "stage":
                problems.add("external copy")
        elif kind != "base" or pins.split_image(image)[0] != BASE[path]:
            problems.add("base")
    for _, line in pins._dockerfile_lines(text)[0]:
        if WORDS.search(line):
            problems.add("harness")
        if not line.startswith("COPY "):
            continue
        words = line.split()[1:]
        flags = []
        while words and words[0].startswith("--"):
            flags.append(words.pop(0))
        if len(words) < 2 or "[" in line or any(w.startswith("--") for w in words):
            problems.add("form")
            continue
        if any(option.startswith("--from=") for option in flags):
            continue
        for source in words[:-1]:
            if not re.fullmatch(r"[A-Za-z0-9_./*-]+", source) or ".." in source:
                problems.add("form")
                continue
            pattern = posixpath.normpath(source.lower().lstrip("/"))
            if any(data_planes.glob_match(name, pattern) for name in _forbidden_names(context)):
                problems.add("copy")
    return problems


def test_copy_selection_is_independent_of_ignore_rules_and_case():
    text = (ROOT/API[0]).read_text(encoding="utf-8")
    assert not _forbidden("corpus/private/README.md")
    assert _forbidden("corpus/private/readme.md") and _forbidden("X.PDF") and _forbidden("X.private.json")
    assert not _image(API, text)
    for source in ("docs/evaluation/phase7", "apps/api/app/services", "transcripts", "scripts/rollout_plan.py"):
        assert not _image(API, text + f"\nCOPY {source} x")
    for source in (".", "./evaluation/", "eval*", "/EVALUATION", "eval\\\nuation", "scripts", "scripts/run_*.py",
                   "corpus", "docs/evaluation", "*/fixtures", "x.pdf", "**/*.private.json"):
        assert "copy" in _image(API, text + f"\nCOPY {source} x"), source
    for form in ('["evaluation","x"]', "$D x", "../x y", "src? x", "a[b] x"):
        assert "form" in _image(API, text + "\nCOPY " + form)
    assert "base" in _image(API, text.replace("FROM python:", "FROM other/python:"))
    assert "harness" in _image(API, text + "\nRUN python scripts/run_evaluation.py")
    assert "copy" in _image(API, text.splitlines()[0] + " AS initial\nCOPY evaluation /x\n" + text)


def test_frontend_needs_its_own_context_and_only_earlier_stages():
    text = (ROOT/WEB[0]).read_text(encoding="utf-8")
    assert "--from=deps" in text and "--from=builder" in text and not _image(WEB, text)
    assert "copy" in _image((WEB[0], "."), text)
    for stage in ("deps", "builder"):
        other = "node@sha256:" + "a"*64
        assert "external copy" in _image(WEB, text.replace("--from=" + stage, "--from=" + other))


def test_build_needs_both_reviewed_pairs_and_the_exact_commit_check():
    path = "infra/cloudbuild/frontend-image.yaml"
    text = (ROOT/path).read_text(encoding="utf-8")
    assert _build(path, text) == (WEB, set())
    for old, new, reason in [
        ("    dir: apps/frontend\n", "", "pair"), ("apps/frontend", "apps", "pair"),
        ("- Dockerfile", "- Containerfile", "pair"),
        (REQUIRE, "cp -r evaluation /x", "script"), (REQUIRE, "e=eval; cp -r ${e}uation /x", "script"),
        ("  - id: build", "  - id: extra\n  - id: build", "steps"),
        ("GIT_SHA=${_GIT_SHA}", "GIT_SHA=evaluation/data", "research"),
        ("_SITE_URL: https://qantumlearn.academy", "_SITE_URL: lqs/x", "research"),
    ]:
        assert old in text and reason in _build(path, text.replace(old, new))[1], reason


def test_root_build_context_omits_research_and_keeps_the_runtime_inputs(tmp_path):
    keep = {"docs/evaluation/phase7/golden_set_v1.json", "apps/api/app/main.py", "corpus/public/x", "transcripts/x"}
    for name in keep | {folder + "/x" for folder in RESEARCH}:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    patterns = scan_boundary.dockerignore_patterns(ROOT/".dockerignore")
    assert set(scan_boundary.walk_context(tmp_path, patterns)) == keep
    for folder in RESEARCH:
        assert folder in patterns
        reduced = [p for p in patterns if p != folder]
        assert set(scan_boundary.walk_context(tmp_path, reduced)) == keep | {folder + "/x"}


# Follow imports in both script and package mode, including imports inside functions.
def _imports(tree, package):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("."*node.level + (node.module or ""), package)
            yield module
            for item in node.names:
                yield module + "." + item.name


def _source_graph():
    modules = {}
    for directory, prefix in ((SCRIPTS, "scripts"), (ROOT/"apps/api/app", "app")):
        for path in directory.rglob("*.py"):
            if "__pycache__" in path.parts or path.name.startswith(".env"):
                continue
            name = ".".join((prefix, *path.relative_to(directory).with_suffix("").parts))
            modules[name.removesuffix(".__init__")] = path

    @cache
    def source(name):
        path = modules[name]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        return tree, set(_imports(tree, package))

    roots = {"scripts." + name for name in ("deploy_by_digest", "rollback_by_digest", "deployment_record")}
    for module in modules:
        if module.startswith("scripts.") and module.split(".")[-1] not in HARNESS:
            if any(name.removeprefix("scripts.").split(".")[0] == "phase12_harness_db"
                   or name.startswith(("app.core.phase12_settings", "app.services.rollout"))
                   for name in source(module)[1]):
                roots.add(module)
    pending = roots | {name for name in modules if name.startswith("app.services.rollout.")}
    seen = set()
    while pending:
        name = pending.pop()
        seen.add(name)
        tree, imports = source(name)
        assert not _research_imports(imports), name
        if name.startswith(("scripts.", "app.services.rollout")):
            assert not _strings(tree, name), name
        for imported in imports:
            if "scripts." + imported.partition(".")[0] in modules:
                imported = "scripts." + imported
            while imported:
                if imported in modules and imported not in seen:
                    pending.add(imported)
                imported = imported.rpartition(".")[0]
    return roots


def _research_imports(imports):
    return {name for name in imports if set(name.lower().split(".")) & (HARNESS | {"evaluation", "qcai_eval", "lqs"})}


# Only these constants in the two path refusals may name a boundary (including exact multiplicity).
EXEMPT = {"_public_path": Counter(["lqs", "evaluation"]),
          "research_path": Counter(["evaluation/", "lqs/", "docs/evaluation/phase10/", "corpus/private/"])}


def _strings(tree, module):
    problems = []
    exemptions = {name: counts.copy() for name, counts in EXEMPT.items()} if module == "scripts.rollout_plan" else {}

    def scan(node, function=None):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = getattr(node, "name", None)
            first = node.body[0] if ast.get_docstring(node, clean=False) is not None else None
            for child in ast.iter_child_nodes(node):
                if child is not first:
                    scan(child, name)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            # Join the literal part of a Path / "docs" / "evaluation" / "phase7" chain before judging it.
            parts = []
            while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                parts.append(node.right)
                node = node.left
            words = []
            for part in (node, *reversed(parts)):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    words.append(part.value)
                else:
                    scan(part, function)
                    words.append("*")
            if _mentions("/".join(words)):
                problems.append(node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if function in exemptions and exemptions[function][node.value]:
                exemptions[function][node.value] -= 1
            elif _mentions(node.value):
                problems.append(node.lineno)
        else:
            for child in ast.iter_child_nodes(node):
                scan(child, function)

    scan(tree)
    assert not any(+counts for counts in exemptions.values()), "an exemption no longer matches the refusal"
    return problems


def test_literal_import_and_chained_path_rules_distinguish_the_public_records():
    good = '''"""evaluation/x is forbidden"""
record = base / "docs" / "evaluation" / "phase12" / "report"
description = "the evaluation failed"
'''
    assert not _strings(ast.parse(good), "scripts.example")
    for value in ('root / "evaluation" / "x"', 'r"root\\evaluation\\x"', '"docs/evaluation/../../evaluation/x"',
                  '"python scripts/run_evaluation.py"', 'base / "docs" / "evaluation" / "phase10"',
                  '"docs/evaluation/phase10/x"', '"read corpus/private/x"', '"a.private.json"', '"x.pdf"'):
        assert _strings(ast.parse(good + "item = " + value), "scripts.example"), value
    for statement in ("import evaluation", "from qcai_eval import run", "from . import validate_ulqs"):
        assert _research_imports(_imports(ast.parse(statement), "scripts"))
    plan = (SCRIPTS/"rollout_plan.py").read_text(encoding="utf-8")
    assert _strings(ast.parse(plan + '\ndef _public_path():\n    return "lqs"'), "scripts.rollout_plan")


def test_plan_h_no_rollout_tool_or_image_references_the_research_harness():
    assert all((SCRIPTS/(name + ".py")).is_file() for name in HARNESS)
    pairs = []
    for file in sorted((ROOT/"infra/cloudbuild").glob("*.yaml")):
        pair, problems = _build(file.relative_to(ROOT).as_posix(), file.read_text(encoding="utf-8"))
        assert not problems, (file.name, problems)
        pairs.append(pair)
        assert not _image(pair, (ROOT/pair[0]).read_text(encoding="utf-8"))
    assert set(pairs) == {API, WEB}
    roots = _source_graph()
    assert roots == {"scripts." + name for name in (*OFFLINE, "deploy_by_digest", "rollback_by_digest", "deployment_record")}


# An audit hook is permanent. Install one per child and refuse before the open or process start.
PROBE = r"""
import json, os, re, runpy, sys
from pathlib import Path

script, root, rules, plant = sys.argv[1:5]
root = Path(root)
sys.path.insert(0, str(root/"apps/api/tests"))
import network_guard
network_guard.install()
private, licensed, public, forbidden = json.loads(rules)
blocked = []
def audit(event, args):
    if event == "open" and not isinstance(args[0], int):
        path = Path(os.fsdecode(args[0]))
        for spelling in (path.absolute(), path.resolve()):
            if not spelling.is_relative_to(root):
                continue
            rel = spelling.relative_to(root).as_posix()
            lower = rel.lower()
            if (any((lower+"/").startswith(folder+"/") for folder in forbidden)
                    or (rel not in public and re.match(private, lower)) or re.match(licensed, lower)):
                blocked.append(event)
                raise PermissionError("research input")
    elif event == "subprocess.Popen":
        blocked.append(event)
        raise PermissionError("child process")
sys.addaudithook(audit)
sys.argv = [script] + sys.argv[5:]
try:
    if plant:
        try:
            exec(plant)
        except PermissionError:
            pass
        assert blocked == ["open"]
    else:
        try:
            runpy.run_path(script, run_name="__main__")
        except SystemExit as stop:
            assert stop.code == 0, stop.code
        else:
            raise AssertionError("tool did not exit normally")
        assert not blocked, blocked
finally:
    assert not network_guard.take_blocked()
"""


def _probe(tmp_path, tool, args, data, plant=""):
    policy = _policy()

    def expression(globs):
        return "|".join(data_planes._glob_regex(pattern.lower()).pattern for pattern in globs)

    rules = [expression(policy.private_plane_globs), expression(policy.licensed_volume_globs),
             policy.public_exceptions, [*RESEARCH, *(f"scripts/{name}.py" for name in HARNESS)]]
    run = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, str(SCRIPTS/f"{tool}.py"),
                          str(ROOT), json.dumps(rules), plant, *args],
                         input=json.dumps(data).encode(), cwd=tmp_path, capture_output=True, timeout=90,
                         env=in_memory_child_environment(os.environ))
    assert run.returncode == 0, (tool, run.returncode, run.stderr[-500:])
    assert plant or run.stdout.strip()


@pytest.mark.parametrize("expression", [
    'root / "".join(["eval", "uation"]) / "x"', 'root / ("lq" + "s") / "x"',
    'root / f"docs/evaluation/phase{10}/x"', 'root.joinpath("corpus", "private", "x")',
])
def test_the_hook_stops_dynamic_names_before_any_read(tmp_path, expression):
    _probe(tmp_path, "", [], {}, f"open({expression}, 'rb')")


OFFLINE = ("post_release_smoke", "corpus_refresh", "x6_quarterly_audit", "rollout_plan", "recommission_check",
           "check_schema_window", "rollout_stage", "rollout_guard", "check_citations_resolvable", "export_request_counts")


def _example(tool):
    if tool == "rollout_plan":
        from test_phase12_ladder_plan import _args, _shadow
        return _args(_shadow(), "shadow"), None
    if tool == "recommission_check":
        from test_phase12_recommission_check import PLAN
        return PLAN, None
    if tool == "check_schema_window":
        return ["fingerprint"], None
    if tool == "rollout_stage":
        return ["--check-stage-order", "--service", "qcai-api", "--revision", "qcai-api-00001-new",
                "--commit", "a"*40, "--digest", "sha256:"+"b"*64, "--environment", "development"], {"stage_records": []}
    if tool == "rollout_guard":
        from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
        from test_phase12_rollback_plan import _guard_args, metrics
        return _guard_args(), metrics._complete_fixture(load_config_package(DEFAULT_PACKAGE_PATH, governed=True))
    if tool == "check_citations_resolvable":
        from test_phase12_corpus_refresh import _own_export
        return ["--environment", "development"], _own_export()
    if tool == "export_request_counts":
        from test_phase12_website_canary import NEW, OLD, entry
        return ["--candidate-revision", NEW[0], "--incumbent-revision", OLD[0], "--split-since", "2026-12-01T09:20:00Z",
                "--since", "2026-12-01T10:00:00Z", "--until", "2026-12-02T10:00:00Z",
                "--read-until", "2026-12-02T10:10:00Z"], [entry(datetime(2026, 12, 1, 11, tzinfo=UTC))]
    return ["--check"], None


@pytest.mark.parametrize("tool", OFFLINE)
def test_offline_commands_never_open_research_inputs_or_launch_processes(tmp_path, tool):
    _probe(tmp_path, tool, *_example(tool))
