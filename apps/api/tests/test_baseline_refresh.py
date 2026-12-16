"""Phase 11 slice 11-A: the per-declaration refresh helper for Phase 8's shared test baseline (design E4, QC-05).

scripts/refresh_test_baseline.py re-pins only the declarations a slice names, never a Phase 8 spec 13.3 traced
declaration, writes only main_test_symbols and adds an entry for a new test module. Each test runs the helper on a
tmp_path copy of the baseline, the Phase 8 spec, test_phase8_docs.py and the source files it needs; only the last
check and the fingerprint test read the checkout, and neither writes.
"""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TESTS = REPO_ROOT / "apps" / "api" / "tests"
_spec = importlib.util.spec_from_file_location("refresh_test_baseline", REPO_ROOT / "scripts" / "refresh_test_baseline.py")
helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helper)

TRACED = helper.traced_declarations(REPO_ROOT)
FUNCTIONS = helper.guard_functions(REPO_ROOT)


def _baseline(root: Path) -> dict:
    return json.loads((root / helper.BASELINE).read_text(encoding="utf-8"))


def _copy(tmp_path: Path, *modules: str) -> Path:
    root = tmp_path / "repo"
    for relative in (helper.BASELINE, helper.GUARD_MODULE, helper.PHASE8_SPEC):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, root / relative)
    for module in modules:
        target = helper.module_path(root, module)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(helper.module_path(REPO_ROOT, module), target)
    return root


def _run(root: Path, *args: str) -> int:
    return helper.main(["--root", str(root), *args])


def _functions(source: str) -> dict[str, ast.AST]:
    return {node.name: node for node in ast.parse(source).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _touch(root: Path, module: str, *names: str) -> None:
    """Change the body of each named function (one statement appended), so its digest changes."""
    path = helper.module_path(root, module)
    for name in names:
        source = path.read_text(encoding="utf-8")
        node = _functions(source)[name]
        lines = source.splitlines(keepends=True)
        lines.insert(node.end_lineno, f"{' ' * node.body[0].col_offset}_touched = {name!r}\n")
        path.write_text("".join(lines), encoding="utf-8")


def _delete(root: Path, module: str, *names: str) -> None:
    path = helper.module_path(root, module)
    for name in names:
        source = path.read_text(encoding="utf-8")
        node = _functions(source)[name]
        start = min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])
        lines = source.splitlines(keepends=True)
        del lines[start - 1:node.end_lineno]
        path.write_text("".join(lines), encoding="utf-8")


def _in_step_functions(module: str, count: int) -> list[str]:
    """Untraced functions of a pinned module whose pin equals the source today."""
    source = helper.module_path(REPO_ROOT, module).read_text(encoding="utf-8")
    current = FUNCTIONS["_test_source_symbols"](module, source)
    entry = helper.effective_entry(_baseline(REPO_ROOT), module)
    names = [name for name in _functions(source)
             if (module, name) not in TRACED and entry.get(name) == current[name] and name.startswith("test_")]
    assert len(names) >= count, module
    return names[:count]


def _traced_module() -> tuple[str, list[str]]:
    """A pinned, non-phase8 Python module with traced declarations that its source still declares."""
    baseline = _baseline(REPO_ROOT)
    for module in sorted({module for module, _ in TRACED}):
        if not module.endswith(".py") or helper.effective_entry(baseline, module) is None or FUNCTIONS["_phase8_test_module"](module):
            continue
        current = FUNCTIONS["_test_source_symbols"](module, helper.module_path(REPO_ROOT, module).read_text(encoding="utf-8"))
        traced = [name for traced_module, name in sorted(TRACED) if traced_module == module and name in current]
        if traced:
            return module, traced
    raise AssertionError("no traced module")


def _current(root: Path, module: str) -> dict[str, str]:
    return FUNCTIONS["_test_source_symbols"](module, helper.module_path(root, module).read_text(encoding="utf-8"))


def test_refresh_changes_only_the_named_declarations_of_one_module(tmp_path):
    module, traced = _traced_module()
    first, second = _in_step_functions(module, 2)
    root = _copy(tmp_path, module)
    before = _baseline(root)
    _touch(root, module, first, second)
    current = _current(root, module)
    old = helper.effective_entry(before, module)
    assert old[first] != current[first] and old[second] != current[second]
    assert all(old[name] != current[name] for name in traced)  # the traced Phase 8 deltas the refresh must keep

    assert _run(root, "--module", module, "--declaration", first) == 0
    after = _baseline(root)
    entry = after["main_test_symbols"][module]
    assert entry[first] == current[first]
    assert entry[second] == old[second] != current[second]
    assert {name: digest for name, digest in entry.items() if name != first} == {
        name: digest for name, digest in old.items() if name != first}
    assert list(entry) == list(old)  # replaced in place
    assert {key: value for key, value in after["main_test_symbols"].items() if key != module} == {
        key: value for key, value in before["main_test_symbols"].items() if key != module}

    assert _run(root, "--module", module, "--declaration", second) == 0
    entry = _baseline(root)["main_test_symbols"][module]
    # Every untraced declaration now equals _test_source_symbols; the traced Phase 8 deltas are preserved.
    assert all(entry.get(name) == digest for name, digest in current.items() if (module, name) not in TRACED)
    assert all(entry[name] == old[name] != current[name] for name in traced)

    assert _run(root, "--module", module, "--declaration", "test_no_such_declaration") == 2
    assert _baseline(root)["main_test_symbols"][module] == entry


def test_refresh_refuses_a_traced_phase8_declaration(tmp_path, capsys):
    module, traced = _traced_module()
    (untraced,) = _in_step_functions(module, 1)
    root = _copy(tmp_path, module)
    raw = (root / helper.BASELINE).read_bytes()
    assert _run(root, "--module", module, "--declaration", traced[0]) == 2
    assert "13.3 trace row" in capsys.readouterr().err
    assert _run(root, "--module", module, "--declaration", untraced, traced[0]) == 2
    assert _run(root, "--module", module, "--remove-declaration", traced[0]) == 2
    assert (root / helper.BASELINE).read_bytes() == raw

    # Re-pinning an untraced declaration of the same module never re-pins its traced ones (no orphan 13.3 row).
    old = helper.effective_entry(_baseline(root), module)
    _touch(root, module, untraced)
    assert _run(root, "--module", module, "--declaration", untraced) == 0
    entry = _baseline(root)["main_test_symbols"][module]
    current = _current(root, module)
    assert all(entry[name] == old[name] != current[name] for name in traced)
    changed, _ = _changes(root, module, entry)
    assert changed == {(module, name) for traced_module, name in TRACED if traced_module == module and name in current}

    # A declaration a 13.3 row records as "Renamed and replaced" stays pinned: removing it would break the guard's
    # replaced == removed rule.
    baseline = _baseline(REPO_ROOT)
    renamed_module, renamed = next(
        (key, name) for key, name in sorted(TRACED) if key.endswith(".py") and helper.effective_entry(baseline, key)
        and name in helper.effective_entry(baseline, key) and name not in _current(REPO_ROOT, key))
    root = _copy(tmp_path / "renamed", renamed_module)
    raw = (root / helper.BASELINE).read_bytes()
    assert _run(root, "--module", renamed_module, "--remove-declaration", renamed) == 2
    assert (root / helper.BASELINE).read_bytes() == raw


def _changes(root: Path, module: str, entry: dict) -> tuple[set, set]:
    """The guard's _test_changes for one module and one entry."""
    current = _current(root, module)
    changed = {(module, name) for name, digest in current.items() if entry.get(name) != digest}
    return changed, {(module, name) for name in entry.keys() - current.keys()}


def test_refresh_never_writes_commit_main_commit_test_symbols_or_shared_paths(tmp_path):
    baseline = _baseline(REPO_ROOT)
    module = next(
        key for key in sorted(baseline["test_symbols"])
        if key not in baseline["main_test_symbols"] and key.startswith("test_") and key.endswith(".py")
        and not FUNCTIONS["_phase8_test_module"](key) and helper.module_path(REPO_ROOT, key).is_file()
        and not any(traced_module == key for traced_module, _ in TRACED)
    )
    (name,) = _in_step_functions(module, 1)
    root = _copy(tmp_path, module)
    path = root / helper.BASELINE
    raw = path.read_bytes()
    before = _baseline(root)
    _touch(root, module, name)
    assert _run(root, "--module", module, "--declaration", name) == 0
    after = _baseline(root)
    for key in helper.FIXED_KEYS:
        assert after[key] == before[key], key
    assert list(after) == list(before)
    # The module's first main entry starts from its test_symbols entry and goes at the end of main_test_symbols.
    assert list(after["main_test_symbols"]) == [*before["main_test_symbols"], module]
    assert after["main_test_symbols"][module] == {**before["test_symbols"][module], name: _current(root, module)[name]}
    # Byte for byte outside the touched entry: the text before and after main_test_symbols is unchanged.
    text, old = path.read_bytes(), raw
    head = old.split(b'"main_test_symbols": {', 1)[0]
    tail = old.split(b'"removed_on_main"', 1)[1]
    assert text.startswith(head) and text.endswith(tail)
    assert (b"\r\n" in text) == (b"\r\n" in old)


def test_refresh_adds_a_new_module_entry_at_the_end(tmp_path):
    root = _copy(tmp_path)
    new = root / "apps" / "api" / "tests" / "test_slice_example.py"
    new.write_text("LIMIT = 3\n\n\ndef test_one():\n    assert LIMIT == 3\n\n\ndef test_two():\n    assert True\n", encoding="utf-8")
    before = _baseline(root)
    raw = (root / helper.BASELINE).read_bytes()
    assert _run(root, "--add", "test_slice_example.py") == 0
    after = _baseline(root)
    assert list(after["main_test_symbols"]) == [*before["main_test_symbols"], "test_slice_example.py"]
    assert after["main_test_symbols"]["test_slice_example.py"] == _current(root, "test_slice_example.py")
    assert list(after["main_test_symbols"]["test_slice_example.py"]) == ["LIMIT", "test_one", "test_two"]
    assert all(after[key] == before[key] for key in helper.FIXED_KEYS)
    assert raw.split(b'"removed_on_main"', 1)[1] == (root / helper.BASELINE).read_bytes().split(b'"removed_on_main"', 1)[1]

    pinned = (root / helper.BASELINE).read_bytes()
    assert _run(root, "--add", "test_slice_example.py") == 2  # already pinned: --module re-pins its declarations
    assert _run(root, "--add", "test_no_such_module.py") == 2
    harness = root / "evaluation" / "tests" / "test_new_harness_check.py"
    harness.parent.mkdir(parents=True)
    harness.write_text("def test_x():\n    assert True\n", encoding="utf-8")
    assert _run(root, "--add", "evaluation/tests/test_new_harness_check.py") == 2  # Phase 10's harness set is closed
    assert _run(root, "--module", "test_not_pinned_yet.py", "--declaration", "test_x") == 2
    assert (root / helper.BASELINE).read_bytes() == pinned


def test_refresh_refuses_a_phase8_module(tmp_path, capsys):
    root = _copy(tmp_path, "test_phase8_settings.py")
    (root / "apps" / "api" / "tests" / "test_phase8_slice_example.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    raw = (root / helper.BASELINE).read_bytes()
    name = next(iter(_functions((root / "apps/api/tests/test_phase8_settings.py").read_text(encoding="utf-8"))))
    assert _run(root, "--module", "test_phase8_settings.py", "--declaration", name) == 2
    assert "Phase 8 test module" in capsys.readouterr().err
    assert _run(root, "--add", "test_phase8_slice_example.py") == 2
    assert _run(root, "--add", "test_phase8_docs.py") == 2
    assert _run(root, "--check", "test_phase8_docs.py") == 2
    assert _run(root, "--module", "apps/frontend/tests/phase8-example.test.ts", "--declaration", "module setup") == 2
    assert (root / helper.BASELINE).read_bytes() == raw


def test_refresh_removes_only_a_named_missing_declaration(tmp_path):
    module, _ = _traced_module()
    first, second, kept = _in_step_functions(module, 3)
    root = _copy(tmp_path, module)
    old = helper.effective_entry(_baseline(root), module)
    raw = (root / helper.BASELINE).read_bytes()
    assert _run(root, "--module", module, "--remove-declaration", kept) == 2  # the source still declares it
    assert _run(root, "--module", module, "--remove-declaration", "test_never_pinned") == 2
    assert (root / helper.BASELINE).read_bytes() == raw

    _delete(root, module, first, second)
    assert _run(root, "--module", module, "--remove-declaration", first) == 0
    entry = _baseline(root)["main_test_symbols"][module]
    assert first not in entry and entry[second] == old[second]
    assert entry == {name: digest for name, digest in old.items() if name != first}
    assert _run(root, "--module", module, "--declaration", second) == 2  # a missing name is removed, never re-pinned


def test_check_mode_reports_drift_and_writes_nothing(tmp_path, capsys):
    module, traced = _traced_module()
    (name,) = _in_step_functions(module, 1)
    root = _copy(tmp_path, module)
    raw = (root / helper.BASELINE).read_bytes()
    assert _run(root, "--check", module) == 0  # the traced Phase 8 deltas are not drift
    assert "in step" in capsys.readouterr().out
    _touch(root, module, name)
    assert _run(root, "--check", module) == 1
    out = capsys.readouterr().out
    assert f"{module}: {name}: pin differs" in out and not any(traced_name in out for traced_name in traced)
    assert _run(root, "--check", "test_not_pinned_anywhere.py") == 2  # no such module
    assert (root / helper.BASELINE).read_bytes() == raw
    # The checkout: every pinned non-phase8 module is in step (only the traced Phase 8 deltas differ). A module in
    # removed_on_main is gone from the checkout, and --check refuses it by design, so the check leaves it out.
    def checked(baseline):
        return sorted(key for key in {**baseline["test_symbols"], **baseline["main_test_symbols"]}
                      if not FUNCTIONS["_phase8_test_module"](key) and key not in baseline["removed_on_main"])

    baseline = _baseline(REPO_ROOT)
    probe = "test_removed_probe.py"
    assert probe in checked({**baseline, "main_test_symbols": {probe: {}}, "removed_on_main": []})
    assert probe not in checked({**baseline, "main_test_symbols": {probe: {}}, "removed_on_main": [probe]})
    pinned = checked(baseline)
    checkout = (REPO_ROOT / helper.BASELINE).read_bytes()
    assert _run(REPO_ROOT, "--check", *pinned) == 0, capsys.readouterr().out
    assert (REPO_ROOT / helper.BASELINE).read_bytes() == checkout


def test_refresh_runs_the_guard_s_own_fingerprint_functions():
    import test_phase8_docs

    for module in ("test_phase4_acceptance.py", "test_baseline_refresh.py", "evaluation/tests/test_evaluators.py"):
        source = helper.module_path(REPO_ROOT, module).read_text(encoding="utf-8")
        assert FUNCTIONS["_test_source_symbols"](module, source) == test_phase8_docs._test_source_symbols(module, source)
    assert FUNCTIONS["_current_test_modules"]() == test_phase8_docs._current_test_modules()
    assert all(FUNCTIONS["_phase8_test_module"](key) == test_phase8_docs._phase8_test_module(key)
               for key in ("test_phase8_docs.py", "apps/frontend/tests/phase8-sync.test.ts", "test_phase4_acceptance.py"))
    # No subprocess and no network. Statically the helper imports the standard library's argparse, ast, json, pathlib,
    # re, sys only; dynamically its one exec of a string literal imports ast, hashlib and re, and its only other exec
    # runs the guard's GUARD_FUNCTIONS source segments, which import nothing and name no process or network module.
    tree = ast.parse((REPO_ROOT / "scripts" / "refresh_test_baseline.py").read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported == {"__future__", "argparse", "ast", "json", "pathlib", "re", "sys"}, imported
    dynamic = {"exec", "eval", "compile", "__import__", "importlib", "import_module", "breakpoint"}
    network = {"subprocess", "socket", "urllib", "http", "httpx", "requests", "os", "ctypes", "multiprocessing", "asyncio"}

    def names(node):
        found = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
        return found | {child.attr for child in ast.walk(node) if isinstance(child, ast.Attribute)}

    def call_name(call):
        return call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", None)

    def runs_code(call):
        # A builtin exec/eval/compile/__import__ (re.compile builds a pattern and runs nothing) or an importer method.
        if isinstance(call.func, ast.Name):
            return call.func.id in dynamic
        return call_name(call) in {"import_module", "__import__", "exec_module", "run_path", "run_module"}

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and runs_code(node)]
    execs = [call for call in calls if call_name(call) == "exec"]
    literals = [call.args[0].value for call in execs if isinstance(call.args[0], ast.Constant)]
    assert literals == ["import ast, hashlib, re"], literals
    compiled = [call.args[0] for call in execs if not isinstance(call.args[0], ast.Constant)]
    assert len(compiled) == 1 and call_name(compiled[0]) == "compile", [ast.dump(node) for node in compiled]
    assert call_name(compiled[0].args[0]) == "get_source_segment", ast.dump(compiled[0])
    assert sorted(call_name(call) for call in calls) == ["compile", "exec", "exec"], [ast.dump(call) for call in calls]
    assert not names(tree) & (network | (dynamic - {"exec", "compile"})), names(tree) & (network | dynamic)
    guard = ast.parse((REPO_ROOT / helper.GUARD_MODULE).read_text(encoding="utf-8"))
    segments = [node for node in guard.body if isinstance(node, ast.FunctionDef) and node.name in helper.GUARD_FUNCTIONS]
    assert sorted(node.name for node in segments) == sorted(helper.GUARD_FUNCTIONS)
    for segment in segments:
        assert not [node for node in ast.walk(segment) if isinstance(node, (ast.Import, ast.ImportFrom))], segment.name
        assert not names(segment) & (network | dynamic), (segment.name, names(segment) & (network | dynamic))


@pytest.mark.parametrize("argv", [["--module", "test_api.py"], ["--add", "x.py", "--declaration", "y"]])
def test_refresh_refuses_an_incomplete_request(argv, tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        _run(_copy(tmp_path), *argv)
    assert exit_info.value.code == 2
