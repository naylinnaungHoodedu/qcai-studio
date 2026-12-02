"""CycloneDX SBOM checker (Phase 11 design E17d; AC-11-6 "SBOMs checked in CI", plan deliverable "SBOM").

CI writes two dependency SBOMs on every run and this script checks each before it is uploaded:

  python   `pip-audit -r apps/api/requirements.lock --require-hashes --disable-pip -f cyclonedx-json`
           (api-and-evaluation): the lock's pinned, hashed lines, nothing resolved. Every `==` line of
           apps/api/requirements.txt is a component at exactly that version; every other line (the pydantic floor)
           is a component whose version is inside the line's range; no component is a package named
           in apps/api/requirements-dev.txt (test tooling never ships); and, while apps/api/requirements.lock exists
           (design E17c, OD-5 option (a), P2-12-D-11), the components are exactly the lock's packages at the lock's
           versions, so a dropped, a wrong or an extra component fails. Names compare in PEP 503 form, so an extra
           (`uvicorn[standard]`) names its distribution.
  npm      `npm sbom --sbom-format cyclonedx` in apps/frontend after `npm ci` (frontend): the installed tree, each
           dev package carrying the property `cdx:npm:package:development` "true". `--omit dev` is not used: npm
           (11.9.0, measured) then also drops production packages that a dev package depends on too (`caniuse-lite`,
           `tslib`, `picocolors`, `baseline-browser-mapping`), so the production set is read as the components
           without that mark. Every package that apps/frontend/package-lock.json installs for production and that is
           neither optional nor devOptional is an unmarked component at its lock version (dropped, wrong); every
           component is a lock entry at that entry's version (a name outside the lock or another version fails as
           extra or wrong); an unmarked component must be a production entry (a dev entry without the mark is extra
           in the production set) and a marked one a dev or an optional entry (npm marks an optional package the
           tree holds but does not need, such as another platform's binary, as development). Optional entries, such
           as the platform binaries (`@next/swc-*`, `@img/sharp-*`), may be present or absent: the runner installs
           the glibc ones and the alpine image the musl ones, so the SBOM describes the declared dependencies as
           resolved on the runner, not the image's contents (the image SBOM waits on OD-3).

Both kinds: the file is JSON with `bomFormat` "CycloneDX", a `specVersion` from 1.4 to 1.6 and a `components` list
whose entries each carry a string name and version (a CycloneDX `group` is joined to the name as `group/name`; nested
`components` are read too). The checker compares names, versions and the development mark, never a count of
components.

It prints each problem, then `sbom-sha256 <kind> <64 hex>` (the sha256 of the bytes it checked, which a deployment
record cites), then a summary line. It reads only the SBOM and the requirement or lock files it is given (by default
the repository's own); it starts no process and makes no network call. Standard library only.

Exit 0 when the SBOM passes, 1 on any problem or usage error.

Run: python scripts/check_sbom.py python "$RUNNER_TEMP/sbom-python.cdx.json"
     python scripts/check_sbom.py npm "$RUNNER_TEMP/sbom-npm.cdx.json"
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = Path("apps/api/requirements.txt")
DEV_REQUIREMENTS = Path("apps/api/requirements-dev.txt")
LOCK = Path("apps/api/requirements.lock")
PACKAGE_LOCK = Path("apps/frontend/package-lock.json")
SPEC_VERSIONS = ("1.4", "1.5", "1.6")
KINDS = ("python", "npm")
DEVELOPMENT = "cdx:npm:package:development"

REQUIREMENT = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[A-Za-z0-9._,\s-]*\])?\s*(?P<spec>[<>=!~].*)?$")
SPECIFIER = re.compile(r"^(?P<op>==|!=|>=|<=|>|<)\s*(?P<version>[0-9][A-Za-z0-9.]*)$")
RELEASE = re.compile(r"^\d+(?:\.\d+)*$")
LOCK_ENTRY = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[^\s\\;]+)")


def canonical(name: str) -> str:
    """PEP 503 form of a Python distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def release(version: str) -> tuple[int, ...] | None:
    """The numeric release tuple of a final version (`2.14.4` -> (2, 14, 4)); None for anything else (a pre-release,
    a local or a malformed version), which no range accepts."""
    return tuple(int(part) for part in version.split(".")) if RELEASE.match(version) else None


def _compare(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    left, right = left + (0,) * (width - len(left)), right + (0,) * (width - len(right))
    return (left > right) - (left < right)


def in_range(version: str, spec: str) -> bool:
    """Whether a final version satisfies a comma-joined specifier list of ==, !=, >=, <=, > and <."""
    have = release(version)
    if have is None:
        return False
    for part in spec.split(","):
        match = SPECIFIER.match(part.strip())
        want = release(match.group("version")) if match else None
        if want is None:
            return False
        order = _compare(have, want)
        if not {"==": order == 0, "!=": order != 0, ">=": order >= 0, "<=": order <= 0,
                ">": order > 0, "<": order < 0}[match.group("op")]:
            return False
    return True


def read_requirements(text: str, label: str) -> tuple[list[tuple[str, str]], list[str]]:
    """[(canonical name, specifier)] of a requirements file (comments, blank lines and option lines skipped), and the
    problems of any line the checker cannot read."""
    entries, problems = [], []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = REQUIREMENT.match(line)
        if match is None:
            problems.append(f"{label}:{number}: unreadable requirement line")
            continue
        entries.append((canonical(match.group("name")), (match.group("spec") or "").strip()))
    return entries, problems


def read_lock(text: str) -> dict[str, str]:
    """{canonical name: version} of a hashed lock's `name==version` entries."""
    return {canonical(match.group("name")): match.group("version")
            for match in map(LOCK_ENTRY.match, text.splitlines()) if match}


def components(document) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """[(name, version, development mark)] of a CycloneDX document's components (nested ones included, a group joined
    as group/name), and the problems that make it no CycloneDX SBOM this checker reads."""
    if not isinstance(document, dict) or document.get("bomFormat") != "CycloneDX":
        return [], ["not a CycloneDX document (bomFormat is not \"CycloneDX\")"]
    if document.get("specVersion") not in SPEC_VERSIONS:
        return [], [f"specVersion {document.get('specVersion')!r} is not one of {', '.join(SPEC_VERSIONS)}"]
    if not isinstance(document.get("components"), list):
        return [], ["no components list"]
    found, problems, pending = [], [], list(document["components"])
    while pending:
        component = pending.pop(0)
        if not isinstance(component, dict) or not isinstance(component.get("name"), str) \
                or not isinstance(component.get("version"), str) or not component["name"] or not component["version"]:
            problems.append(f"a component without a string name and version: {json.dumps(component, sort_keys=True)[:120]}")
            continue
        group = component.get("group")
        name = f"{group}/{component['name']}" if isinstance(group, str) and group else component["name"]
        properties = component.get("properties")
        development = isinstance(properties, list) and any(
            isinstance(item, dict) and item.get("name") == DEVELOPMENT and item.get("value") == "true" for item in properties)
        found.append((name, component["version"], development))
        nested = component.get("components", [])
        pending.extend(nested if isinstance(nested, list) else [])
    return found, problems


def check_python(found: list[tuple[str, str, bool]], requirements: str, dev: str, lock: str | None) -> list[str]:
    problems = []
    versions: dict[str, set[str]] = {}
    for name, version, _development in found:
        versions.setdefault(canonical(name), set()).add(version)
    problems += [f"python: {name} appears with more than one version: {', '.join(sorted(seen))}"
                 for name, seen in sorted(versions.items()) if len(seen) > 1]
    runtime, unreadable = read_requirements(requirements, REQUIREMENTS.as_posix())
    problems += unreadable
    for name, spec in runtime:
        seen = versions.get(name)
        if not seen:
            problems.append(f"python: dropped: {name} ({REQUIREMENTS.as_posix()}) is not a component")
        elif spec.startswith("==") and "," not in spec:
            if seen != {spec[2:].strip()}:
                problems.append(f"python: wrong version: {name} is {', '.join(sorted(seen))}, "
                                f"{REQUIREMENTS.as_posix()} pins {spec[2:].strip()}")
        elif not spec or not all(in_range(version, spec) for version in seen):
            problems.append(f"python: wrong version: {name} is {', '.join(sorted(seen))}, outside "
                            f"{REQUIREMENTS.as_posix()}'s {spec or 'unbounded line'}")
    dev_entries, unreadable = read_requirements(dev, DEV_REQUIREMENTS.as_posix())
    problems += unreadable
    problems += [f"python: extra: {name} is named in {DEV_REQUIREMENTS.as_posix()} (test tooling never ships)"
                 for name in sorted({name for name, _ in dev_entries} & set(versions))]
    if lock is not None:
        locked = read_lock(lock)
        if not locked:
            problems.append(f"python: {LOCK.as_posix()} holds no name==version entry")
        for name, version in sorted(locked.items()):
            if name not in versions:
                problems.append(f"python: dropped: {name}=={version} ({LOCK.as_posix()}) is not a component")
            elif versions[name] != {version}:
                problems.append(f"python: wrong version: {name} is {', '.join(sorted(versions[name]))}, "
                                f"{LOCK.as_posix()} locks {version}")
        problems += [f"python: extra: {name} {', '.join(sorted(versions[name]))} is not in {LOCK.as_posix()}"
                     for name in sorted(set(versions) - set(locked))]
    return problems


def _lock_name(key: str, entry: dict) -> str:
    return entry.get("name") or key.rsplit("node_modules/", 1)[-1]


def check_npm(found: list[tuple[str, str, bool]], package_lock) -> list[str]:
    packages = package_lock.get("packages") if isinstance(package_lock, dict) else None
    if not isinstance(packages, dict) or not packages:
        return [f"npm: {PACKAGE_LOCK.as_posix()} has no packages map (lockfileVersion 2 or 3 is read)"]
    lock = PACKAGE_LOCK.as_posix()
    roles: dict[tuple[str, str], set[str]] = {}  # (name, version) -> "production" and/or "development"
    locked: dict[str, set[str]] = {}
    required: set[tuple[str, str]] = set()
    for key, entry in packages.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("version"), str):
            continue
        name, version = _lock_name(key, entry), entry["version"]
        locked.setdefault(name, set()).add(version)
        role = roles.setdefault((name, version), set())
        role.add("development" if entry.get("dev") else "production")
        if entry.get("devOptional") or entry.get("optional"):
            role.add("development")  # npm marks an optional package the tree holds but does not need as development
        if key and not entry.get("dev") and not entry.get("optional") and not entry.get("devOptional"):
            required.add((name, version))
    problems, production = [], {}
    for name, version, development in sorted(set(found)):
        role = roles.get((name, version))
        if role is None:
            problems.append(f"npm: extra: {name} {version} is not in {lock}" if name not in locked else
                            f"npm: wrong version: {name} {version} is no version {lock} locks ({', '.join(sorted(locked[name]))})")
        elif development and "development" not in role:
            problems.append(f"npm: wrong mark: {name} {version} is a production entry of {lock} marked as development")
        elif not development and "production" not in role:
            problems.append(f"npm: extra: {name} {version} is a dev entry of {lock} without the development mark")
        if not development:
            production.setdefault(name, set()).add(version)
    for name, version in sorted(required):
        if name not in production:
            problems.append(f"npm: dropped: {name} ({lock}, required) is not a production component")
        elif version not in production[name]:
            problems.append(f"npm: wrong version: {name} is {', '.join(sorted(production[name]))}, {lock} locks {version}")
    return problems


def check(kind: str, sbom: Path, root: Path = REPO_ROOT) -> tuple[list[str], str | None]:
    """(problems, sha256 hex of the SBOM's bytes or None when unreadable) for one SBOM of `kind`."""
    if kind not in KINDS:
        return [f"unknown kind {kind!r} (one of {', '.join(KINDS)})"], None
    try:
        data = sbom.read_bytes()
    except OSError as error:
        return [f"cannot read the SBOM: {error.strerror or error}"], None
    digest = hashlib.sha256(data).hexdigest()
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ["not JSON (UTF-8)"], digest
    found, problems = components(document)
    if problems and not found:
        return problems, digest
    try:
        if kind == "python":
            lock_path = root / LOCK
            problems += check_python(found, (root / REQUIREMENTS).read_text(encoding="utf-8"),
                                     (root / DEV_REQUIREMENTS).read_text(encoding="utf-8"),
                                     lock_path.read_text(encoding="utf-8") if lock_path.is_file() else None)
        else:
            problems += check_npm(found, json.loads((root / PACKAGE_LOCK).read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        problems.append(f"cannot read a reference file: {error}")
    return problems, digest


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # a usage error exits 1, as a failed check does
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description="Check a CycloneDX dependency SBOM against the repository's requirements or lock files.")
    parser.add_argument("kind", choices=KINDS, help="python (pip-audit's SBOM) or npm (npm sbom's)")
    parser.add_argument("sbom", type=Path, help="the CycloneDX JSON file")
    args = parser.parse_args(argv)
    problems, digest = check(args.kind, args.sbom)
    for problem in problems:
        print(problem)
    if digest is not None:
        print(f"sbom-sha256 {args.kind} {digest}")
    print(f"sbom check ({args.kind}): {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
