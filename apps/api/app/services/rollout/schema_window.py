"""Prove a linear, expand-only Alembic interval without importing any migration."""

import ast
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re


IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
REVISION_ID = re.compile(r"[A-Za-z0-9_]{1,128}")
METADATA = {"revision", "down_revision", "branch_labels", "depends_on"}
COLUMN_TYPES = {
    "Integer", "BigInteger", "SmallInteger", "Boolean", "Float", "Numeric", "String", "Text",
    "Date", "DateTime", "Time", "JSON", "LargeBinary",
}


class WindowRefused(ValueError):
    """The evidence cannot establish a compatible interval."""


@dataclass(frozen=True)
class Revision:
    name: str
    parent: str | None
    digest: str
    module: ast.Module


# DI-434. The record is a reviewed source pin. A candidate cannot amend it to admit its own DDL.
_RECEIPT_REVISION = "20261226_project_submission"
_RECORD_SHA256 = "59d985af51487642385186a3559ed5fae18387e230703a06b9c5df4747a5c3d4"


class _MigrationSources(dict):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory


def _reviewed_expansion(sources, chain, index):
    # Resolve both files from the same checkout as the migrations, never from the request or a Python import.
    if not isinstance(sources, _MigrationSources) or sources.directory.parts[-2:] != ("alembic", "versions"):
        return False
    app = sources.directory.parents[1] / "app"
    record = app / "services" / "rollout" / "project_submission_expansion_v1.json"
    helper = app / "core" / "project_submission_schema_v1.py"
    try:
        if any(path.resolve() != path or not path.is_file() for path in (record, helper)):
            return False
        # A package or native module beside the pinned file can win import resolution.
        if any(p.name != helper.name and p.name.partition(".")[0].casefold() == helper.stem
               for p in helper.parent.iterdir()):
            return False
        text = record.read_text(encoding="utf-8")
        if sha256(text.encode()).hexdigest() != _RECORD_SHA256:
            return False
        pins = json.loads(text)
        helper_digest = sha256(helper.read_text(encoding="utf-8").encode()).hexdigest()
    except (OSError, UnicodeError, RuntimeError):
        return False
    # The candidate prefix covers the revision ID, its source (including its parent) and the old history.
    return (helper_digest == pins["helper_sha256"]
            and _pin(chain[:index + 1]) == pins["candidate_history_sha256"])


def read_migrations(directory: Path):
    if directory.resolve() != directory:
        raise WindowRefused("migration directory is not part of the checkout")
    sources = _MigrationSources(directory)
    for path in directory.iterdir():
        if path.suffix != ".py":
            continue
        if not re.fullmatch(r"[A-Za-z0-9_]+\.py", path.name) or path.resolve() != path or not path.is_file():
            raise WindowRefused("unexpected migration file")
        sources[path.name] = path.read_text(encoding="utf-8")
    return sources


def _assignment(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign):
        target = node.target
    else:
        return None
    return target.id if isinstance(target, ast.Name) else None


def _chain(sources):
    by_name = {}
    successor = {}
    for source in sources.values():
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        try:
            module = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            raise WindowRefused("unreadable migration source") from None
        fields = {}
        for node in module.body:
            key = _assignment(node)
            if key in METADATA:
                if key in fields or not isinstance(node.value, ast.Constant):
                    raise WindowRefused("ambiguous or nonliteral revision metadata")
                fields[key] = node.value.value
        name, parent = fields.get("revision"), fields.get("down_revision")
        if (not isinstance(name, str) or not REVISION_ID.fullmatch(name) or "down_revision" not in fields
                or (parent is not None and (not isinstance(parent, str) or not REVISION_ID.fullmatch(parent)))
                or fields.get("branch_labels") is not None or fields.get("depends_on") is not None):
            raise WindowRefused("missing or unsupported revision metadata")
        if name in by_name or parent in successor:
            raise WindowRefused("duplicate revision, multiple roots or branching history")
        successor[parent] = name
        by_name[name] = Revision(name, parent, sha256(source.encode("utf-8")).hexdigest(), module)
    chain = []
    name = successor.get(None)
    while name is not None:
        chain.append(by_name[name])
        name = successor.get(name)
    # With one parent and at most one successor per node, a cycle cannot be reached from the root.
    if not chain or len(chain) != len(by_name):
        raise WindowRefused("migration history is empty, disconnected or cyclic")
    return chain


def _pin(chain):
    pairs = [[rev.name, rev.digest] for rev in chain]
    return sha256(json.dumps(pairs, separators=(",", ":")).encode("ascii")).hexdigest()


def history_fingerprint(sources):
    """Compute this checkout's independently reproducible incumbent pin."""
    chain = _chain(sources)
    return {"head": chain[-1].name, "revisions": len(chain), "sha256": _pin(chain)}


def _attribute(node, owner):
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == owner:
        return node.attr
    return None


def _identifier(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(IDENTIFIER.fullmatch(node.value))


def _sql_type(node):
    name = _attribute(node.func if isinstance(node, ast.Call) else node, "sa")
    if name not in COLUMN_TYPES:
        return False
    if not isinstance(node, ast.Call) or (not node.args and not node.keywords):
        return True
    if name == "String" and not node.keywords and len(node.args) == 1:
        size = node.args[0]
        return isinstance(size, ast.Constant) and type(size.value) is int and size.value > 0
    if name in {"DateTime", "Time"} and not node.args and len(node.keywords) == 1:
        option = node.keywords[0]
        return option.arg == "timezone" and isinstance(option.value, ast.Constant) and type(option.value.value) is bool
    return False


def _server_default(node, column_type):
    sql_text = isinstance(node, ast.Call)
    if (sql_text and _attribute(node.func, "sa") == "text" and not node.keywords
            and len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        value = node.args[0].value
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        value = node.value
    else:
        return False
    kind = _attribute(column_type.func if isinstance(column_type, ast.Call) else column_type, "sa")
    bits = {"SmallInteger": 16, "Integer": 32, "BigInteger": 64}.get(kind)
    if bits:
        return bool(re.fullmatch(r"-?[0-9]{1,19}", value)) and -(2 ** (bits-1)) <= int(value) < 2 ** (bits-1)
    if kind == "Boolean":
        return value.upper() in {"TRUE", "FALSE"}
    if kind in {"String", "Text"} and not sql_text and "\x00" not in value:
        return not isinstance(column_type, ast.Call) or not column_type.args or len(value) <= column_type.args[0].value
    return False


def _column(node, *, new_table):
    if (not isinstance(node, ast.Call) or _attribute(node.func, "sa") != "Column" or len(node.args) != 2
            or not _identifier(node.args[0]) or not _sql_type(node.args[1])):
        return False
    nullable, has_default = True, False
    seen = set()
    for kw in node.keywords:
        if kw.arg in seen:
            return False
        seen.add(kw.arg)
        if kw.arg == "server_default" and _server_default(kw.value, node.args[1]):
            has_default = True
        elif kw.arg == "nullable" and isinstance(kw.value, ast.Constant) and type(kw.value.value) is bool:
            nullable = kw.value.value
        elif (new_table and kw.arg in {"primary_key", "unique", "autoincrement"}
              and isinstance(kw.value, ast.Constant) and type(kw.value.value) is bool):
            continue
        else:
            return False
    return new_table or nullable or has_default


def _additive(call):
    if not isinstance(call, ast.Call):
        return False
    name = _attribute(call.func, "op")
    args = call.args
    if name == "add_column":
        return len(args) == 2 and _identifier(args[0]) and _column(args[1], new_table=False) and not call.keywords
    if name == "create_table":
        return (len(args) >= 2 and _identifier(args[0]) and not call.keywords
                and all(_column(arg, new_table=True) for arg in args[1:]))
    if name == "create_index":
        return (len(args) == 3 and _identifier(args[0]) and _identifier(args[1])
                and isinstance(args[2], (ast.List, ast.Tuple)) and bool(args[2].elts) and all(map(_identifier, args[2].elts))
                and (not call.keywords or (len(call.keywords) == 1 and call.keywords[0].arg == "unique"
                     and isinstance(call.keywords[0].value, ast.Constant) and call.keywords[0].value.value is False)))
    return False


def _safe_annotation(node):
    if node is None:
        return True
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and part.id in {"str", "Sequence", "Union", "Optional"}:
            continue
        if isinstance(part, ast.Constant) and part.value is None:
            continue
        if not isinstance(part, (ast.Load, ast.Subscript, ast.Tuple, ast.BinOp, ast.BitOr)):
            return False
    return True


def _docstring(statement):
    return isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str)


def _review_upgrade(revision):
    functions, imports = set(), set()
    for node in revision.module.body:
        if _docstring(node):
            continue
        if isinstance(node, ast.Import) and [(a.name, a.asname) for a in node.names] == [("sqlalchemy", "sa")]:
            imports.add("sa")
            continue
        if isinstance(node, ast.ImportFrom) and node.level == 0 and all(a.asname is None for a in node.names):
            names = {a.name for a in node.names}
            if node.module == "alembic" and names == {"op"}:
                imports.add("op")
                continue
            if ((node.module == "typing" and names <= {"Sequence", "Union", "Optional"})
                    or (node.module == "__future__" and names == {"annotations"})):
                continue
        if _assignment(node) in METADATA and _safe_annotation(getattr(node, "annotation", None)):
            continue
        if (isinstance(node, ast.FunctionDef) and node.name in {"upgrade", "downgrade"} and node.name not in functions
                and not node.decorator_list and not getattr(node, "type_params", []) and not node.args.defaults
                and not node.args.args and not node.args.posonlyargs and not node.args.kwonlyargs
                and node.args.vararg is None and node.args.kwarg is None and _safe_annotation(node.returns)):
            functions.add(node.name)
            if node.name == "upgrade":
                for stmt in node.body:
                    if _docstring(stmt) or isinstance(stmt, ast.Pass):
                        continue
                    if imports == {"op", "sa"} and isinstance(stmt, ast.Expr) and _additive(stmt.value):
                        continue
                    raise WindowRefused(f"{revision.name} line {stmt.lineno}: upgrade is not proven expand-only")
            continue
        raise WindowRefused(f"{revision.name} line {node.lineno}: unclassified module declaration")
    if "upgrade" not in functions:
        raise WindowRefused(f"{revision.name}: upgrade declaration is missing")


def check_schema_window(sources, *, incumbent, incumbent_fingerprint, candidate, candidate_fingerprint=None):
    """Return only the schema condition. A zero-length interval still authenticates the entire prefix."""
    result = {"checked_revisions": [], "problems": [], "promotion_authorized": False}
    try:
        chain = _chain(sources)
        if chain[-1].name != candidate:
            raise WindowRefused("candidate is not the sole head of this checkout")
        if candidate_fingerprint is not None and _pin(chain) != candidate_fingerprint:
            raise WindowRefused("candidate history differs from its release fingerprint")
        names = [revision.name for revision in chain]
        if incumbent not in names:
            raise WindowRefused("incumbent is not an ancestor of the candidate")
        split = names.index(incumbent) + 1
        if _pin(chain[:split]) != incumbent_fingerprint:
            raise WindowRefused("incumbent migration history differs from the supplied fingerprint")
        result.update(incumbent=incumbent, candidate=candidate)
        for index, revision in enumerate(chain):
            if revision.name == _RECEIPT_REVISION:
                # Only the single reviewed step may cross the window. Once inherited,
                # its helper is still outside the history fingerprint, even for an empty window.
                if index >= split and len(chain) - split != 1:
                    raise WindowRefused(f"{revision.name} must be the only new migration (DI-434)")
                if not _reviewed_expansion(sources, chain, index):
                    try:
                        _review_upgrade(revision)
                    except WindowRefused as error:
                        raise WindowRefused(
                            f"{error}. The DI-434 record or its helper "
                            "app/core/project_submission_schema_v1.py is missing, ambiguous or differs."
                        ) from None
                    raise WindowRefused(f"{revision.name}: reviewed expansion differs")
            elif index >= split:
                _review_upgrade(revision)
            if index >= split:
                result["checked_revisions"].append(revision.name)
    except WindowRefused as error:
        result["problems"].append(str(error))
    return result
