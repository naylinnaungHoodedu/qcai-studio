"""Every logging call in apps/api/app has a constant message and registered fields (Phase 11 design E18; plan H, I, 13.8).

The rule is read from the source, not from a run, so a line that no test reaches is checked too. For each logging call
(a `debug`/`info`/`warning`/`error`/`exception`/`critical`/`log` call on a logger, and app.core.after_commit's deferred
line) it requires:

- a constant message: a string literal, or a name or lookup whose every value the source proves is one (a literal
  bound once, a dict of literals, a parameter whose every caller passes one); never a %-argument, an f-string, a
  concatenation or a .format call;
- every value in `extra={FIELDS: {...}}` (the json_fields key), with exactly one discriminator (`event`, `event_type`
  or `job`) whose every value is a registered name in app.core.log_events, and every other field registered for it;
- no field named in log_events.DENYLIST, and no exception text as a field value (only its class, `type(exc).__name__`);
- for every security event (the mirror line of security_log.record_security_event, read for each call of it, its
  async form and the routes' helpers included): a registered event_type and registered `details` keys.

Dictionary keys and string values are followed through the source: literals, spreads, comprehensions over literal
tuples, local assignments and item assignments, the returned dict of an application function, and a function's
parameters through every call of it in the application (forwarded keyword arguments included). Anything the reading
cannot prove is a violation, so the rule fails closed. EXEMPT is empty and pinned: no module or call is exempt.
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from dataclasses import dataclass, field
import functools
from pathlib import Path
import textwrap

import pytest

from app.core import log_events

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
LOG_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log"})
DISCRIMINATORS = ("event", "event_type", "job")
ALLOWED_KEYWORDS = frozenset({"extra", "exc_info", "stack_info", "stacklevel"})
# Calls that run their first argument with the rest: a call through one of them is a call of that function.
FORWARDERS = frozenset({"run_in_threadpool", "partial", "to_thread"})
# The deferred form (core/after_commit.log_after_commit(db, logger, level, message, fields)) is a logging call too.
DEFERRED = ("app.core.after_commit", "log_after_commit")
# No module and no call is exempt from the rule (design E18); this stays empty.
EXEMPT: tuple[str, ...] = ()
_MAX_DEPTH = 40


@dataclass(frozen=True)
class Registry:
    events: dict
    security_event_types: dict
    jobs: dict
    security_line_fields: frozenset
    security_detail_fields: frozenset
    denylist: frozenset


APP_REGISTRY = Registry(log_events.EVENTS, log_events.SECURITY_EVENT_TYPES, log_events.JOBS, log_events.SECURITY_LINE_FIELDS,
                        log_events.SECURITY_DETAIL_FIELDS, log_events.DENYLIST)


class Unproven(Exception):
    """A value the source reading cannot prove."""


class LoopItem(ast.expr):
    """What a loop variable is bound to: an element of `iter` (`index`: its position in a tuple target, or None)."""

    _fields = ("iter",)

    def __init__(self, iter: ast.expr, index: int | None) -> None:  # noqa: A002 - the ast field name
        super().__init__()
        self.iter = iter
        self.index = index


@dataclass
class Module:
    name: str
    path: Path
    tree: ast.Module
    parents: dict = field(default_factory=dict)
    imports: dict = field(default_factory=dict)  # local name -> (module, attribute or None)
    defs: dict = field(default_factory=dict)  # top-level name -> FunctionDef
    assigns: dict = field(default_factory=dict)  # module-level name -> [value expressions]


@dataclass(frozen=True)
class Scope:
    module: Module
    function: ast.AST | None  # the innermost enclosing function, or None at module level


class Source:
    """The parsed application package: modules, their imports and definitions, and every call."""

    def __init__(self, root: Path, package: str = "app") -> None:
        self.root = root
        self.modules: dict[str, Module] = {}
        for path in sorted(root.rglob("*.py")):
            relative = path.relative_to(root).with_suffix("")
            parts = [package, *relative.parts]
            if parts[-1] == "__init__":
                parts = parts[:-1]
            name = ".".join(parts)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            module = Module(name, path, tree)
            for parent in ast.walk(tree):
                for child in ast.iter_child_nodes(parent):
                    module.parents[child] = parent
            self.modules[name] = module
        for module in self.modules.values():
            self._index(module)
        self._own: dict[int, list] = {}
        self._scopes: dict[int, Scope] = {}
        self._callees: dict[int, tuple | None] = {}
        self._sites: dict[int, list] = {}
        self._reading: set[tuple[int, str]] = set()
        # (function, parameter) -> the argument of the call being read (a helper's result is read with its own call's
        # arguments, not with every caller's).
        self._bound: dict[tuple[int, str], list] = {}
        self.methods: dict[str, list] = {}
        self.calls_by_name: dict[str, list] = {}
        for module in self.modules.values():
            for node in ast.walk(module.tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and isinstance(module.parents.get(node), ast.ClassDef):
                    self.methods.setdefault(node.name, []).append((module, node))
                elif isinstance(node, ast.Call):
                    func = node.func
                    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                    if name in FORWARDERS and node.args:
                        first = node.args[0]
                        name = first.id if isinstance(first, ast.Name) else first.attr if isinstance(first, ast.Attribute) else None
                    if name:
                        self.calls_by_name.setdefault(name, []).append((module, node))

    def _index(self, module: Module) -> None:
        package = module.name if module.path.name == "__init__.py" else module.name.rpartition(".")[0]
        for node in ast.walk(module.tree):
            if isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    anchor = package.split(".")
                    anchor = anchor[: len(anchor) - (node.level - 1)]
                    base = ".".join([*anchor, base] if base else anchor)
                for alias in node.names:
                    target = f"{base}.{alias.name}"
                    module.imports[alias.asname or alias.name] = (target, None) if target in self.modules else (base, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    module.imports[alias.asname or alias.name.split(".")[0]] = (alias.name if alias.asname else alias.name.split(".")[0], None)
        for node in module.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                module.defs[node.name] = node
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        module.assigns.setdefault(target.id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                module.assigns.setdefault(node.target.id, []).append(node.value)

    # --- scopes and bindings ---

    def scope_of(self, module: Module, node: ast.AST) -> Scope:
        cached = self._scopes.get(id(node))
        if cached is not None:
            return cached
        current = module.parents.get(node)
        while current is not None and not isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            current = module.parents.get(current)
        self._scopes[id(node)] = Scope(module, current)
        return self._scopes[id(node)]

    def outer(self, scope: Scope) -> Scope:
        return self.scope_of(scope.module, scope.function) if scope.function is not None else scope

    def own_nodes(self, function: ast.AST) -> list:
        """The nodes of a function's own body, not of the functions nested in it."""
        cached = self._own.get(id(function))
        if cached is not None:
            return cached
        found = []
        stack = list(ast.iter_child_nodes(function))
        while stack:
            node = stack.pop()
            found.append(node)
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                stack.extend(ast.iter_child_nodes(node))
        self._own[id(function)] = found
        return found

    def parameters(self, function: ast.AST) -> list[str]:
        arguments = function.args
        return [item.arg for item in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]]

    def kwargs_name(self, function: ast.AST) -> str | None:
        return function.args.kwarg.arg if function.args.kwarg else None

    def lookup_function(self, scope: Scope, name: str) -> tuple[Module, ast.AST] | None:
        """The definition a bare name calls: a function nested in an enclosing one, the module's, or an import's."""
        current = scope
        while current.function is not None:
            for node in self.own_nodes(current.function):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                    return current.module, node
            current = self.outer(current)
        if name in scope.module.defs:
            return scope.module, scope.module.defs[name]
        imported = scope.module.imports.get(name)
        if imported and imported[1] and imported[0] in self.modules and imported[1] in self.modules[imported[0]].defs:
            target = self.modules[imported[0]]
            return target, target.defs[imported[1]]
        return None

    def callee(self, scope: Scope, func: ast.expr) -> tuple[Module, ast.AST] | None:
        if id(func) not in self._callees:
            self._callees[id(func)] = self._callee(scope, func)
        return self._callees[id(func)]

    def _callee(self, scope: Scope, func: ast.expr) -> tuple[Module, ast.AST] | None:
        if isinstance(func, ast.Name):
            return self.lookup_function(scope, func.id)
        if isinstance(func, ast.Attribute):
            base = func.value
            if isinstance(base, ast.Name):
                imported = scope.module.imports.get(base.id)
                if imported and imported[1] is None and imported[0] in self.modules:
                    target = self.modules[imported[0]]
                    return (target, target.defs[func.attr]) if func.attr in target.defs else None
            methods = self.methods.get(func.attr, [])
            return methods[0] if len(methods) == 1 else None
        return None

    @contextmanager
    def narrowed(self, context: dict[int, tuple]):
        """Read as if each function in `context` had only the one call given (one caller's line at a time)."""
        saved = {key: self._sites.get(key) for key in context}
        self._sites.update({key: [site] for key, (_function, site) in context.items()})
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is None:
                    self._sites.pop(key, None)
                else:
                    self._sites[key] = value

    def call_sites(self, module: Module, function: ast.AST):
        """Every call of `function` in the application: (scope, call, positional args, keywords), a forwarded call
        (run_in_threadpool(f, ...)) with its forwarded arguments."""
        if id(function) not in self._sites:
            self._sites[id(function)] = list(self._call_sites(module, function))
        return self._sites[id(function)]

    def _call_sites(self, module: Module, function: ast.AST):
        is_method = isinstance(module.parents.get(function), ast.ClassDef)
        for caller_module, call in self.calls_by_name.get(function.name, []):
            scope = self.scope_of(caller_module, call)
            target = self.callee(scope, call.func)
            if target == (module, function):
                yield scope, call, list(call.args), list(call.keywords), is_method
                continue
            name = call.func.id if isinstance(call.func, ast.Name) else call.func.attr if isinstance(call.func, ast.Attribute) else ""
            if name in FORWARDERS and call.args and self.callee(scope, call.args[0]) == (module, function):
                yield scope, call, list(call.args[1:]), list(call.keywords), False

    def argument(self, module: Module, function: ast.AST, parameter: str, depth: int) -> list[tuple[ast.expr, Scope]]:
        """Every expression passed for `parameter` at a call of `function` (its default where a call omits it)."""
        names = self.parameters(function)
        arguments = function.args
        positional = [item.arg for item in [*arguments.posonlyargs, *arguments.args]]
        defaults = dict(zip(positional[len(positional) - len(arguments.defaults):], arguments.defaults))
        defaults.update({item.arg: value for item, value in zip(arguments.kwonlyargs, arguments.kw_defaults) if value is not None})
        found: list[tuple[ast.expr, Scope]] = []
        sites = list(self.call_sites(module, function))
        if not sites:
            raise Unproven(f"{module.name}.{function.name}: no call in the application passes `{parameter}`")
        for scope, _call, args, keywords, is_method in sites:
            order = positional[1:] if is_method and positional and positional[0] in ("self", "cls") else positional
            passed = None
            for index, value in enumerate(args):
                if isinstance(value, ast.Starred):
                    raise Unproven(f"{module.name}.{function.name}: a call passes *args")
                if index < len(order) and order[index] == parameter:
                    passed = [(value, scope)]
            for keyword in keywords:
                if keyword.arg == parameter:
                    passed = [(keyword.value, scope)]
                elif keyword.arg is None and passed is None:
                    passed = self.forwarded(scope, keyword.value, parameter, depth + 1)
            if passed is None:
                if parameter in defaults:
                    passed = [(defaults[parameter], Scope(module, self.scope_of(module, function).function))]
                elif parameter not in names:
                    raise Unproven(f"{module.name}.{function.name}: `{parameter}` is not a parameter")
                else:
                    passed = []
            found.extend(passed)
        return found

    def forwarded(self, scope: Scope, value: ast.expr, parameter: str, depth: int) -> list[tuple[ast.expr, Scope]] | None:
        """What a `**kwargs` spread at a call passes for `parameter`: the keyword its own callers gave, or none."""
        if isinstance(value, ast.Name) and scope.function is not None and self.kwargs_name(scope.function) == value.id:
            entries = self.kwargs_entries(scope, depth)
            return entries.get(parameter, [])
        if isinstance(value, ast.Dict):
            for key, item in zip(value.keys, value.values):
                if isinstance(key, ast.Constant) and key.value == parameter:
                    return [(item, scope)]
            return None
        raise Unproven(f"{scope.module.name}: a call spreads `{ast.unparse(value)}`")

    def kwargs_entries(self, scope: Scope, depth: int) -> dict[str, list[tuple[ast.expr, Scope]]]:
        """The keywords the callers of the enclosing function pass into its **kwargs."""
        function = scope.function
        module = scope.module
        named = set(self.parameters(function))
        entries: dict[str, list[tuple[ast.expr, Scope]]] = {}
        sites = list(self.call_sites(module, function))
        if not sites:
            raise Unproven(f"{module.name}.{function.name}: no call in the application fills its **kwargs")
        for caller, _call, _args, keywords, _ in sites:
            for keyword in keywords:
                if keyword.arg is None:
                    for key, values in self.shape(keyword.value, caller, depth + 1).items():
                        if key not in named:
                            entries.setdefault(key, []).extend(values)
                elif keyword.arg not in named:
                    entries.setdefault(keyword.arg, []).append((keyword.value, caller))
        return entries

    def bindings(self, scope: Scope, name: str, depth: int) -> tuple[list[tuple[ast.expr, Scope]], Scope] | None:
        """The expressions a name is bound to where it is read (its own function, an enclosing one, or the module),
        with that scope; None for a parameter (the caller resolves it)."""
        current = scope
        while current.function is not None:
            function = current.function
            values = []
            reading = (id(function), name) in self._reading
            for node in self.own_nodes(function):
                if reading and isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                    continue
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id == name:
                            values.append((node.value, current))
                        elif isinstance(target, ast.Tuple) and any(isinstance(item, ast.Name) and item.id == name for item in target.elts):
                            index = [isinstance(item, ast.Name) and item.id == name for item in target.elts].index(True)
                            values.append((ast.Subscript(value=node.value, slice=ast.Constant(index)), current))
                elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name) and node.target.id == name:
                    if isinstance(node, ast.AugAssign) or node.value is None:
                        raise Unproven(f"{current.module.name}: `{name}` is rebound in place")
                    values.append((node.value, current))
                elif isinstance(node, (ast.For, ast.comprehension)):
                    item = _loop_item(node, name)
                    if item is not None:
                        values.append((item, current))
            if name in self.parameters(function) or name == self.kwargs_name(function):
                return values or None, current
            if values:
                return values, current
            current = self.outer(current)
        if name in scope.module.assigns:
            return [(value, Scope(scope.module, None)) for value in scope.module.assigns[name]], Scope(scope.module, None)
        imported = scope.module.imports.get(name)
        if imported and imported[1] and imported[0] in self.modules:
            target = self.modules[imported[0]]
            if imported[1] in target.assigns:
                return [(value, Scope(target, None)) for value in target.assigns[imported[1]]], Scope(target, None)
        raise Unproven(f"{scope.module.name}: `{name}` has no binding the reading can follow")

    def parameter_values(self, scope: Scope, name: str, depth: int) -> list[tuple[ast.expr, Scope]]:
        function = scope.function
        if (id(function), name) in self._bound:
            return self._bound[(id(function), name)]
        return self.argument(scope.module, function, name, depth + 1)

    def bind(self, function: ast.AST, call: ast.Call, scope: Scope) -> dict[tuple[int, str], list]:
        """The callee's parameters bound to this call's arguments (positional and keyword; a spread binds nothing)."""
        arguments = function.args
        positional = [item.arg for item in [*arguments.posonlyargs, *arguments.args]]
        bound: dict[tuple[int, str], list] = {}
        if any(isinstance(item, ast.Starred) for item in call.args) or any(keyword.arg is None for keyword in call.keywords):
            return bound
        for name, value in zip(positional, call.args):
            bound[(id(function), name)] = [(value, scope)]
        for keyword in call.keywords:
            bound[(id(function), keyword.arg)] = [(keyword.value, scope)]
        return bound

    # --- string values ---

    def strings(self, expr: ast.expr | None, scope: Scope, depth: int = 0) -> set[str]:
        """Every string value `expr` can have; Unproven when one is not a literal the source fixes."""
        if depth > _MAX_DEPTH:
            raise Unproven("the reading goes too deep")
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return {expr.value}
        if isinstance(expr, ast.IfExp):
            return self.strings(expr.body, scope, depth + 1) | self.strings(expr.orelse, scope, depth + 1)
        if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
            return set().union(*(self.strings(item, scope, depth + 1) for item in expr.elts)) if expr.elts else set()
        if isinstance(expr, LoopItem):  # a loop variable: every element of what it iterates
            return self.iterated(expr.iter, expr.index, scope, depth + 1)
        if isinstance(expr, ast.Subscript):
            container = self.values(expr.value, scope, depth + 1)
            if container is not None:
                return set().union(*(self.strings(item, where, depth + 1) for item, where in container))
        if isinstance(expr, ast.Name):
            values, where = self.bindings(scope, expr.id, depth + 1)
            key = (id(where.function), expr.id)
            found = set()
            self._reading.add(key) if where.function is not None else None
            try:
                for value, value_scope in values or []:
                    found |= self.strings(value, value_scope, depth + 1)
            finally:
                self._reading.discard(key)
            if where.function is not None and (expr.id in self.parameters(where.function)):
                for value, value_scope in self.parameter_values(where, expr.id, depth + 1):
                    found |= self.strings(value, value_scope, depth + 1)
            return found
        if isinstance(expr, ast.JoinedStr):
            raise Unproven(f"an f-string ({ast.unparse(expr)})")
        if isinstance(expr, ast.BinOp):
            raise Unproven(f"a concatenation or %-format ({ast.unparse(expr)})")
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == "format":
            raise Unproven(f"a .format call ({ast.unparse(expr)})")
        raise Unproven(f"not a constant ({ast.unparse(expr) if expr is not None else 'nothing'})")

    def iterated(self, expr: ast.expr, index: int | None, scope: Scope, depth: int) -> set[str]:
        """The strings a loop over `expr` binds (element `index` of each tuple element when index is not None)."""
        if depth > _MAX_DEPTH:
            raise Unproven("the reading goes too deep")
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr in ("items", "keys") and not expr.args:
            if (expr.func.attr == "keys" and index is None) or (expr.func.attr == "items" and index == 0):
                return set(self.shape(expr.func.value, scope, depth + 1))
            raise Unproven(f"the loop over {ast.unparse(expr)}")
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in ("sorted", "tuple", "list", "set") and len(expr.args) == 1:
            return self.iterated(expr.args[0], index, scope, depth + 1)
        if isinstance(expr, ast.Dict) and index is None:
            return set().union(*(self.key_strings(key, scope, depth + 1) for key in expr.keys if key is not None)) if expr.keys else set()
        if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
            found: set[str] = set()
            for item in expr.elts:
                if index is None:
                    found |= self.strings(item, scope, depth + 1)
                elif isinstance(item, ast.Tuple) and len(item.elts) > index:
                    found |= self.strings(item.elts[index], scope, depth + 1)
                else:
                    raise Unproven(f"the loop over {ast.unparse(expr)}")
            return found
        if isinstance(expr, ast.Name):
            values, _where = self.bindings(scope, expr.id, depth + 1)
            if not values:
                raise Unproven(f"the loop over the parameter {expr.id}")
            return set().union(*(self.iterated(value, index, value_scope, depth + 1) for value, value_scope in values))
        raise Unproven(f"the loop over {ast.unparse(expr)}")

    def dataclass_fields(self, expr: ast.expr, scope: Scope, depth: int) -> dict[str, list[tuple[ast.expr, Scope]]]:
        """The keys dataclasses.asdict gives for `expr`: the fields of the dataclass its function's return names."""
        if isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Name):
            expr = expr.value
        candidates = [(expr, scope)]
        if isinstance(expr, ast.Name):
            values, _where = self.bindings(scope, expr.id, depth + 1)
            candidates = list(values or [])
        fields: dict[str, list[tuple[ast.expr, Scope]]] = {}
        for value, value_scope in candidates:
            while isinstance(value, ast.Subscript):
                value = value.value
            if isinstance(value, ast.ListComp):
                value = value.elt
            if isinstance(value, ast.IfExp):
                value = value.body
            if isinstance(value, ast.List) and len(value.elts) == 1:
                value = value.elts[0]
            target = self.callee(value_scope, value.func) if isinstance(value, ast.Call) else None
            if target is None or target[1].returns is None:
                raise Unproven(f"{scope.module.name}: asdict({ast.unparse(expr)}) cannot be read")
            module, function = target
            annotation = function.returns
            name = annotation.value if isinstance(annotation, ast.Constant) else ast.unparse(annotation)
            name = name.split("[")[-1].rstrip("]").split(".")[-1]
            classes = [node for node in module.tree.body if isinstance(node, ast.ClassDef) and node.name == name]
            imported = module.imports.get(name)
            if not classes and imported and imported[1] and imported[0] in self.modules:
                classes = [node for node in self.modules[imported[0]].tree.body if isinstance(node, ast.ClassDef) and node.name == imported[1]]
            if len(classes) != 1:
                raise Unproven(f"{scope.module.name}: the dataclass {name} cannot be found")
            for node in classes[0].body:
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    fields.setdefault(node.target.id, []).append((ast.Constant(None), scope))
        return fields

    def values(self, expr: ast.expr, scope: Scope, depth: int) -> list[tuple[ast.expr, Scope]] | None:
        """The item values of a dict literal `expr` names (a lookup in it yields one of them), or None."""
        if isinstance(expr, ast.Name):
            try:
                bound, _ = self.bindings(scope, expr.id, depth + 1)
            except Unproven:
                return None
            if bound and all(isinstance(value, ast.Dict) for value, _ in bound):
                return [(item, where) for value, where in bound for item in value.values]
        return None

    # --- dict shapes: key -> the expressions that key's value can be ---

    def shape(self, expr: ast.expr, scope: Scope, depth: int = 0) -> dict[str, list[tuple[ast.expr, Scope]]]:
        if depth > _MAX_DEPTH:
            raise Unproven("the reading goes too deep")
        merged: dict[str, list[tuple[ast.expr, Scope]]] = {}

        def add(other: dict) -> None:
            for key, values in other.items():
                merged.setdefault(key, []).extend(values)

        if isinstance(expr, ast.Dict):
            for key, value in zip(expr.keys, expr.values):
                if key is None:
                    add(self.shape(value, scope, depth + 1))
                else:
                    for name in self.key_strings(key, scope, depth + 1):
                        merged.setdefault(name, []).append((value, scope))
            return merged
        if isinstance(expr, ast.DictComp):
            (generator,) = expr.generators
            for name in self.key_strings(expr.key, Scope(scope.module, scope.function), depth + 1, loop=generator):
                merged.setdefault(name, []).append((expr.value, scope))
            return merged
        if isinstance(expr, ast.IfExp):
            add(self.shape(expr.body, scope, depth + 1))
            add(self.shape(expr.orelse, scope, depth + 1))
            return merged
        if isinstance(expr, ast.BoolOp):
            for value in expr.values:
                add(self.shape(value, scope, depth + 1))
            return merged
        if isinstance(expr, ast.Constant) and expr.value is None:
            return merged
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Name) and expr.func.id == "asdict" and len(expr.args) == 1:
                return self.dataclass_fields(expr.args[0], scope, depth + 1)
            if isinstance(expr.func, ast.Name) and expr.func.id == "dict":
                for item in expr.args:
                    add(self.shape(item, scope, depth + 1))
                for keyword in expr.keywords:
                    if keyword.arg is None:
                        add(self.shape(keyword.value, scope, depth + 1))
                    else:
                        merged.setdefault(keyword.arg, []).append((keyword.value, scope))
                return merged
            target = self.callee(scope, expr.func)
            if target is None:
                raise Unproven(f"{scope.module.name}: the fields of `{ast.unparse(expr)}` cannot be read")
            module, function = target
            returns = [node.value for node in self.own_nodes(function) if isinstance(node, ast.Return) and node.value is not None]
            if not returns:
                raise Unproven(f"{module.name}.{function.name} returns no dict")
            bound = self.bind(function, expr, scope)
            saved = {key: self._bound.get(key) for key in bound}
            self._bound.update(bound)
            try:
                for value in returns:
                    add(self.shape(value, Scope(module, function), depth + 1))
            finally:
                for key, value in saved.items():
                    if value is None:
                        self._bound.pop(key, None)
                    else:
                        self._bound[key] = value
            return merged
        if isinstance(expr, ast.Subscript) and isinstance(expr.slice, ast.Constant) and isinstance(expr.slice.value, int):
            # One element of a returned tuple (`ok, fields = check()`).
            inner = expr.value
            target = self.callee(scope, inner.func) if isinstance(inner, ast.Call) else None
            if target is None:
                raise Unproven(f"{scope.module.name}: `{ast.unparse(expr)}` cannot be read")
            module, function = target
            for node in self.own_nodes(function):
                if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple):
                    add(self.shape(node.value.elts[expr.slice.value], Scope(module, function), depth + 1))
            return merged
        if isinstance(expr, ast.Name):
            values, where = self.bindings(scope, expr.id, depth + 1)
            function = where.function
            if function is not None and expr.id == self.kwargs_name(function):
                add(self.kwargs_entries(where, depth + 1))
                return merged
            key = (id(function), expr.id)
            if function is not None:
                self._reading.add(key)
            try:
                for value, value_scope in values or []:
                    add(self.shape(value, value_scope, depth + 1))
            finally:
                self._reading.discard(key)
            if function is not None and expr.id in self.parameters(function):
                for value, value_scope in self.parameter_values(where, expr.id, depth + 1):
                    add(self.shape(value, value_scope, depth + 1))
            if function is not None:
                add(self.item_writes(where, expr.id, depth + 1))
            return merged
        raise Unproven(f"{scope.module.name}: the fields `{ast.unparse(expr)}` cannot be read")

    def item_writes(self, scope: Scope, name: str, depth: int) -> dict[str, list[tuple[ast.expr, Scope]]]:
        """The keys a function writes into a dict it names: name[key] = ..., name.update(...), name.setdefault(key, ...)."""
        merged: dict[str, list[tuple[ast.expr, Scope]]] = {}
        for node in self.own_nodes(scope.function):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id == name:
                        for key in self.key_strings(target.slice, scope, depth + 1):
                            merged.setdefault(key, []).append((node.value, scope))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id == name and node.func.attr in ("update", "setdefault"):
                if node.func.attr == "setdefault":
                    for key in self.key_strings(node.args[0], scope, depth + 1):
                        merged.setdefault(key, []).append((node.args[1] if len(node.args) > 1 else ast.Constant(None), scope))
                else:
                    for item in node.args:
                        for key, values in self.shape(item, scope, depth + 1).items():
                            merged.setdefault(key, []).extend(values)
                    for keyword in node.keywords:
                        merged.setdefault(keyword.arg, []).append((keyword.value, scope))
        return merged

    def key_strings(self, key: ast.expr, scope: Scope, depth: int, loop: ast.comprehension | None = None) -> set[str]:
        """The string keys `key` can be: a literal, a loop variable over literals, or an f-string of those."""
        if isinstance(key, ast.Name) and loop is not None:
            item = _loop_item(loop, key.id)
            if item is not None:
                return self.strings(item, scope, depth + 1)
        if isinstance(key, ast.JoinedStr):
            combined = {""}
            for part in key.values:
                if isinstance(part, ast.Constant):
                    combined = {prefix + str(part.value) for prefix in combined}
                elif isinstance(part, ast.FormattedValue) and part.format_spec is None and part.conversion == -1:
                    combined = {prefix + text for prefix in combined for text in self.key_strings(part.value, scope, depth + 1, loop)}
                else:
                    raise Unproven(f"the key {ast.unparse(key)}")
            return combined
        if isinstance(key, ast.Call) and isinstance(key.func, ast.Name) and key.func.id == "str" and len(key.args) == 1:
            return self.key_strings(key.args[0], scope, depth + 1, loop)
        return self.strings(key, scope, depth + 1)


def _loop_item(node: ast.For | ast.comprehension, name: str) -> LoopItem | None:
    target = node.target
    if isinstance(target, ast.Name) and target.id == name:
        return LoopItem(node.iter, None)
    if isinstance(target, ast.Tuple):
        for index, item in enumerate(target.elts):
            if isinstance(item, ast.Name) and item.id == name:
                return LoopItem(node.iter, index)
    return None


# --- the rule ---


@dataclass(frozen=True)
class Violation:
    where: str
    problem: str

    def __str__(self) -> str:
        return f"{self.where}: {self.problem}"

    @property
    def kind(self) -> str:
        """message (its form), denylist (a denylisted field or exception text) or field (anything else)."""
        if any(token in self.problem for token in ("%-argument", "no message", "the message is not", "the keyword")):
            return "message"
        if "denylisted" in self.problem or "exception text" in self.problem:
            return "denylist"
        return "field"


def _is_logger(receiver: ast.expr) -> bool:
    if isinstance(receiver, ast.Name):
        return receiver.id == "logging" or receiver.id.lower().endswith("logger") or receiver.id.lower() in ("log", "_log")
    if isinstance(receiver, ast.Attribute):
        return receiver.attr.lower().endswith("logger")
    if isinstance(receiver, ast.Call):
        func = receiver.func
        return isinstance(func, ast.Attribute) and func.attr == "getLogger"
    return False


def logging_calls(source: Source):
    """(scope, call, message expression, fields expression or None, keywords) for every logging call."""
    for module in source.modules.values():
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.Call):
                continue
            scope = source.scope_of(module, node)
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in LOG_METHODS and _is_logger(func.value):
                args = list(node.args[1:] if func.attr == "log" else node.args)
                extra = next((keyword.value for keyword in node.keywords if keyword.arg == "extra"), None)
                yield scope, node, args, extra, [keyword.arg for keyword in node.keywords]
            elif source.callee(scope, func) is not None and _deferred(source, scope, func):
                args = list(node.args[3:4])
                fields = node.args[4] if len(node.args) > 4 else next((keyword.value for keyword in node.keywords if keyword.arg == "fields"), None)
                yield scope, node, args, ast.Dict(keys=[ast.Name("FIELDS")], values=[fields]) if fields is not None else None, []


def _deferred(source: Source, scope: Scope, func: ast.expr) -> bool:
    module, function = source.callee(scope, func)
    return (module.name, function.name) == DEFERRED


def _fields_expression(extra: ast.expr | None) -> ast.expr | None:
    if not isinstance(extra, ast.Dict) or len(extra.keys) != 1:
        return None
    key = extra.keys[0]
    if (isinstance(key, ast.Name) and key.id == "FIELDS") or (isinstance(key, ast.Constant) and key.value == "json_fields"):
        return extra.values[0]
    return None


def _exception_names(source: Source, scope: Scope) -> set[str]:
    names = set()
    current = scope
    while current.function is not None:
        names |= {node.name for node in source.own_nodes(current.function) if isinstance(node, ast.ExceptHandler) and node.name}
        current = source.outer(current)
    return names


# An exception's own text is never a field value. A structured attribute of an application exception (DetectorDown's
# `detector`, a refusal's `reason` code) is a value like any other, so only these attributes are refused.
_EXCEPTION_TEXT_ATTRIBUTES = frozenset({"args", "message", "msg", "strerror", "detail", "__str__", "__repr__", "with_traceback"})


def _exception_text(expr: ast.expr, names: set[str], module: Module) -> bool:
    """Whether `expr` uses an exception's text: the exception itself (str(exc), f"{exc}", exc) or a text attribute of
    it, anywhere but inside type(...)."""
    if not names:
        return False
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and node.id in names:
            parent = module.parents.get(node)
            if isinstance(parent, ast.Attribute) and parent.value is node and parent.attr not in _EXCEPTION_TEXT_ATTRIBUTES:
                continue
            while parent is not None and parent is not expr and not (isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) and parent.func.id == "type"):
                parent = module.parents.get(parent)
            if not (isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) and parent.func.id == "type"):
                return True
    return False


def check(source: Source, registry: Registry) -> list[Violation]:
    violations: list[Violation] = []
    for scope, call, args, extra, keywords in logging_calls(source):
        where = f"{scope.module.path.relative_to(source.root).as_posix()}:{call.lineno}"
        if where in EXEMPT:
            continue
        problems: list[str] = []
        if len(args) != 1:
            problems.append(f"{len(args) - 1} %-argument(s)" if args else "no message")
        for keyword in keywords:
            if keyword not in ALLOWED_KEYWORDS:
                problems.append(f"the keyword {keyword!r} (values travel in extra={{FIELDS: ...}})")
        fields = _fields_expression(extra)
        if fields is None:
            problems.append("no extra={FIELDS: {...}} with a registered discriminator")
        try:
            contexts = _contexts(source, scope, [args[0]] if len(args) == 1 else [], fields)
        except Unproven as reason:
            problems.append(f"the line cannot be read: {reason}")
            contexts = []
        for context, caller in contexts:
            with source.narrowed(context):
                if len(args) == 1:
                    try:
                        source.strings(args[0], scope)
                    except Unproven as reason:
                        problems.append(f"the message is not a constant string{caller}: {reason}")
                if fields is not None:
                    try:
                        shape = source.shape(fields, scope)
                    except Unproven as reason:
                        problems.append(f"the fields cannot be read{caller}: {reason}")
                        continue
                    problems.extend(f"{problem}{caller}" for problem in _shape_problems(source, shape, registry, scope))
        violations.extend(Violation(where, problem) for problem in dict.fromkeys(problems))
    return violations


def _feeding(source: Source, scope: Scope, expressions: list) -> tuple[Scope, str] | None:
    """The function parameter a line's message, discriminator or fields come from, if any: (its function, its name)."""
    for expr in expressions:
        names = [expr] if isinstance(expr, ast.Name) else []
        if isinstance(expr, ast.Dict):
            names = [value for key, value in zip(expr.keys, expr.values)
                     if isinstance(value, ast.Name) and (key is None or (isinstance(key, ast.Constant) and key.value in DISCRIMINATORS))]
        for name in names:
            values, where = source.bindings(scope, name.id, 0)
            function = where.function
            if function is not None and (name.id in source.parameters(function) or name.id == source.kwargs_name(function)):
                return where, name.id
            for value, value_scope in values or []:
                found = _feeding(source, value_scope, [value])
                if found is not None:
                    return found
    return None


def _contexts(source: Source, scope: Scope, messages: list, fields: ast.expr | None, depth: int = 0) -> list[tuple[dict, str]]:
    """One reading per caller chain: when the line's message, discriminator or fields come from a parameter, the line
    is read once for each call of that function (and, through a parameter of the caller, for each of its callers),
    so the fields of one caller are never credited to another's event."""
    found = _feeding(source, scope, [*messages, *([fields] if fields is not None else [])])
    if found is None or depth > 6:
        return [({}, "")]
    where, name = found
    function = where.function
    contexts: list[tuple[dict, str]] = []
    for site in source.call_sites(where.module, function):
        site_scope, call, _args, _keywords, _ = site
        label = f" (for the call at {site_scope.module.path.relative_to(source.root).as_posix()}:{call.lineno})"
        narrowed = {id(function): (function, site)}
        with source.narrowed(narrowed):
            passed = source.argument(where.module, function, name, 0) if name in source.parameters(function) else []
            deeper = [({}, "")]
            if passed and site_scope.function is not None:
                outer = [value for value, value_scope in passed if value_scope.function is site_scope.function]
                if outer:
                    deeper = _contexts(source, site_scope, outer, None, depth + 1)
        for context, caller in deeper:
            contexts.append(({**context, **narrowed}, caller or label))
    if not contexts:
        raise Unproven(f"{where.module.name}.{function.name}: no call in the application")
    return contexts


def _shape_problems(source: Source, shape: dict, registry: Registry, scope: Scope) -> list[str]:
    problems = [f"the denylisted field {key!r}" for key in shape if key in registry.denylist]
    for key, values in shape.items():
        for value, value_scope in values:
            if _exception_text(value, _exception_names(source, value_scope), value_scope.module):
                problems.append(f"exception text in the field {key!r} (log type(exc).__name__)")
    present = [name for name in DISCRIMINATORS if name in shape]
    if len(present) != 1:
        return problems + [f"{len(present)} discriminators ({', '.join(present) or 'none'}); a line names exactly one"]
    (discriminator,) = present
    try:
        names = set().union(*(source.strings(value, value_scope) for value, value_scope in shape[discriminator]))
    except Unproven as reason:
        return problems + [f"the {discriminator} value is not a constant: {reason}"]
    table = {"event": registry.events, "event_type": registry.security_event_types, "job": registry.jobs}[discriminator]
    details: set[str] = set()
    if discriminator == "event_type" and "details" in shape:
        try:
            for value, value_scope in shape["details"]:
                details |= set(source.shape(value, value_scope))
        except Unproven as reason:
            problems.append(f"the security details cannot be read: {reason}")
    for name in sorted(names):
        if name not in table:
            problems.append(f"the {discriminator} {name!r} is not registered in app.core.log_events")
            continue
        allowed = registry.security_line_fields if discriminator == "event_type" else table[name]
        extra_keys = sorted(key for key in shape if key != discriminator and key not in allowed)
        if extra_keys:
            problems.append(f"{discriminator} {name!r}: unregistered field(s) {', '.join(extra_keys)}")
        if discriminator == "event_type":
            allowed_details = table[name] | registry.security_detail_fields
            for key in sorted(details):
                if key in registry.denylist:
                    problems.append(f"the denylisted details field {key!r}")
                elif key not in allowed_details:
                    problems.append(f"event_type {name!r}: unregistered details field {key!r}")
    return problems


@pytest.fixture(scope="module")
def app_source() -> Source:
    return Source(APP_ROOT)


@functools.cache
def _violations(source: Source) -> tuple[Violation, ...]:
    return tuple(check(source, APP_REGISTRY))


def _problems(source: Source, kind: str) -> list[str]:
    return [str(item) for item in _violations(source) if item.kind == kind]


def test_every_logging_message_is_a_constant_string(app_source):
    calls = list(logging_calls(app_source))
    assert len(calls) >= 130, "the rule must see every logging call in apps/api/app"
    problems = _problems(app_source, "message")
    assert problems == [], "\n".join(problems)


def test_every_logging_field_is_registered(app_source):
    problems = _problems(app_source, "field")
    assert problems == [], "\n".join(problems)
    assert EXEMPT == ()


def test_no_denylisted_field_name_is_logged(app_source):
    problems = _problems(app_source, "denylist")
    assert problems == [], "\n".join(problems)
    registered = {*log_events.EVENTS.values(), *log_events.SECURITY_EVENT_TYPES.values(), *log_events.JOBS.values(),
                  log_events.SECURITY_LINE_FIELDS, log_events.SECURITY_DETAIL_FIELDS}
    names = set().union(*registered) | set(log_events.EVENTS) | set(log_events.JOBS)
    assert not names & log_events.DENYLIST, sorted(names & log_events.DENYLIST)
    assert log_events.DENYLIST == {"user_id", "subject", "digest", "email", "thread_id", "response_id", "turn_id", "message_id",
                                   "query", "question", "text", "client_addr", "ip", "guest", "ref"}


PLANTED_REGISTRY = Registry({"fixture.ok": frozenset({"count", "reason"}), "fixture.other": frozenset({"count"})}, {"fixture.security": frozenset({"status"})},
                            {"fixture_job": frozenset({"status"})}, log_events.SECURITY_LINE_FIELDS, log_events.SECURITY_DETAIL_FIELDS,
                            log_events.DENYLIST)

PLANTED = {
    "core/structured_logging.py": 'FIELDS = "json_fields"\n',
    "services/security_log.py": '''
        import logging
        from app.core.structured_logging import FIELDS
        LOGGER = logging.getLogger("qcai.security")

        def record_security_event(event_type, outcome, *, details=None):
            LOGGER.warning("Security event", extra={FIELDS: {"event_type": event_type, "outcome": outcome, "details": dict(details or {})}})

        async def record_security_event_async(event_type, outcome, **kwargs):
            await run_in_threadpool(record_security_event, event_type, outcome, **kwargs)
        ''',
    "services/compliant.py": '''
        import logging
        from app.core.structured_logging import FIELDS
        from app.services.security_log import record_security_event, record_security_event_async
        LOGGER = logging.getLogger("qcai.fixture")
        MESSAGES = {"a": "First constant", "b": "Second constant"}

        def _log(message, event, **fields):
            LOGGER.info(message, extra={FIELDS: {"event": event, **fields}})

        def fine(kind, count, exc):
            LOGGER.info("A constant", extra={FIELDS: {"event": "fixture.ok", "count": count}})
            LOGGER.warning(MESSAGES[kind], extra={FIELDS: {"event": "fixture.ok" if count else "fixture.other", "count": count}})
            _log("Through a helper", "fixture.ok", reason="r")
            fields = {"job": "fixture_job"}
            fields["status"] = "ok"
            LOGGER.info("A job line", extra={FIELDS: fields})
            try:
                pass
            except ValueError as error:
                LOGGER.warning("Failed", exc_info=True, extra={FIELDS: {"event": "fixture.ok", "reason": type(error).__name__}})
            record_security_event("fixture.security", "denied", details={"status": 401})

        async def fine_async():
            await record_security_event_async("fixture.security", "denied", details={"status": 403})
        ''',
}

VIOLATIONS = {
    "a %-argument": ('LOGGER.warning("Revoked %s", count, extra={FIELDS: {"event": "fixture.ok"}})', "%-argument"),
    "an f-string message": ('LOGGER.warning(f"Revoked {count}", extra={FIELDS: {"event": "fixture.ok"}})', "f-string"),
    "a concatenation": ('LOGGER.warning("Revoked " + str(count), extra={FIELDS: {"event": "fixture.ok"}})', "concatenation"),
    "a .format message": ('LOGGER.warning("Revoked {}".format(count), extra={FIELDS: {"event": "fixture.ok"}})', ".format"),
    "a denylisted field": ('LOGGER.warning("Revoked", extra={FIELDS: {"event": "fixture.ok", "ref": count}})', "denylisted field 'ref'"),
    "an unregistered field": ('LOGGER.warning("Revoked", extra={FIELDS: {"event": "fixture.ok", "path": count}})', "unregistered field(s) path"),
    "an unregistered event": ('LOGGER.warning("Revoked", extra={FIELDS: {"event": "fixture.unknown"}})', "'fixture.unknown' is not registered"),
    "no fields": ('LOGGER.warning("Revoked")', "no extra={FIELDS"),
    "a bare extra key": ('LOGGER.warning("Revoked", extra={"event": "fixture.ok"})', "no extra={FIELDS"),
    "exception text": ('LOGGER.warning("Failed", extra={FIELDS: {"event": "fixture.ok", "reason": str(error)}})', "exception text"),
    "a helper given an f-string": ('_log(f"Revoked {count}", "fixture.ok")', "f-string"),
    "a dynamic event": ('LOGGER.warning("Revoked", extra={FIELDS: {"event": kind}})', "not a constant"),
    "an unregistered security event": ('record_security_event("fixture.unknown", "denied")', "'fixture.unknown' is not registered"),
    "a denylisted security detail": ('record_security_event("fixture.security", "denied", details={"email": kind})', "denylisted details field 'email'"),
    "an unregistered security detail": ('await record_security_event_async("fixture.security", "denied", details={"path": kind})', "unregistered details field 'path'"),
}


def _plant(root: Path, files: dict[str, str]) -> Source:
    package = root / "app"
    for relative, text in files.items():
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    for directory in {path.parent for path in package.rglob("*.py")} | {package}:
        (directory / "__init__.py").touch()
    return Source(package)


@pytest.mark.parametrize("planted", sorted(VIOLATIONS))
def test_the_ast_rule_fails_on_planted_violations(tmp_path, planted):
    clean = check(_plant(tmp_path / "clean", PLANTED), PLANTED_REGISTRY)
    assert clean == [], [str(item) for item in clean]
    line, expected = VIOLATIONS[planted]
    # The compliant module, plus one function holding the planted line and a caller that passes it a computed value.
    broken = {**PLANTED, "services/broken.py": PLANTED["services/compliant.py"] + textwrap.indent(textwrap.dedent(f"""
        async def broken(kind, count):
            try:
                pass
            except ValueError as error:
                {line}

        async def call_it():
            await broken("x".upper(), 1)
        """), "        ")}
    violations = [str(item) for item in check(_plant(tmp_path / "broken", broken), PLANTED_REGISTRY)]
    # A security event's violation is reported at the mirror line, for the planted call.
    planted_line = [item for item in violations if item.startswith("services/broken.py") or "for the call at services/broken.py" in item]
    assert [item for item in planted_line if expected in item], violations
    assert planted_line == violations, violations
