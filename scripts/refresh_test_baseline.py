"""Re-pin named test declarations in Phase 8's shared test baseline (Phase 11 design E4, QC-05).

Phase 8's docs guards compare every pinned test module's declarations in
apps/api/tests/data/phase8_shared_baseline_v1.json with the source, through test_phase8_docs.py's
_test_source_symbols. The baseline deliberately does not equal the current sources: the declarations Phase 8 changed
are pinned at their earlier digests, and the Phase 8 spec's section 13.3 traces each of them
(test_phase8_docs_names_the_shared_files_and_changes_to_existing_tests requires the changed set to equal the trace
rows). So a slice re-pins only the declarations it added or changed, never a whole module and never a traced Phase 8
declaration, and it adds an entry for every test module it adds.

Run: python scripts/refresh_test_baseline.py --module KEY --declaration NAME [NAME ...] [--remove-declaration NAME ...]
         re-pins the named declarations of a pinned module to their current digests and drops the named declarations
         that no longer exist in its source; every other declaration keeps its pin
     python scripts/refresh_test_baseline.py --add KEY
         pins a test module that is not yet pinned, with all its current declarations, at the end of main_test_symbols
     python scripts/refresh_test_baseline.py --check KEY [KEY ...]
         prints each declaration whose pin differs from the source and is not a traced Phase 8 declaration; exits 1 if
         there is one, and never writes

KEY is the baseline's module key: the bare file name for a module directly under apps/api/tests, otherwise the path
relative to the repository (evaluation/tests/..., apps/frontend/tests/....test.ts).

The helper writes only main_test_symbols[KEY]. It starts from the module's effective entry (its main_test_symbols entry,
else its test_symbols entry) and replaces or removes only the named declarations, in place; a newly pinned declaration
goes at the end of the entry. commit, main_commit, test_symbols, removed_on_main and shared_paths are never written, and
the rest of the file stays byte for byte as it was (two-space JSON, the file's own line endings).

It refuses (exit 2, nothing written): a Phase 8 test module; a declaration with a Phase 8 spec 13.3 trace row, or one a
row's reason names as "Renamed and replaced" (--check does not report those either, since they differ by design); a name
that the module's source does not declare (re-pin) or still declares (removal); --module for a module that is not
pinned, or --add for one that is, or for a key that is not a current test module; an evaluation/tests module that is not
already pinned (Phase 10's harness modules are a closed set); a module listed in removed_on_main.

The fingerprint functions are test_phase8_docs.py's own: their source is read from that file and run unchanged, so the
helper computes exactly what the guard computes. The module itself is not imported, since its imports load the
application and its settings. No subprocess and no network.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path("apps/api/tests/data/phase8_shared_baseline_v1.json")
GUARD_MODULE = Path("apps/api/tests/test_phase8_docs.py")
PHASE8_SPEC = Path("docs/architecture/phase8-implementation-spec.md")
# The guard's own functions the helper runs: the fingerprint, the phase 8 module rule and the current-module finder.
GUARD_FUNCTIONS = ("_test_source_symbols", "_phase8_test_module", "_current_test_modules")
# Keys of the baseline outside main_test_symbols: pinned literally by the Phase 8 guards; never written.
FIXED_KEYS = ("commit", "main_commit", "test_symbols", "removed_on_main", "shared_paths")
TRACE_ROW = re.compile(r"^\| `([^`]+)` \| `([^`]+)` \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
RENAMED = re.compile(r"Renamed and replaced `([^`]+)`")


class Refused(Exception):
    """A request the helper will not carry out; nothing is written."""


def guard_functions(root: Path) -> dict:
    """Run the guard's fingerprint functions from test_phase8_docs.py's own source, with the guard's paths for root."""
    source = (root / GUARD_MODULE).read_text(encoding="utf-8")
    namespace: dict = {"ROOT": root, "TESTS": root / "apps" / "api" / "tests", "Path": Path}
    exec("import ast, hashlib, re", namespace)
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef) and node.name in GUARD_FUNCTIONS:
            exec(compile(ast.get_source_segment(source, node), str(root / GUARD_MODULE), "exec"), namespace)
    missing = [name for name in GUARD_FUNCTIONS if name not in namespace]
    if missing:
        raise Refused(f"{GUARD_MODULE.as_posix()} no longer defines {', '.join(missing)}")
    return {name: namespace[name] for name in GUARD_FUNCTIONS}


def traced_declarations(root: Path) -> set[tuple[str, str]]:
    """The (module, declaration) pairs the Phase 8 spec's section 13.3 table traces, parsed as the guard parses them:
    each row's declaration, and each declaration a row's reason names as "Renamed and replaced" (still pinned, no longer
    declared; the guard requires those to equal the removed set)."""
    text = (root / PHASE8_SPEC).read_text(encoding="utf-8")
    section = text.split("\n## 13. ", 1)[1].split("\n## ", 1)[0]
    table = section.split("### 13.3 Changes to existing tests", 1)[1].split("### 13.4", 1)[0]
    traced = set()
    for module, name, _, reason in TRACE_ROW.findall(table):
        traced.add((module, name))
        traced.update((module, old) for old in RENAMED.findall(reason))
    return traced


def module_path(root: Path, key: str) -> Path:
    return (root if "/" in key else root / "apps" / "api" / "tests") / key


def current_symbols(root: Path, functions: dict, key: str) -> dict[str, str]:
    path = module_path(root, key)
    if not path.is_file():
        raise Refused(f"{key}: no such test module")
    return functions["_test_source_symbols"](key, path.read_text(encoding="utf-8"))


def effective_entry(baseline: dict, key: str) -> dict[str, str] | None:
    if key in baseline["main_test_symbols"]:
        return baseline["main_test_symbols"][key]
    return baseline["test_symbols"].get(key)


def refresh(baseline: dict, key: str, declarations: list[str], removals: list[str], *, current: dict[str, str],
            traced: set[tuple[str, str]]) -> dict:
    """Return a new baseline in which only the named declarations of key's main_test_symbols entry changed."""
    entry = effective_entry(baseline, key)
    if entry is None:
        raise Refused(f"{key}: not pinned; pin a new module with --add")
    for name in [*declarations, *removals]:
        if (key, name) in traced:
            raise Refused(f"{key}: {name} has a Phase 8 spec 13.3 trace row; its pin stays")
    for name in declarations:
        if name not in current:
            raise Refused(f"{key}: the source declares no {name}")
    for name in removals:
        if name in current:
            raise Refused(f"{key}: the source still declares {name}; re-pin it with --declaration")
        if name not in entry:
            raise Refused(f"{key}: {name} is not pinned")
    updated = {name: current.get(name, digest) if name in declarations else digest
               for name, digest in entry.items() if name not in removals}
    for name in declarations:
        updated.setdefault(name, current[name])
    result = dict(baseline)
    result["main_test_symbols"] = {**baseline["main_test_symbols"], key: updated}
    return result


def add(baseline: dict, key: str, *, current: dict[str, str], modules: set[str]) -> dict:
    """Return a new baseline with key pinned, all its current declarations, at the end of main_test_symbols."""
    if effective_entry(baseline, key) is not None:
        raise Refused(f"{key}: already pinned; re-pin its declarations with --module")
    if key not in modules:
        raise Refused(f"{key}: not a current test module")
    if key.startswith("evaluation/tests/"):
        raise Refused(f"{key}: a new evaluation/tests module is outside the pinned harness set")
    result = dict(baseline)
    result["main_test_symbols"] = {**baseline["main_test_symbols"], key: dict(current)}
    return result


def drift(baseline: dict, key: str, *, current: dict[str, str], traced: set[tuple[str, str]]) -> list[str]:
    """Lines naming each untraced declaration of key whose pin differs from the source (empty when it is in step)."""
    entry = effective_entry(baseline, key)
    if entry is None:
        return [f"{key}: not pinned"]
    lines = []
    for name in [*current, *(name for name in entry if name not in current)]:
        if entry.get(name) == current.get(name) or (key, name) in traced:
            continue
        state = "not pinned" if name not in entry else "no longer declared" if name not in current else "pin differs"
        lines.append(f"{key}: {name}: {state}")
    return lines


def write_baseline(path: Path, before: dict, after: dict, raw: bytes, key: str) -> None:
    for name in FIXED_KEYS:
        if after[name] != before[name]:
            raise Refused(f"refusing to write {name}")
    others = [module for module in {*before["main_test_symbols"], *after["main_test_symbols"]} if module != key]
    if any(before["main_test_symbols"].get(module) != after["main_test_symbols"].get(module) for module in others):
        raise Refused("refusing to write another module's entry")
    if list(after) != list(before):
        raise Refused("refusing to change the baseline's keys")
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = json.dumps(after, indent=2, ensure_ascii=False).replace("\n", newline) + newline
    path.write_bytes(text.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--module", metavar="KEY")
    action.add_argument("--add", metavar="KEY")
    action.add_argument("--check", metavar="KEY", nargs="+")
    parser.add_argument("--declaration", metavar="NAME", nargs="+", default=[])
    parser.add_argument("--remove-declaration", metavar="NAME", nargs="+", default=[])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)")
    args = parser.parse_args(argv)
    if (args.declaration or args.remove_declaration) and not args.module:
        parser.error("--declaration and --remove-declaration go with --module")
    if args.module and not (args.declaration or args.remove_declaration):
        parser.error("--module needs --declaration or --remove-declaration")
    root = args.root.resolve()
    path = root / BASELINE
    raw = path.read_bytes()
    baseline = json.loads(raw.decode("utf-8"))
    try:
        functions = guard_functions(root)
        traced = traced_declarations(root)
        keys = args.check or [args.module or args.add]
        for key in keys:
            if functions["_phase8_test_module"](key):
                raise Refused(f"{key}: a Phase 8 test module is never pinned")
            if key in baseline["removed_on_main"]:
                raise Refused(f"{key}: listed in removed_on_main")
        if args.check:
            lines = [line for key in keys
                     for line in drift(baseline, key, current=current_symbols(root, functions, key), traced=traced)]
            print("\n".join(lines) if lines else f"in step: {', '.join(keys)}")
            return 1 if lines else 0
        key = keys[0]
        current = current_symbols(root, functions, key)
        if args.add:
            after = add(baseline, key, current=current, modules=functions["_current_test_modules"]())
            write_baseline(path, baseline, after, raw, key)
            print(f"added {key}: {len(current)} declarations")
            return 0
        after = refresh(baseline, key, args.declaration, args.remove_declaration, current=current, traced=traced)
        write_baseline(path, baseline, after, raw, key)
        print(f"{key}: re-pinned {len(args.declaration)}, removed {len(args.remove_declaration)}")
        return 0
    except Refused as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
