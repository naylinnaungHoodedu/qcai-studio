"""Supply-chain pin checker (Phase 11 design E17a, E17h; AC-11-6, plan task 5).

--check (the default) reads a fixed file set and fails on every reference that floats:

  workflows      every `uses:` in .github/workflows/*.yml|yaml is `owner/repo[/path]@<40 lowercase hex>` followed by a
                 `# vX.Y.Z` comment; a `./` local action is allowed; a `docker://` reference needs `@sha256:<64 hex>`.
                 Every `image:` under a job's `services:` or `container:` (and an inline `container: <image>`) carries
                 `@sha256:<64 hex>`.
  Dockerfiles    every FROM of the fixed tuple DOCKERFILES carries `@sha256:<64 hex>`, except `FROM <an earlier stage
                 alias>` and `FROM scratch`; a FROM whose image is substituted from an ARG is refused. A slice that adds
                 a Dockerfile adds it to the tuple (a test fails on any tracked Dockerfile outside it).
  Cloud Build    every `steps[].name` in infra/cloudbuild/*.yaml carries `@sha256:<64 hex>`; a tagless name floats. The
                 `images:` list holds the build's outputs, not inputs, and is not checked.
  :latest        no `image:` value or Cloud Build step name in a YAML file under infra/, and no image-shaped
                 `<host>/<path>:latest` token on a non-comment line of those files, ends in `:latest`. Markdown is not
                 read for this rule, and a secret version alias (`NAME=secret:latest`) is not an image reference.
                 infra/k8s/ is quarantined: its YAML is skipped while infra/k8s/README.md exists and says the manifests
                 are "not a deploy path" (production is Cloud Run); without that README its YAML is checked.

A file whose name matches `*.env*` or `secret*` is never opened, wherever it lies. Every path printed is POSIX.

EXEMPTIONS names each reference that still floats: (file, job or section, exact line text, count, who pins it). The
number of floating lines matching an entry must equal its count exactly: more fail as floating, fewer (none included)
fail as a stale entry. Slice 11-E's pin rewrite pins every entry from values its CI run produces; no later slice adds
an entry (E17h).

Exit 0 when nothing floats outside the exemptions, 1 on any violation, each printed as `path:line: rule`. Standard
library only; it starts no process and makes no network call.

Run: python scripts/check_supply_chain_pins.py --check
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

WORKFLOW_DIRECTORY = ".github/workflows"
DOCKERFILES = ("apps/api/Dockerfile", "apps/frontend/Dockerfile")
INFRA_DIRECTORY = "infra"
CLOUD_BUILD_DIRECTORY = "infra/cloudbuild"
QUARANTINED_DIRECTORY = "infra/k8s"
QUARANTINE_README = "infra/k8s/README.md"
QUARANTINE_PHRASE = "not a deploy path"
# Names never opened: environment files and their templates, and secret manifests.
NEVER_OPENED = ("*.env*", "secret*")

# Who pins every entry: slice 11-E's pin rewrite, with the values its CI discovery run prints.
PINNED_BY_11E = "slice 11-E pin rewrite (values from CI)"
EXEMPTIONS: tuple[tuple[str, str, str, int, str], ...] = (
    (".github/workflows/ci.yml", "api-and-evaluation", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-and-evaluation", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-image-boundary-scan", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-image-boundary-scan", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-postgres-driver", "image: postgres:16", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-postgres-driver", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "api-postgres-driver", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "frontend", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "frontend", "- uses: actions/setup-node@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "release-artifacts", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/ci.yml", "release-artifacts", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/domain-monitor.yml", "check", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/domain-monitor.yml", "check", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/domain-monitor.yml", "check", "uses: actions/upload-artifact@v7", 1, PINNED_BY_11E),
    (".github/workflows/synthetic-probe.yml", "probe", "- uses: actions/checkout@v7", 1, PINNED_BY_11E),
    (".github/workflows/synthetic-probe.yml", "probe", "- uses: actions/setup-python@v7", 1, PINNED_BY_11E),
    (".github/workflows/synthetic-probe.yml", "probe", "uses: actions/upload-artifact@v7", 1, PINNED_BY_11E),
    ("apps/api/Dockerfile", "stage 1", "FROM python:3.13-slim", 1, PINNED_BY_11E),
    ("apps/frontend/Dockerfile", "deps", "FROM node:24-alpine AS deps", 1, PINNED_BY_11E),
    ("apps/frontend/Dockerfile", "builder", "FROM node:24-alpine AS builder", 1, PINNED_BY_11E),
    ("apps/frontend/Dockerfile", "runner", "FROM node:24-alpine AS runner", 1, PINNED_BY_11E),
    ("infra/cloudbuild/api-image.yaml", "steps", "name: bash", 1, PINNED_BY_11E),
    ("infra/cloudbuild/api-image.yaml", "steps", "name: gcr.io/cloud-builders/docker", 1, PINNED_BY_11E),
    ("infra/cloudbuild/frontend-image.yaml", "steps", "name: bash", 1, PINNED_BY_11E),
    ("infra/cloudbuild/frontend-image.yaml", "steps", "name: gcr.io/cloud-builders/docker", 1, PINNED_BY_11E),
)

SHA_PIN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^v\d+\.\d+\.\d+\b")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
KEY = re.compile(r"""^(?P<key>"[^"]*"|'[^']*'|[A-Za-z0-9_./${}-]+)\s*:(?:\s+(?P<rest>.*)|\s*)$""")
BLOCK_SCALAR = re.compile(r"^[|>][-+0-9]*$")
LATEST_IMAGE_TOKEN = re.compile(r"(?<![\w./${}-])[A-Za-z0-9][A-Za-z0-9._-]*(?::\d+)?(?:/[A-Za-z0-9._${}-]+)+:latest(?![\w.-])")

RULE_USES_TAG = "uses: not pinned to a 40-hex commit SHA"
RULE_USES_COMMENT = "uses: SHA pin without a '# vX.Y.Z' version comment"
RULE_USES_DOCKER = "uses: docker:// reference without an @sha256 digest"
RULE_SERVICE_IMAGE = "image: service or container image without an @sha256 digest"
RULE_FROM = "FROM: base image without an @sha256 digest"
RULE_FROM_ARG = "FROM: image substituted from an ARG"
RULE_STEP_IMAGE = "Cloud Build step image without an @sha256 digest"
RULE_LATEST = ":latest image reference under infra/"
RULE_README = f"{QUARANTINE_README} is missing or does not say '{QUARANTINE_PHRASE}'"
RULE_MISSING = "listed Dockerfile is missing"


@dataclass(frozen=True)
class Entry:
    """One `key: value` line of a YAML file: its line, the keys above it, and its value and comment."""

    line: int
    parents: tuple[str, ...]
    key: str
    value: str
    comment: str | None
    text: str


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    section: str
    text: str
    rule: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}"


def never_opened(name: str) -> bool:
    """True for a file name the checker must not open (environment files, their templates and secret manifests)."""
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in NEVER_OPENED)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _split_comment(rest: str) -> tuple[str, str | None]:
    """A YAML value and its trailing comment (text after a `#` that starts the line's remainder or follows a space)."""
    rest = rest.strip()
    if rest and rest[0] in "\"'":
        end = rest.find(rest[0], 1)
        if end != -1:
            value, tail = rest[: end + 1], rest[end + 1 :].strip()
            return value, tail[1:].strip() if tail.startswith("#") else None
    if rest.startswith("#"):
        return "", rest[1:].strip()
    match = re.search(r"\s#", rest)
    if match:
        return rest[: match.start()].strip(), rest[match.end() :].strip()
    return rest, None


def yaml_entries(text: str) -> list[Entry]:
    """The `key: value` lines of a YAML document with the keys above each one, read by indentation. Block scalar
    content (after `|` or `>`) is not read as keys. Enough YAML for workflows and Cloud Build configs; no library."""
    entries: list[Entry] = []
    stack: list[tuple[int, str]] = []
    block: int | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(" "))
        if block is not None:
            if not stripped or indent > block:
                continue
            block = None
        if not stripped or stripped.startswith("#"):
            continue
        content = raw.lstrip(" ")
        while content.startswith("-") and (len(content) == 1 or content[1] == " "):
            remainder = content[1:]
            indent += 1 + len(remainder) - len(remainder.lstrip(" "))
            content = remainder.lstrip(" ")
        match = KEY.match(content)
        if not content or not match:
            continue
        key = _unquote(match["key"])
        while stack and stack[-1][0] >= indent:
            stack.pop()
        value, comment = _split_comment(match["rest"] or "")
        entries.append(Entry(number, tuple(name for _, name in stack), key, _unquote(value), comment, stripped))
        stack.append((indent, key))
        if BLOCK_SCALAR.match(value):
            block = indent
    return entries


def _code_part(line: str) -> str:
    """The part of a YAML line before its comment ("" for a comment line)."""
    if line.lstrip().startswith("#"):
        return ""
    match = re.search(r"\s#", line)
    return line[: match.start()] if match else line


def check_workflow(path: str, text: str) -> list[Violation]:
    found = []
    for entry in yaml_entries(text):
        section = entry.parents[1] if len(entry.parents) > 1 and entry.parents[0] == "jobs" else "workflow"
        if entry.key == "uses":
            value = entry.value
            if value.startswith("./"):
                continue
            if value.startswith("docker://"):
                if not DIGEST.search(value):
                    found.append(Violation(path, entry.line, section, entry.text, RULE_USES_DOCKER))
                continue
            if not SHA_PIN.match(value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_USES_TAG))
            elif not (entry.comment and VERSION_COMMENT.match(entry.comment)):
                found.append(Violation(path, entry.line, section, entry.text, RULE_USES_COMMENT))
        elif entry.parents[:1] == ("jobs",) and (
            (entry.key == "image" and ("services" in entry.parents[2:] or "container" in entry.parents[2:]))
            or (entry.key == "container" and len(entry.parents) == 2 and entry.value)
        ):
            if not DIGEST.search(entry.value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_SERVICE_IMAGE))
    return found


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Dockerfile instructions with their first line number; a trailing backslash joins the next line."""
    lines, pending, start = [], "", 0
    for number, raw in enumerate(text.splitlines(), start=1):
        if not pending:
            start = number
        stripped = raw.rstrip()
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        lines.append((start, pending + stripped))
        pending = ""
    if pending:
        lines.append((start, pending))
    return lines


def check_dockerfile(path: str, text: str) -> list[Violation]:
    found, aliases, stage = [], set(), 0
    for number, line in _logical_lines(text):
        words = line.split()
        if not words or words[0].upper() != "FROM":
            continue
        stage += 1
        arguments = [word for word in words[1:] if not word.startswith("--")]
        image = arguments[0] if arguments else ""
        alias = arguments[2] if len(arguments) >= 3 and arguments[1].upper() == "AS" else None
        section = alias or f"stage {stage}"
        if "$" in image:
            found.append(Violation(path, number, section, line.strip(), RULE_FROM_ARG))
        elif image.lower() != "scratch" and image.lower() not in aliases and not DIGEST.search(image):
            found.append(Violation(path, number, section, line.strip(), RULE_FROM))
        if alias:
            aliases.add(alias.lower())
    return found


def check_infra_yaml(path: str, text: str) -> list[Violation]:
    found = []
    cloud_build = path.startswith(CLOUD_BUILD_DIRECTORY + "/")
    for entry in yaml_entries(text):
        if cloud_build and entry.key == "name" and entry.parents == ("steps",):
            if not DIGEST.search(entry.value):
                found.append(Violation(path, entry.line, "steps", entry.text, RULE_STEP_IMAGE))
            if entry.value.endswith(":latest"):
                found.append(Violation(path, entry.line, "steps", entry.text, RULE_LATEST))
        elif entry.key == "image" and entry.value.endswith(":latest"):
            found.append(Violation(path, entry.line, entry.parents[0] if entry.parents else "document", entry.text, RULE_LATEST))
    flagged = {violation.line for violation in found if violation.rule == RULE_LATEST}
    for number, raw in enumerate(text.splitlines(), start=1):
        if number not in flagged and LATEST_IMAGE_TOKEN.search(_code_part(raw)):
            found.append(Violation(path, number, "document", raw.strip(), RULE_LATEST))
    return found


def _quarantine_holds(root: Path) -> bool:
    readme = root / QUARANTINE_README
    return readme.is_file() and QUARANTINE_PHRASE in readme.read_text(encoding="utf-8")


def _files(directory: Path, patterns: tuple[str, ...], recursive: bool) -> list[Path]:
    if not directory.is_dir():
        return []
    found = {path for pattern in patterns for path in (directory.rglob(pattern) if recursive else directory.glob(pattern))}
    return sorted(path for path in found if path.is_file() and not never_opened(path.name))


def violations(root: Path, dockerfiles: tuple[str, ...] = DOCKERFILES) -> list[Violation]:
    """Every floating reference in the checked file set under `root`, before exemptions."""
    found: list[Violation] = []
    for path in _files(root / WORKFLOW_DIRECTORY, ("*.yml", "*.yaml"), recursive=False):
        found += check_workflow(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
    for name in dockerfiles:
        path = root / name
        if never_opened(path.name):
            continue
        if not path.is_file():
            found.append(Violation(Path(name).as_posix(), 0, "", "", RULE_MISSING))
            continue
        found += check_dockerfile(Path(name).as_posix(), path.read_text(encoding="utf-8"))
    quarantined = root / QUARANTINED_DIRECTORY
    quarantine_holds = _quarantine_holds(root)
    if quarantined.is_dir() and not quarantine_holds:
        found.append(Violation(QUARANTINE_README, 0, "", "", RULE_README))
    for path in _files(root / INFRA_DIRECTORY, ("*.yaml", "*.yml"), recursive=True):
        if quarantine_holds and quarantined in path.parents:
            continue
        found += check_infra_yaml(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
    return found


def apply_exemptions(found: list[Violation], exemptions) -> list[str]:
    """The problems left once each exemption absorbs exactly its count of floating lines; a line is one reference
    however many rules it breaks. An entry whose count differs from the lines it matches is a problem either way."""
    lines: dict[tuple[str, str, str], list[int]] = {}
    for violation in found:
        numbers = lines.setdefault((violation.path, violation.section, violation.text), [])
        if violation.line not in numbers:
            numbers.append(violation.line)
    exempted: set[tuple[str, str, str]] = set()
    problems: list[str] = []
    for path, section, text, count, _owner in exemptions:
        key = (path, section, text)
        matched = len(lines.get(key, []))
        if matched == count:
            exempted.add(key)
        elif matched < count:
            problems.append(f"{path}: stale exemption ({section}) {text!r}: count {count}, {matched} floating line(s) match")
        else:
            problems.append(f"{path}: exemption ({section}) {text!r} has count {count}, but {matched} floating lines match")
    for violation in found:
        if (violation.path, violation.section, violation.text) not in exempted:
            problems.append(str(violation))
    return problems


def check(root: Path | None = None, exemptions=None, dockerfiles: tuple[str, ...] | None = None) -> list[str]:
    """The problems of the tree under `root` (default: this checkout) against `exemptions` (default: EXEMPTIONS)."""
    root = REPO_ROOT if root is None else root
    exemptions = EXEMPTIONS if exemptions is None else exemptions
    return apply_exemptions(violations(root, DOCKERFILES if dockerfiles is None else dockerfiles), exemptions)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail on any tag-pinned action, floating image or :latest image under infra/.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check the pins (the default)")
    parser.parse_args(argv)
    problems = check()
    for problem in problems:
        print(problem)
    exempt = sum(count for *_, count, _owner in EXEMPTIONS)
    print(f"supply-chain pins: {len(problems)} problem(s); {exempt} floating line(s) exempted in {len(EXEMPTIONS)} entries")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
