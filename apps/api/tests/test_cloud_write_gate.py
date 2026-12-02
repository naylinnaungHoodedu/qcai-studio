"""The cloud-write gate (Phase 11 design E2, corrected under G6 and M 5.7; D-05).

No script in scripts/ can make a cloud write outside an --execute path, and the plan-only scripts cannot start a process
at all. The rule reads each script's syntax tree (never runs it) and sorts every script into one of three pinned classes:

- Execute-capable: any script that imports subprocess, pty or multiprocessing or uses an os process call (os.system,
  os.popen, os.exec*, os.spawn*, os.posix_spawn*, os.fork*). The gate follows every process call back to the argv that
  reaches it, through helper functions and their callers (a parameter is replaced by each call's argument, a local name
  by its assignment, a call to a module function by the list that function returns, a loop name by the constant tuple it
  iterates). A gcloud or gsutil command is a write unless its verb, after the command groups, is a read verb (describe,
  list, get, ...); an argv whose program or verb cannot be read is treated as a write (fail closed). A write may reach a
  process call only inside an `if <x>.execute:` block or after an early `if not <x>.execute: ... return` guard at the top
  level of the function, at some call on its path (deploy_by_digest.py's real form, M 5.7). Printing a command is not a
  process call and is allowed. A call to a function of another repository module (a scripts/ sibling or the app
  package, the modules the plan-only walk follows) that reaches a process call, there or through further modules, is a
  process call too: deploy_by_digest._gcloud, deployment_record.gcloud_json and its describe_* reads,
  restore_drill.run_pg_tool. A script that makes one is execute-capable even with no process API of its own, and the
  argv is followed into the helper, so a write it passes outside --execute fails (unless the helper itself holds the
  guard). A reference to such a helper that is not a call (passed or bound as a value) is an unreadable argv: a write.
- Plan-only, named here: rollback_by_digest.py, monitoring_config.py, synthetic_probe.py, and stage_assets.py (owned by
  slice 11-D; absent allowed until then). Write verbs may appear as printed text (the --plan output E2, E19 and E21
  require), but the script, and every module of this repository it imports (scripts/ siblings and the app package,
  followed transitively), imports no process module and uses no os process call.
- The restore drill: restore_drill.py may start a process only with an argv[0] that resolves to the literal "pg_dump" or
  "pg_restore" (spec conflict with E2's "NO execute path", M 5.7; build plan C12); no gcloud or gsutil argv reaches a
  process call, and its Tier C steps are printed only.

A script in none of the three classes holds no gcloud or gsutil write verb at all, in any string. Docstrings and comments
are ignored everywhere. Limits (stated, not hidden): a process API reached by getattr with a computed name, by eval or by a
third-party package, and a repository helper reached by getattr or through a module object passed at run time, are
outside an AST rule; the gate refuses the literal forms (getattr(os, "system"),
__import__("subprocess"), importlib.import_module("subprocess")).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
APP_PARENT = REPO_ROOT / "apps" / "api"

PLAN_ONLY = ("rollback_by_digest.py", "monitoring_config.py", "synthetic_probe.py", "stage_assets.py")
ABSENT_ALLOWED = {"stage_assets.py": "slice 11-D"}
RESTORE_DRILL = "restore_drill.py"
PG_TOOLS = frozenset({"pg_dump", "pg_restore"})
CLOUD_CLIS = frozenset({"gcloud", "gsutil"})

PROCESS_MODULES = frozenset({"subprocess", "pty", "multiprocessing"})
OS_PROCESS = re.compile(r"(system|popen|exec[lv]p?e?|spawn[lv]p?e?|posix_spawnp?|fork|forkpty)")
SUBPROCESS_CALLS = frozenset({"run", "call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput"})
ASYNCIO_CALLS = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
# gcloud command groups: skipped while looking for the verb. Anything not a group is the verb.
GROUPS = frozenset({
    "alpha", "beta", "run", "services", "revisions", "jobs", "executions", "domain-mappings", "sql", "instances", "backups",
    "users", "databases", "operations", "storage", "buckets", "objects", "artifacts", "docker", "images", "tags",
    "repositories", "builds", "triggers", "scheduler", "secrets", "versions", "logging", "metrics", "sinks", "logs",
    "monitoring", "policies", "channels", "uptime", "dashboards", "projects", "iam", "service-accounts", "keys", "roles",
    "compute", "container", "clusters", "dns", "record-sets", "managed-zones", "pubsub", "topics", "subscriptions", "kms",
})
# Reads: allowed in plan mode (design E2). Every other verb is a write, an unknown one included (fail closed).
READ_VERBS = frozenset({"describe", "list", "get", "get-iam-policy", "read", "tail", "ls", "cat", "stat", "du", "version", "help"})

UNKNOWN = ("unknown",)
SPLAT_UNKNOWN = ("splat-unknown",)


@dataclass(frozen=True)
class Invocation:
    """One argv that can reach a process call, and the call sites on its path (innermost first)."""

    items: tuple
    sites: tuple
    inner_guarded: bool = False  # the repository helper it reaches holds the --execute guard itself

    @property
    def program(self) -> frozenset[str] | None:
        first = self.items[0] if self.items else UNKNOWN
        return first[1] if first[0] == "const" else None

    def line(self) -> int:
        return self.sites[-1][1].lineno


def _docstring_nodes(tree: ast.AST) -> set[int]:
    nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                nodes.add(id(first.value))
    return nodes


def is_write(tokens) -> bool:
    """A gcloud/gsutil argv after the program: a write unless its verb, after the command groups, is a read verb."""
    for item in tokens:
        if item[0] != "const":
            return True
        values = item[1]
        if values <= GROUPS:
            continue
        return not values <= READ_VERBS
    return True


def text_write_commands(source: str) -> list[str]:
    """The gcloud/gsutil write commands a script's strings name (printed text included; docstrings ignored)."""
    tree = ast.parse(source)
    docstrings = _docstring_nodes(tree)
    texts = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            texts.append(node.value)
        elif isinstance(node, (ast.List, ast.Tuple)):
            words = [elt.value for elt in node.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)]
            if words and words[0] in CLOUD_CLIS:
                texts.append(" ".join(words))
    found = []
    for text in texts:
        for match in re.finditer(r"\b(gcloud|gsutil)((?:\s+[A-Za-z][\w.-]*)*)", text):
            tokens = [("const", frozenset({word})) for word in match.group(2).split()]
            if is_write(tokens):
                found.append(match.group(0).strip())
    return found


class Script:
    """The syntax tree of one module, with what the gate needs to read from it."""

    def __init__(self, name: str, source: str):
        self.name = name
        self.tree = ast.parse(source)
        self.parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        self.functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions.setdefault(node.name, node)
        self.constants: dict[str, frozenset[str]] = {}
        for node in self.tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                values = self._literal_strings(node.value)
                if values is not None:
                    self.constants[node.targets[0].id] = values
        self._summaries: dict[str, list[tuple[tuple, bool]]] = {}
        self.aliases: dict[str, str] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.aliases[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for alias in node.names:
                    self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    # --- process APIs ---

    @staticmethod
    def _literal_strings(node: ast.AST) -> frozenset[str] | None:
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and node.elts and all(
            isinstance(elt, ast.Constant) and isinstance(elt.value, str) for elt in node.elts
        ):
            return frozenset(elt.value for elt in node.elts)
        return None

    def dotted(self, node: ast.AST) -> str | None:
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        parts.append(self.aliases.get(node.id, node.id))
        return ".".join(reversed(parts))

    @staticmethod
    def is_process_name(dotted: str | None) -> bool:
        if not dotted:
            return False
        head, _, last = dotted.rpartition(".")
        root = dotted.split(".")[0]
        return (
            root in ("pty", "multiprocessing")
            or (head == "subprocess" and last in SUBPROCESS_CALLS)
            or (head == "os" and bool(OS_PROCESS.fullmatch(last)))
            or (head == "asyncio" and last in ASYNCIO_CALLS)
        )

    def process_api_uses(self) -> list[str]:
        """Every process module import and every os process call or reference (the plan-only class's rule)."""
        found = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                found += [f"{self.name}:{node.lineno}: imports {alias.name}" for alias in node.names
                          if alias.name.split(".")[0] in PROCESS_MODULES]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                root = node.module.split(".")[0]
                if root in PROCESS_MODULES:
                    found.append(f"{self.name}:{node.lineno}: imports from {node.module}")
                found += [f"{self.name}:{node.lineno}: imports {node.module}.{alias.name}" for alias in node.names
                          if self.is_process_name(f"{node.module}.{alias.name}")]
            elif isinstance(node, ast.Attribute) and self.is_process_name(self.dotted(node)):
                found.append(f"{self.name}:{node.lineno}: uses {self.dotted(node)}")
            elif isinstance(node, ast.Call):
                name = self.dotted(node.func)
                literal = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
                if name in ("__import__", "importlib.import_module") and isinstance(literal, str) and literal.split(".")[0] in PROCESS_MODULES:
                    found.append(f"{self.name}:{node.lineno}: imports {literal} by name")
                if name == "getattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                    target = self.dotted(node.args[0])
                    if self.is_process_name(f"{target}.{node.args[1].value}"):
                        found.append(f"{self.name}:{node.lineno}: reaches {target}.{node.args[1].value} by getattr")
        return sorted(set(found))

    def direct_process_calls(self) -> list[ast.Call]:
        return [node for node in ast.walk(self.tree) if isinstance(node, ast.Call) and self.is_process_name(self.dotted(node.func))]

    # --- repository helpers: functions of other repository modules that reach a process call ---

    def helper_target(self, func: ast.AST, repo: Repository | None, active: frozenset = frozenset()):
        """(module, function) when `func` names a function of another repository module that reaches a process call."""
        if repo is None:
            return None
        dotted = self.dotted(func)
        if not dotted or "." not in dotted:
            return None
        module, _, name = dotted.rpartition(".")
        other = repo.script(module)
        if other is None or other is self or name not in other.functions:
            return None
        callee = other.functions[name]
        return (other, callee) if other.summary(callee, repo, active)[0] else None

    def _callee(self, call: ast.Call, repo, active: frozenset):
        if isinstance(call.func, ast.Name) and call.func.id in self.functions and call.func.id not in self.aliases:
            return self, self.functions[call.func.id]
        return self.helper_target(call.func, repo, active)

    def summary(self, fn, repo, active: frozenset = frozenset()) -> tuple[list[tuple[tuple, bool]], bool]:
        """Every argv that function `fn` passes to a process call, here or through the functions it calls (in this module
        and in other repository modules), in terms of its own parameters, each with whether `fn`'s path to it holds the
        --execute guard. The flag says a cycle or the depth limit cut the walk (such a result is not cached)."""
        if fn.name in self._summaries:
            return self._summaries[fn.name], False
        key = (self.name, fn.name)
        if key in active or len(active) > 8:
            return [], True
        active = active | {key}
        out: list[tuple[tuple, bool]] = []
        cut = False
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call) or self.enclosing_function(node) is not fn:
                continue
            guarded = self.behind_execute(fn, node)
            if self.is_process_name(self.dotted(node.func)):
                argv = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
                template = self.template(argv, fn)
                out.append((tuple(template if template is not None else [SPLAT_UNKNOWN]), guarded))
                continue
            target = self._callee(node, repo, active)
            if target is None or target[1] is fn:
                continue
            other, callee = target
            inner, inner_cut = other.summary(callee, repo, active)
            cut = cut or inner_cut
            out += [(tuple(self.substitute(items, callee, node, fn)), held or guarded) for items, held in inner]
        if not cut:
            self._summaries[fn.name] = out
        return out, cut

    def helper_uses(self, repo) -> list[tuple]:
        """(call or reference, module, function) for every use of a repository helper that reaches a process call."""
        found = []
        called = {id(node.func) for node in ast.walk(self.tree) if isinstance(node, ast.Call)}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                target = self.helper_target(node.func, repo)
                if target is not None:
                    found.append((node, *target))
            elif isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load) and id(node) not in called:
                if isinstance(self.parents.get(node), ast.Attribute):
                    continue  # the inner part of a longer dotted name
                if isinstance(node, ast.Name) and node.id not in self.aliases:
                    continue
                target = self.helper_target(node, repo)
                if target is not None:
                    found.append((node, *target))
        return found

    # --- values ---

    def enclosing_function(self, node: ast.AST):
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
        return None

    @staticmethod
    def params(fn) -> list[str]:
        if fn is None:
            return []
        args = fn.args
        names = [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
        return names + ([args.vararg.arg] if args.vararg else [])

    def _assignment(self, name: str, fn) -> ast.AST | None:
        scope = fn if fn is not None else self.tree
        values = [node.value for node in ast.walk(scope) if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)]
        return values[-1] if len(values) == 1 else None

    def _loop_values(self, name: str, node: ast.AST) -> frozenset[str] | None | bool:
        """The constant values a loop or comprehension binds to `name` around `node`; False when none binds it."""
        current = node
        while current in self.parents:
            parent = self.parents[current]
            generators = []
            if isinstance(parent, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                generators = parent.generators
            elif isinstance(parent, ast.For) and current in parent.body:
                generators = [parent]
            for generator in generators:
                if isinstance(generator.target, ast.Name) and generator.target.id == name:
                    iterable = generator.iter
                    if isinstance(iterable, ast.Name) and iterable.id in self.constants:
                        return self.constants[iterable.id]
                    return self._literal_strings(iterable)
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                break
            current = parent
        return False

    def item(self, expr: ast.AST | None, fn, *, neutral: bool = False, depth: int = 0):
        """One argv element: ("const", values), ("param", name) or UNKNOWN."""
        if expr is None or depth > 8:
            return UNKNOWN
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return ("const", frozenset({expr.value}))
        if isinstance(expr, ast.Name):
            if expr.id in self.params(fn):
                return UNKNOWN if neutral else ("param", expr.id)
            looped = self._loop_values(expr.id, expr)
            if looped is not False:
                return ("const", looped) if looped else UNKNOWN
            assigned = self._assignment(expr.id, fn)
            if assigned is not None:
                return self.item(assigned, fn, neutral=neutral, depth=depth + 1)
            if expr.id in self.constants and len(self.constants[expr.id]) == 1:
                return ("const", self.constants[expr.id])
            return UNKNOWN
        if isinstance(expr, ast.BoolOp):
            values = [self.item(value, fn, neutral=True, depth=depth + 1) for value in expr.values]
            consts = [value[1] for value in values if value[0] == "const"]
            return ("const", frozenset().union(*consts)) if consts else UNKNOWN
        if isinstance(expr, ast.Call) and self.dotted(expr.func) == "shutil.which" and expr.args:
            return self.item(expr.args[0], fn, neutral=neutral, depth=depth + 1)
        return UNKNOWN

    def template(self, expr: ast.AST | None, fn, *, neutral: bool = False, depth: int = 0) -> list | None:
        """A whole argv: a list of items, ("splat", param) for an argv spread from a parameter, or None if unreadable."""
        if expr is None or depth > 8:
            return None
        if isinstance(expr, (ast.List, ast.Tuple)):
            items = []
            for elt in expr.elts:
                if isinstance(elt, ast.Starred):
                    items += self.template(elt.value, fn, neutral=neutral, depth=depth + 1) or [SPLAT_UNKNOWN]
                else:
                    items.append(self.item(elt, fn, neutral=neutral, depth=depth + 1))
            return items
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            left = self.template(expr.left, fn, neutral=neutral, depth=depth + 1)
            right = self.template(expr.right, fn, neutral=neutral, depth=depth + 1)
            return left + right if left is not None and right is not None else None
        if isinstance(expr, ast.Name):
            if expr.id in self.params(fn):
                return [SPLAT_UNKNOWN] if neutral else [("splat", expr.id)]
            assigned = self._assignment(expr.id, fn)
            if assigned is not None:
                return self.template(assigned, fn, neutral=neutral, depth=depth + 1)
            return None
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in self.functions:
            callee = self.functions[expr.func.id]
            returns = [node.value for node in ast.walk(callee) if isinstance(node, ast.Return) and node.value is not None]
            if len(returns) == 1:
                return self.template(returns[0], callee, neutral=True, depth=depth + 1)
            return None
        if isinstance(expr, (ast.Constant, ast.JoinedStr)):  # a shell string (os.system): split its constant words
            if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                return [("const", frozenset({word})) for word in expr.value.split()] or None
            head = expr.values[0] if expr.values else None
            if isinstance(head, ast.Constant) and isinstance(head.value, str) and head.value.split():
                return [("const", frozenset({word})) for word in head.value.split()] + [SPLAT_UNKNOWN]
            return None
        return None

    def call_sites(self, name: str) -> list[tuple]:
        return [(self.enclosing_function(node), node) for node in ast.walk(self.tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name]

    def bind(self, fn, call: ast.Call) -> dict[str, object]:
        args = fn.args
        positional = [arg.arg for arg in (*args.posonlyargs, *args.args)]
        bound: dict[str, object] = {}
        extras = []
        for index, value in enumerate(call.args):
            if isinstance(value, ast.Starred):
                extras.append(value)
            elif index < len(positional):
                bound[positional[index]] = value
            else:
                extras.append(value)
        for keyword in call.keywords:
            if keyword.arg:
                bound[keyword.arg] = keyword.value
        if args.vararg:
            bound[args.vararg.arg] = ast.List(elts=extras, ctx=ast.Load())
        return bound

    def substitute(self, items, callee, call: ast.Call, caller) -> list:
        """`items` (in `callee`'s parameters) with each parameter replaced by what `call`, inside `caller`, passes."""
        bound = self.bind(callee, call)
        substituted = []
        for item in items:
            if item[0] == "param":
                substituted.append(self.item(bound.get(item[1]), caller))
            elif item[0] == "splat":
                substituted += self.template(bound.get(item[1]), caller) or [SPLAT_UNKNOWN]
            else:
                substituted.append(item)
        return substituted

    def invocations(self, repo: Repository | None = None) -> list[Invocation]:
        """Every argv that reaches a process call: this module's own and, with `repo`, every argv it passes to a
        repository helper that reaches one."""
        found = []
        for call in self.direct_process_calls():
            fn = self.enclosing_function(call)
            argv = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "args"), None)
            template = self.template(argv, fn)
            found += self._expand(template if template is not None else [SPLAT_UNKNOWN], fn, ((fn, call),), 0)
        for node, other, callee in self.helper_uses(repo) if repo is not None else []:
            fn = self.enclosing_function(node)
            if not isinstance(node, ast.Call):  # the helper passed or bound as a value: its argv cannot be read
                found += self._expand([SPLAT_UNKNOWN], fn, ((fn, node),), 0)
                continue
            for items, held in other.summary(callee, repo)[0]:
                found += self._expand(self.substitute(items, callee, node, fn), fn, ((fn, node),), 0, inner_guarded=held)
        return found

    def _expand(self, items: list, fn, sites: tuple, depth: int, inner_guarded: bool = False) -> list[Invocation]:
        referenced = {item[1] for item in items if item[0] in ("param", "splat")}
        callers = self.call_sites(fn.name) if fn is not None and referenced and depth < 8 else []
        if not callers:
            resolved = [UNKNOWN if item[0] == "param" else SPLAT_UNKNOWN if item[0] == "splat" else item for item in items]
            return [Invocation(tuple(resolved), sites, inner_guarded)]
        out = []
        for caller, call in callers:
            out += self._expand(self.substitute(items, fn, call, caller), caller, (*sites, (caller, call)), depth + 1, inner_guarded)
        return out

    # --- the execute guard ---

    @staticmethod
    def _is_execute(test: ast.AST) -> bool:
        if isinstance(test, ast.Attribute) and test.attr == "execute":
            return True
        if isinstance(test, ast.Name) and test.id == "execute":
            return True
        return isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) and any(Script._is_execute(value) for value in test.values)

    @staticmethod
    def _exits(body: list[ast.stmt]) -> bool:
        last = body[-1] if body else None
        if isinstance(last, (ast.Return, ast.Raise)):
            return True
        return isinstance(last, ast.Expr) and isinstance(last.value, ast.Call) and (
            (isinstance(last.value.func, ast.Attribute) and last.value.func.attr == "exit")
        )

    def behind_execute(self, fn, node: ast.AST) -> bool:
        if fn is None:
            return False
        current = node
        while current is not fn and current in self.parents:
            parent = self.parents[current]
            if isinstance(parent, ast.If) and current in parent.body and self._is_execute(parent.test):
                return True
            if parent is fn:
                break
            current = parent
        if current not in fn.body:
            return False
        for statement in fn.body[: fn.body.index(current)]:
            if (isinstance(statement, ast.If) and isinstance(statement.test, ast.UnaryOp) and isinstance(statement.test.op, ast.Not)
                    and self._is_execute(statement.test.operand) and self._exits(statement.body) and not statement.orelse):
                return True
        return False

    def callers_guarded(self, fn, seen: frozenset = frozenset()) -> bool:
        if fn is None or fn.name in seen:
            return False
        callers = self.call_sites(fn.name)
        return bool(callers) and all(
            self.behind_execute(caller, call) or self.callers_guarded(caller, seen | {fn.name}) for caller, call in callers
        )

    def guarded(self, invocation: Invocation) -> bool:
        return (invocation.inner_guarded or any(self.behind_execute(fn, node) for fn, node in invocation.sites)
                or self.callers_guarded(invocation.sites[-1][0]))


def _repository_file(dotted: str) -> Path | None:
    """The file of a repository module named by an absolute import: a scripts/ sibling, or an app package module."""
    parts = dotted.split(".")
    if parts[0] == "app":
        for path in (APP_PARENT.joinpath(*parts).with_suffix(".py"), APP_PARENT.joinpath(*parts, "__init__.py")):
            if path.is_file():
                return path
        return None
    sibling = SCRIPTS_ROOT / f"{parts[0]}.py"
    return sibling if len(parts) == 1 and sibling.is_file() else None


class Repository:
    """The modules a script's imports resolve to: the scripts under test first (a scripts/ sibling by its file name),
    then `modules` (dotted name to source, standing in for the repository in planted fixtures), else the files."""

    def __init__(self, scripts: dict[str, str], modules: dict[str, str] | None = None):
        self.scripts = scripts
        self.modules = modules
        self._cache: dict[str, Script | None] = {}

    def script(self, dotted: str) -> Script | None:
        if dotted not in self._cache:
            source = None
            if "." not in dotted and f"{dotted}.py" in self.scripts:
                source = self.scripts[f"{dotted}.py"]
            elif self.modules is not None:
                source = self.modules.get(dotted)
            else:
                path = _repository_file(dotted)
                source = path.read_text(encoding="utf-8") if path is not None else None
            self._cache[dotted] = Script(dotted, source) if source is not None else None
        return self._cache[dotted]


def is_cloud_write(invocation: Invocation) -> bool:
    """A gcloud/gsutil write, or an argv whose program cannot be read (which might be one)."""
    program = invocation.program
    if program is None:
        return True
    return bool(program & CLOUD_CLIS) and is_write(invocation.items[1:])


def classify(name: str, script: Script, repo: Repository | None = None) -> str:
    if name == RESTORE_DRILL:
        return "restore drill"
    if name in PLAN_ONLY:
        return "plan-only"
    if script.process_api_uses() or (repo is not None and script.helper_uses(repo)):
        return "execute-capable"
    return "none"


def _module_file(dotted: str, importer: Path | None, level: int) -> list[Path]:
    """The repository files an import loads: a scripts/ sibling, or the app package and its parents (apps/api/app)."""
    if level:
        if importer is None:
            return []
        base = importer.parent
        for _ in range(level - 1):
            base = base.parent
        parts = dotted.split(".") if dotted else []
        candidates = [base.joinpath(*parts).with_suffix(".py") if parts else base / "__init__.py", base.joinpath(*parts, "__init__.py")]
        return [path for path in candidates if path.is_file()][:1]
    parts = dotted.split(".")
    if parts[0] == "app":
        files = []
        for end in range(1, len(parts) + 1):
            for path in (APP_PARENT.joinpath(*parts[:end]).with_suffix(".py"), APP_PARENT.joinpath(*parts[:end], "__init__.py")):
                if path.is_file():
                    files.append(path)
        return files
    sibling = SCRIPTS_ROOT / f"{parts[0]}.py"
    return [sibling] if len(parts) == 1 and sibling.is_file() else []


def imported_process_uses(name: str, source: str, modules: dict[str, str] | None = None, path: Path | None = None) -> list[str]:
    """Process API uses in a script and in every repository module it imports, transitively. `modules` (dotted name to
    source) stands in for the repository for planted fixtures."""
    found = Script(name, source).process_api_uses()
    seen: set[str] = set()
    pending = [(name, source, path)]
    while pending:
        current, text, location = pending.pop()
        for node in ast.walk(ast.parse(text)):
            targets = []
            if isinstance(node, ast.Import):
                targets = [(alias.name, 0) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                targets = [(base, node.level)] + [(f"{base}.{alias.name}" if base else alias.name, node.level) for alias in node.names]
            for dotted, level in targets:
                if modules is not None:
                    if level == 0 and dotted in modules and dotted not in seen:
                        seen.add(dotted)
                        found += Script(dotted, modules[dotted]).process_api_uses()
                        pending.append((dotted, modules[dotted], None))
                    continue
                for file in _module_file(dotted, location, level):
                    key = str(file)
                    if key in seen:
                        continue
                    seen.add(key)
                    text_of = file.read_text(encoding="utf-8")
                    found += [f"{current} -> {problem}" for problem in Script(file.relative_to(REPO_ROOT).as_posix(), text_of).process_api_uses()]
                    pending.append((file.relative_to(REPO_ROOT).as_posix(), text_of, file))
    return sorted(set(found))


def gate(scripts: dict[str, str], modules: dict[str, str] | None = None) -> list[str]:
    """Every violation of the three-class rule in `scripts` (file name to source). Empty means the gate passes."""
    problems = []
    repo = Repository(scripts, modules)
    for name, source in sorted(scripts.items()):
        script = Script(name, source)
        kind = classify(name, script, repo)
        if kind == "plan-only":
            problems += [f"{name} is plan-only and may start no process: {use}"
                         for use in imported_process_uses(name, source, modules, SCRIPTS_ROOT / name if modules is None else None)]
        elif kind == "restore drill":
            for invocation in script.invocations(repo):
                program = invocation.program
                if program is None or not program <= PG_TOOLS:
                    shown = sorted(program) if program else "an argv it cannot read"
                    problems.append(f"{name}:{invocation.line()}: restore_drill may run only pg_dump and pg_restore, not {shown}")
        elif kind == "execute-capable":
            for invocation in script.invocations(repo):
                if is_cloud_write(invocation) and not script.guarded(invocation):
                    shown = " ".join(sorted(item[1])[0] if item[0] == "const" else "?" for item in invocation.items[:5])
                    problems.append(f"{name}:{invocation.line()}: a cloud write ({shown} ...) reaches a process call outside --execute")
        else:
            problems += [f"{name} is in no class and names a cloud write: {command}" for command in text_write_commands(source)]
    return problems


def _real_scripts() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(SCRIPTS_ROOT.glob("*.py"))}


def test_every_cloud_write_verb_sits_behind_execute():
    scripts = _real_scripts()
    assert gate(scripts) == []
    # Not vacuous: the gate reads deploy_by_digest.py's two writes (the deploy and the traffic pin), built in helper list
    # literals and passed to _gcloud, and finds each behind the early `if not args.execute: return` guard; its three reads
    # (the digest, the digest's provenance, slice 11-E's gate, and the service) need no guard, and deployment_record.py's
    # describes are reads.
    deploy = Script("deploy_by_digest.py", scripts["deploy_by_digest.py"])
    assert classify("deploy_by_digest.py", deploy) == "execute-capable"
    writes = [invocation for invocation in deploy.invocations() if is_cloud_write(invocation)]
    assert [tuple(sorted(item[1])[0] for item in invocation.items[1:3]) for invocation in writes] == [("run", "deploy"), ("run", "services")]
    assert all(deploy.guarded(invocation) for invocation in writes)
    reads = [invocation for invocation in deploy.invocations() if not is_cloud_write(invocation)]
    assert len(reads) == 3 and all(invocation.program == {"gcloud"} for invocation in reads)
    read_verbs = sorted(tuple(sorted(item[1])[0] for item in invocation.items[1:5] if item[0] == "const") for invocation in reads)
    assert read_verbs == [("artifacts", "docker", "images", "describe")] * 2 + [("run", "services", "describe")], read_verbs
    record = Script("deployment_record.py", scripts["deployment_record.py"])
    assert classify("deployment_record.py", record) == "execute-capable"
    assert len(record.invocations()) == 2 and not any(is_cloud_write(invocation) for invocation in record.invocations())


def test_plan_only_scripts_call_no_process_api():
    scripts = _real_scripts()
    for name in PLAN_ONLY:
        if name in ABSENT_ALLOWED and name not in scripts:
            continue  # owned by slice 11-D: absent allowed until then
        assert name in scripts, name
        assert imported_process_uses(name, scripts[name], path=SCRIPTS_ROOT / name) == [], name
    # Printed write verbs are allowed in this class, and the plans really print them.
    assert any(command.startswith("gcloud alpha monitoring policies create") for command in text_write_commands(scripts["monitoring_config.py"]))
    assert any(command.startswith("gcloud run services update-traffic") for command in text_write_commands(scripts["rollback_by_digest.py"]))
    # The import walk reaches the app package monitoring_config imports, and through it more modules.
    walked = imported_process_uses("monitoring_config.py", scripts["monitoring_config.py"], {"app.core.log_events": "import subprocess\n"})
    assert walked == ["app.core.log_events:1: imports subprocess"]


def test_restore_drill_runs_only_pg_dump_and_pg_restore():
    source = _real_scripts()[RESTORE_DRILL]
    drill = Script(RESTORE_DRILL, source)
    invocations = drill.invocations()
    # Every argv that reaches run_pg_tool's subprocess.run, followed through client_major (a loop over PG_TOOLS) and _tool
    # (called with literal tool names): each program resolves to pg_dump or pg_restore, and both are used.
    assert invocations and all(invocation.program and invocation.program <= PG_TOOLS for invocation in invocations)
    assert set().union(*(invocation.program for invocation in invocations)) == PG_TOOLS
    assert gate({RESTORE_DRILL: source}) == []
    # Its Tier C gcloud steps are printed text only.
    assert any(command.startswith("gcloud sql instances delete") for command in text_write_commands(source))


def test_every_script_is_classified_or_has_no_write_verb():
    scripts = _real_scripts()
    repo = Repository(scripts)  # a script that reaches a process through a repository helper is execute-capable
    kinds = {name: classify(name, Script(name, source), repo) for name, source in scripts.items()}
    assert kinds[RESTORE_DRILL] == "restore drill"
    assert {name for name, kind in kinds.items() if kind == "plan-only"} == {name for name in PLAN_ONLY if name in scripts}
    assert {"deploy_by_digest.py", "deployment_record.py"} <= {name for name, kind in kinds.items() if kind == "execute-capable"}
    unclassified = [name for name, kind in kinds.items() if kind == "none"]
    assert unclassified, "the fourth group exists: scripts with no process API, which may name no cloud write"
    assert {name: text_write_commands(scripts[name]) for name in unclassified} == {name: [] for name in unclassified}
    # Docstrings are not commands: deploy_by_digest.py's docstring names "gcloud run deploy", and is ignored.
    assert "gcloud run deploy" in ast.get_docstring(ast.parse(scripts["deploy_by_digest.py"]))
    assert text_write_commands('"""Run gcloud run deploy by hand."""\nNOTE = "ok"\n') == []


DEPLOY_LIKE = '''
import subprocess

def _gcloud(arguments):
    return subprocess.run(["gcloud", *arguments], check=True)

def deploy_command(service):
    return ["run", "deploy", service, "--quiet"]

def main(args):
    command = deploy_command(args.service)
    print("gcloud", " ".join(command))
    _gcloud(["run", "services", "describe", args.service])
{guard}    _gcloud(command)
    return 0
'''
EARLY_RETURN = "    if not args.execute:\n        print(\"Plan only.\")\n        return 0\n"


def _deploy_without_its_guard() -> str:
    source = _real_scripts()["deploy_by_digest.py"]
    guard = '    if not args.execute:\n        print("Plan only. Nothing was changed; rerun with --execute to deploy.")\n        return 0\n'
    normalised = source.replace("\r\n", "\n")
    assert normalised.count(guard) == 1
    return normalised.replace(guard, "")


def test_the_gate_fails_on_planted_violations():
    planted = {
        # An execute-capable script whose write verb reaches subprocess.run outside execute.
        "deploy_like.py": DEPLOY_LIKE.format(guard=""),
        # The real deploy_by_digest.py with its early return removed (build plan C14 mutation (a)).
        "deploy_by_digest.py": _deploy_without_its_guard(),
        # gsutil through os.system, and a write whose verb cannot be read (fail closed).
        "shell_like.py": "import os\n\ndef main(target):\n    os.system('gsutil rm ' + target)\n",
        "opaque.py": "import subprocess\n\ndef main(argv):\n    subprocess.run(argv)\n\nmain(['git', 'status'])\nmain(load())\n",
    }
    problems = gate(planted)
    assert [problem.split(":", 1)[0] for problem in problems] == ["deploy_by_digest.py", "deploy_by_digest.py", "deploy_like.py",
                                                                    "opaque.py", "shell_like.py"], problems
    assert all("outside --execute" in problem for problem in problems)
    # Plan-only scripts: importing subprocess, calling os.system, reaching it by getattr or by name, or through a module.
    plan_only = {
        "rollback_by_digest.py": "import subprocess\nprint('gcloud run deploy x')\n",
        "monitoring_config.py": "import os\nos.system('true')\n",
        "synthetic_probe.py": "import os\nrun = getattr(os, 'system')\n",
        "stage_assets.py": "import helper_module\n",
    }
    problems = gate(plan_only, modules={"helper_module": "from subprocess import run\n"})
    assert {problem.split(" ", 1)[0] for problem in problems} == set(plan_only), problems
    assert all("is plan-only and may start no process" in problem for problem in problems)
    assert any("helper_module:1: imports from subprocess" in problem for problem in problems)
    assert gate({"synthetic_probe.py": "import importlib\nimportlib.import_module('subprocess')\n"}, modules={})
    # The restore drill calling psql, or passing a gcloud argv to its pg_dump/pg_restore runner.
    psql = "import subprocess\nPG_TOOLS = ('pg_dump', 'pg_restore')\n\ndef create():\n    subprocess.run(['psql', '-c', 'CREATE DATABASE x'])\n"
    gcloud = ("import subprocess\n\ndef run_pg_tool(argv):\n    return subprocess.run(argv)\n\n"
              "def teardown():\n    run_pg_tool(['gcloud', 'sql', 'instances', 'delete', 'x'])\n")
    for source, shown in ((psql, "['psql']"), (gcloud, "['gcloud']")):
        (problem,) = gate({RESTORE_DRILL: source})
        assert problem.endswith(f"restore_drill may run only pg_dump and pg_restore, not {shown}"), problem
    # A script in no class may not name a cloud write, even as text.
    (problem,) = gate({"notes.py": "STEP = 'gcloud sql instances patch qcai-db --tier db-custom-2'\n"})
    assert problem == "notes.py is in no class and names a cloud write: gcloud sql instances patch qcai-db"
    # A write made through a repository helper, next to the real scripts: the helper's argv is followed into
    # deploy_by_digest._gcloud, deployment_record.gcloud_json or restore_drill.run_pg_tool. A script with no process API of
    # its own (uses_helper.py) is execute-capable through the helper; so is one that imports subprocess itself.
    helpers = {
        "uses_helper.py": "from deploy_by_digest import _gcloud\n\n_gcloud(['run', 'deploy', 'qcai-api', '--image', 'x'])\n",
        "uses_helper_exec.py": ("import subprocess\nfrom deploy_by_digest import _gcloud\n\n"
                                "def main():\n    _gcloud(['sql', 'instances', 'delete', 'qcai-db'])\n"),
        "uses_module.py": "import deployment_record\n\ndef main(args):\n    deployment_record.gcloud_json(['sql', 'instances', 'patch', 'qcai-db'])\n",
        "uses_drill.py": "from restore_drill import run_pg_tool as tool\n\ndef main():\n    tool(['gcloud', 'storage', 'rm', 'gs://x'], env={})\n",
        "uses_local.py": ("from deploy_by_digest import _gcloud\n\ndef nuke(name):\n    _gcloud(['sql', 'instances', 'delete', name])\n\n"
                          "def main(args):\n    nuke(args.instance)\n"),
        "uses_value.py": "import deploy_by_digest\n\nRUN = deploy_by_digest._gcloud\n",
    }
    scripts = _real_scripts()
    assert classify("uses_helper.py", Script("uses_helper.py", helpers["uses_helper.py"])) == "none"  # without the walk
    assert classify("uses_helper.py", Script("uses_helper.py", helpers["uses_helper.py"]), Repository(scripts)) == "execute-capable"
    problems = gate({**scripts, **helpers})
    assert problems == [
        "uses_drill.py:4: a cloud write (gcloud storage rm gs://x ...) reaches a process call outside --execute",
        "uses_helper.py:3: a cloud write (gcloud run deploy qcai-api --image ...) reaches a process call outside --execute",
        "uses_helper_exec.py:5: a cloud write (gcloud sql instances delete qcai-db ...) reaches a process call outside --execute",
        "uses_local.py:7: a cloud write (gcloud sql instances delete ? ...) reaches a process call outside --execute",
        "uses_module.py:4: a cloud write (gcloud sql instances patch qcai-db ...) reaches a process call outside --execute",
        "uses_value.py:3: a cloud write (? ...) reaches a process call outside --execute",
    ], problems
    # Through a further module (a wrapper around the helper), and from the restore drill, whose allow-list a gcloud read
    # reached through a helper breaks too.
    wrapper = {"wrapper": "from deploy_by_digest import _gcloud\n\ndef nuke(name):\n    _gcloud(['sql', 'instances', 'delete', name])\n"}
    (problem,) = gate({"deploy_by_digest.py": scripts["deploy_by_digest.py"], "ops.py": "from wrapper import nuke\n\nnuke('qcai-db')\n"},
                      modules=wrapper)
    assert problem == "ops.py:3: a cloud write (gcloud sql instances delete qcai-db ...) reaches a process call outside --execute"
    (problem,) = gate({RESTORE_DRILL: "from deploy_by_digest import _gcloud\n\ndef teardown():\n    _gcloud(['sql', 'backups', 'list'])\n"})
    assert problem.endswith("restore_drill may run only pg_dump and pg_restore, not ['gcloud']"), problem


def test_the_gate_passes_on_planted_compliant_scripts():
    compliant = {
        # A plan-only script that prints write commands.
        "monitoring_config.py": "print('gcloud run deploy qcai-api --image x@sha256:0')\nprint('gcloud sql instances delete x')\n",
        # An execute-capable script whose write sits behind the early-return guard, and one inside `if args.execute:`.
        "deploy_like.py": DEPLOY_LIKE.format(guard=EARLY_RETURN),
        "block_like.py": "import subprocess\n\ndef main(args):\n    if args.execute:\n        subprocess.run(['gcloud', 'run', 'deploy', 'x'])\n",
        # A helper whose only caller is behind the guard; git and gcloud reads anywhere.
        "helper_like.py": ("import subprocess\n\ndef pin():\n    subprocess.run(['gcloud', 'run', 'services', 'update-traffic', 'x'])\n\n"
                           "def main(args):\n    subprocess.run(['git', 'rev-parse', 'HEAD'])\n    subprocess.run(['gcloud', 'sql', 'backups', 'list'])\n"
                           "    if not args.execute:\n        return 0\n    pin()\n"),
        # The restore drill's real shape: a runner called with literal tools and from a loop over the allow-list.
        RESTORE_DRILL: ("import subprocess\nPG_TOOLS = ('pg_dump', 'pg_restore')\n\ndef run_pg_tool(argv):\n    return subprocess.run(argv)\n\n"
                        "def version(tool):\n    return run_pg_tool([tool, '--version'])\n\ndef local():\n"
                        "    majors = {tool: version(tool) for tool in PG_TOOLS}\n    run_pg_tool(['pg_dump', '--format=custom'])\n"
                        "    print('gcloud sql instances delete scratch')\n"),
        # A script in no class may say gcloud in a docstring and name reads.
        "notes.py": '"""Run gcloud run deploy by hand, after approval."""\nSTEP = "gcloud sql backups list --instance qcai-db"\n',
    }
    assert gate(compliant) == []
    # Repository helpers: a write passed to one inside `if args.execute:`, a read helper called anywhere, and a helper
    # that holds the guard itself (an early return on execute inside the helper module).
    helpers = {
        "uses_helper.py": "from deploy_by_digest import _gcloud\n\ndef main(args):\n    if args.execute:\n        _gcloud(['run', 'deploy', 'x'])\n",
        "uses_read.py": "from deployment_record import describe_service\n\ndescribe_service('qcai-api', 'project', 'region')\n",
        "uses_guarded.py": "from guarded_helper import deploy\n\ndeploy(parsed)\n",
    }
    guarded_helper = {"guarded_helper": ("import subprocess\n\ndef deploy(args):\n    if not args.execute:\n        return 0\n"
                                         "    subprocess.run(['gcloud', 'run', 'deploy', 'x'])\n")}
    scripts = _real_scripts()
    assert gate({"deploy_by_digest.py": scripts["deploy_by_digest.py"], "deployment_record.py": scripts["deployment_record.py"],
                 **helpers}, modules=guarded_helper) == []
    repo = Repository(scripts, guarded_helper)
    assert all(classify(name, Script(name, source), repo) == "execute-capable" for name, source in helpers.items())
