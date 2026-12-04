"""Hashed requirements lock (Phase 11 design E17c; OD-5 option (a), pip only, lead-engineer decision P2-12-D-11).

Writes a lock of apps/api/requirements.txt with pip alone. The lock is made on linux/x86_64 CPython 3.13, the platform
of the API image and of CI (the workstation is Windows, where pip would pick other files), so it runs in CI:

  resolve  `python -m pip install --dry-run --ignore-installed --report <tmp>/report.json -r <requirements>`: the
           whole transitive set pip would install there, nothing installed. The report's marker environment must be
           sys_platform linux, platform_machine x86_64, implementation_name cpython and python_version 3.13, or
           nothing is written.
  fetch    `python -m pip download --no-deps --dest <tmp>/<n> <name>==<version>` for each resolved package: the one
           distribution file pip picks on this platform.
  hash     `python -m pip hash --algorithm sha256 <file> ...`: the lock carries that sha256. When the report names
           the file's sha256 as well, the two must agree.

Before anything is written: every requirement line of the input resolves, at its version for an `==` line and inside
its range otherwise; no input line uses a pip option, a marker or a URL; each package resolves once and by name (not
from a URL or a path); each fetch yields exactly one file. The lock lists every package as `<name>==<version>`, a line
continuation and `    --hash=sha256:<hex>`, sorted by PEP 503 name, under a header naming the input file and the sha256 of its text
with LF line ends. It is installed with `pip install --require-hashes --no-deps -r requirements.lock`, then
`pip check`. Options (b) pip-tools and (c) uv are the owner's (OD-5) and are not used.

Every process goes through run_process, whose argv must be this interpreter (sys.executable, never a python found on PATH)
with `-m pip` and then `--version`, `install --dry-run`, `download --no-deps` or `hash` (ALLOWED_ARGUMENTS). Its pip must be
the version CI installs (EXPECTED_PIP), or nothing is resolved. It needs the package index, so it runs in CI.
Standard library only.

Exit 0 when the lock is written, 1 on any problem (nothing written; each printed on its own line), 2 on a usage error.

Run: python scripts/make_requirements_lock.py --output "$RUNNER_TEMP/requirements-lock/requirements.lock"
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REQUIREMENTS = "apps/api/requirements.txt"
DEFAULT_OUTPUT = "apps/api/requirements.lock"

# The marker environment the lock is made for: the API image (python:3.13-slim, linux/amd64) and the CI runner.
PLATFORM = {"sys_platform": "linux", "platform_machine": "x86_64", "implementation_name": "cpython", "python_version": "3.13"}
PLATFORM_TEXT = "linux/x86_64 CPython 3.13"

# The pip every CI job installs (`pip==26.3`); the lock is made with no other.
EXPECTED_PIP = "26.3"

# The only processes this script starts, after this interpreter: pip's version, a resolution that installs nothing, a fetch
# and a hash.
ALLOWED_ARGUMENTS = (
    ("-m", "pip", "--version"),
    ("-m", "pip", "install", "--dry-run"),
    ("-m", "pip", "download", "--no-deps"),
    ("-m", "pip", "hash"),
)
PROCESS_TIMEOUT_SECONDS = 900

REQUIREMENT = re.compile(r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[(?P<extras>[^\]]*)\])?\s*(?P<spec>.*)$")
SPECIFIER = re.compile(r"^(?P<op>==|!=|>=|<=|>|<)\s*(?P<version>\d+(?:\.\d+)*)$")
RELEASE = re.compile(r"^\d+(?:\.\d+)*$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
PIP_VERSION = re.compile(r"^pip (?P<version>\S+) from .* \(python (?P<python>[0-9.]+)\)\s*$")


@dataclass(frozen=True)
class Requirement:
    line: int
    name: str  # PEP 503 form
    specifiers: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Package:
    name: str  # PEP 503 form
    version: str
    sha256: str | None  # the file's sha256 as the resolution report names it, when it does


def canonical(name: str) -> str:
    """The PEP 503 normalised form of a distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def lf_sha256(text: str) -> str:
    """The sha256 of `text` with LF line ends (the same on a Windows and a Linux checkout)."""
    return hashlib.sha256(("\n".join(text.splitlines()) + "\n").encode("utf-8")).hexdigest()


def parse_requirements(text: str) -> tuple[list[Requirement], list[str]]:
    """(requirements, problems) of a requirements file: one `name[extras] specifiers` per line, comments skipped."""
    requirements, problems = [], []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            problems.append(f"requirements:{number}: a pip option line is not read by the lock: {line[:60]!r}")
            continue
        if ";" in line or "@" in line:
            problems.append(f"requirements:{number}: a marker or URL requirement is not read by the lock: {line[:60]!r}")
            continue
        match = REQUIREMENT.match(line)
        specifiers = []
        for part in (match["spec"].split(",") if match and match["spec"].strip() else []):
            found = SPECIFIER.match(part.strip())
            if not found:
                specifiers = None
                break
            specifiers.append((found["op"], found["version"]))
        if not match or specifiers is None or not specifiers:
            problems.append(f"requirements:{number}: not a `name[extras]` line with ==, !=, >=, <=, > or < release versions: {line[:60]!r}")
            continue
        requirements.append(Requirement(number, canonical(match["name"]), tuple(specifiers)))
    return requirements, problems


def _release(version: str, length: int) -> tuple[int, ...]:
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (length - len(parts)))


def satisfies(version: str, specifiers: tuple[tuple[str, str], ...]) -> bool | None:
    """Whether a release version meets every specifier; None when the version is not a plain release (X.Y.Z)."""
    if not RELEASE.match(version):
        return None
    for op, bound in specifiers:
        length = max(len(version.split(".")), len(bound.split(".")))
        left, right = _release(version, length), _release(bound, length)
        if not {"==": left == right, "!=": left != right, ">=": left >= right, "<=": left <= right, ">": left > right,
                "<": left < right}[op]:
            return False
    return True


def _report_sha256(item: dict) -> str | None:
    archive = (item.get("download_info") or {}).get("archive_info") or {}
    value = (archive.get("hashes") or {}).get("sha256")
    if value is None and str(archive.get("hash", "")).startswith("sha256="):
        value = archive["hash"].split("=", 1)[1]
    return value


def resolved_packages(report: dict) -> tuple[list[Package], list[str]]:
    """(packages, problems) of a `pip install --dry-run --report` report, its marker environment checked."""
    problems = []
    if str(report.get("version")) != "1":
        problems.append(f"report: version {report.get('version')!r}, not '1'")
    environment = report.get("environment") or {}
    for key, wanted in PLATFORM.items():
        if environment.get(key) != wanted:
            problems.append(f"report: {key} is {environment.get(key)!r}, not {wanted!r}: the lock is made on {PLATFORM_TEXT} only")
    packages, seen = [], set()
    for item in report.get("install") or []:
        metadata = item.get("metadata") or {}
        name, version = canonical(str(metadata.get("name", ""))), str(metadata.get("version", ""))
        if not name or not version:
            problems.append(f"report: an install entry without a name or version: {json.dumps(metadata)[:80]}")
            continue
        if item.get("is_direct"):
            problems.append(f"report: {name} resolves from a URL or a path, not by name and version")
        if name in seen:
            problems.append(f"report: {name} resolves more than once")
        seen.add(name)
        packages.append(Package(name, version, _report_sha256(item)))
    if not packages:
        problems.append("report: no package resolved")
    return sorted(packages, key=lambda package: package.name), problems


def requirement_problems(requirements: list[Requirement], packages: list[Package]) -> list[str]:
    """Every input requirement that did not resolve, or resolved outside its pin or range."""
    versions = {package.name: package.version for package in packages}
    problems = []
    for requirement in requirements:
        shown = ",".join(op + bound for op, bound in requirement.specifiers)
        version = versions.get(requirement.name)
        if version is None:
            problems.append(f"requirements:{requirement.line}: {requirement.name}{shown} is not in the resolution")
            continue
        verdict = satisfies(version, requirement.specifiers)
        if verdict is None:
            problems.append(f"requirements:{requirement.line}: {requirement.name} resolved to {version}, not a plain release to compare")
        elif not verdict:
            problems.append(f"requirements:{requirement.line}: {requirement.name} resolved to {version}, outside {shown}")
    return problems


def render_lock(packages: list[Package], hashes: dict[str, str], input_name: str, input_sha256: str) -> str:
    lines = [
        f"# Hashed lock of {input_name} (design E17c): every package pip resolves from it, each with the sha256 of the",
        f"# one file pip fetches on {PLATFORM_TEXT}. Written by scripts/make_requirements_lock.py (OD-5 option (a),",
        "# pip only, P2-12-D-11) in CI; never edited by hand.",
        f"# Input: {input_name}, sha256 of its LF text {input_sha256}.",
        "# Install: pip install --require-hashes --no-deps -r requirements.lock, then pip check.",
    ]
    for package in packages:
        lines += [f"{package.name}=={package.version} \\", f"    --hash=sha256:{hashes[package.name]}"]
    return "\n".join(lines) + "\n"


# --- processes -------------------------------------------------------------------------------------------------------


def run_process(argv: list[str]) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of one allowed pip command. Any other argv is refused before it starts."""
    if not sys.executable or argv[0] != sys.executable or not any(tuple(argv[1: len(allowed) + 1]) == allowed for allowed in ALLOWED_ARGUMENTS):
        raise ValueError(f"process not on the allow-list: {' '.join(argv[:5])}")
    environment = {**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=PROCESS_TIMEOUT_SECONDS, check=False, env=environment)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 127, "", f"{type(error).__name__}: {error}"
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:200] if lines else "(no output)"


def _pip_hashes(output: str) -> dict[str, str]:
    """`pip hash` output as {file as given: sha256}."""
    hashes, current = {}, None
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("--hash=sha256:"):
            if current is not None:
                hashes[current] = line.removeprefix("--hash=sha256:")
            current = None
        elif line.endswith(":"):
            current = line[:-1]
    return hashes


def make_lock(requirements_path: Path, work: Path, input_name: str) -> tuple[str | None, list[str], list[str]]:
    """(lock text or None, report lines, problems). `work` is an empty scratch directory."""
    text = requirements_path.read_text(encoding="utf-8")
    requirements, problems = parse_requirements(text)
    if problems:
        return None, [], problems
    python = sys.executable or "python"  # run_process refuses anything but sys.executable
    code, out, err = run_process([python, "-m", "pip", "--version"])
    found = PIP_VERSION.match(out.strip()) if code == 0 else None
    if found is None:
        return None, [], [f"pip --version failed (exit {code}): {_last_line(err or out)}"]
    if found["version"] != EXPECTED_PIP:
        return None, [], [f"pip is {found['version']}, not {EXPECTED_PIP}: the lock is made with the pip CI installs"]
    lines = [f"pip {found['version']} (python {found['python']})"]
    report_path = work / "report.json"
    code, out, err = run_process([python, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--quiet",
                                  "--report", str(report_path), "-r", str(requirements_path)])
    if code != 0 or not report_path.is_file():
        return None, lines, [f"resolve: pip install --dry-run failed (exit {code}): {_last_line(err or out)}"]
    packages, problems = resolved_packages(json.loads(report_path.read_text(encoding="utf-8")))
    problems += requirement_problems(requirements, packages)
    if problems:
        return None, lines, problems
    files = {}
    for index, package in enumerate(packages):
        destination = work / "files" / f"{index:03d}"
        destination.mkdir(parents=True)
        code, out, err = run_process([python, "-m", "pip", "download", "--no-deps", "--quiet", "--dest", str(destination),
                                      f"{package.name}=={package.version}"])
        fetched = sorted(path for path in destination.iterdir() if path.is_file())
        if code != 0:
            problems.append(f"fetch: {package.name}=={package.version}: pip download failed (exit {code}): {_last_line(err or out)}")
        elif len(fetched) != 1:
            problems.append(f"fetch: {package.name}=={package.version}: {len(fetched)} files fetched, not one")
        else:
            files[package.name] = fetched[0]
    if problems:
        return None, lines, problems
    paths = [str(files[package.name]) for package in packages]
    code, out, err = run_process([python, "-m", "pip", "hash", "--algorithm", "sha256", *paths])
    by_file = _pip_hashes(out) if code == 0 else {}
    if code != 0:
        return None, lines, [f"hash: pip hash failed (exit {code}): {_last_line(err or out)}"]
    hashes = {}
    for package in packages:
        value = by_file.get(str(files[package.name]))
        if value is None or not SHA256.match(value):
            problems.append(f"hash: {package.name}=={package.version}: no sha256 for {files[package.name].name}")
        elif package.sha256 is not None and package.sha256 != value:
            problems.append(f"hash: {package.name}=={package.version}: {files[package.name].name} is sha256:{value}, "
                            f"the resolution named sha256:{package.sha256}")
        else:
            hashes[package.name] = value
            lines.append(f"locked {package.name}=={package.version} {files[package.name].name} sha256:{value}")
    if problems:
        return None, lines, problems
    return render_lock(packages, hashes, input_name, lf_sha256(text)), lines, []


def _shown(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a hashed lock of the API requirements with pip only (linux/x86_64 CPython 3.13).")
    parser.add_argument("--requirements", default=DEFAULT_REQUIREMENTS, help=f"the input file (default {DEFAULT_REQUIREMENTS})")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help=f"the lock to write (default {DEFAULT_OUTPUT})")
    args = parser.parse_args(argv)
    requirements = Path(args.requirements)
    requirements = requirements if requirements.is_absolute() else REPO_ROOT / requirements
    output = Path(args.output)
    output = output if output.is_absolute() else REPO_ROOT / output
    if not requirements.is_file():
        parser.error(f"no such requirements file: {args.requirements}")
    with tempfile.TemporaryDirectory(prefix="requirements-lock-") as scratch:
        text, lines, problems = make_lock(requirements, Path(scratch), _shown(requirements))
    for line in lines + problems:
        print(line)
    if text is None:
        print(f"requirements lock: {len(problems)} problem(s); nothing written")
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    locked = sum(line.startswith("locked ") for line in lines)
    print(f"requirements lock: 0 problem(s); {locked} package(s) locked with sha256 on {PLATFORM_TEXT}; written to {_shown(output)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
