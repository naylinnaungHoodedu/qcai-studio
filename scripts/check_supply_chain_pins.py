"""Supply-chain pin checker (Phase 11 design E17a, E17b, E17g, E17h; AC-11-6, plan task 5).

--check (the default) reads a fixed file set and fails on every reference that floats:

  workflows      every `uses:` in .github/workflows/*.yml|yaml is `owner/repo[/path]@<40 lowercase hex>` followed by a
                 `# vX.Y.Z` comment; a `./` local action is allowed; a `docker://` reference needs `@sha256:<64 hex>`.
                 Every `image:` under a job's `services:` or `container:` (and an inline `container: <image>`) carries
                 `@sha256:<64 hex>`. Every `docker run`, `docker create` and `docker pull` (also `docker container
                 run|create`, `docker image pull`, by path, with global options, or by podman or nerdctl) in a `run:` script names its image, the first word after the
                 known options, with `@sha256:<64 hex>`; an image from a shell variable, an option the checker does not
                 know before the image, or no image is refused (fail closed).
  Dockerfiles    every FROM of the fixed tuple DOCKERFILES carries `@sha256:<64 hex>`, except `FROM <an earlier stage
                 alias>` and `FROM scratch`; a FROM whose image is substituted from an ARG is refused. So do the image
                 of every COPY/ADD `--from=` and every RUN `--mount=...,from=` (an earlier stage alias or a stage index
                 excepted; an ARG-substituted one refused) and a `# syntax=` parser directive's frontend image. A slice
                 that adds a Dockerfile adds it to the tuple (a test fails on any tracked Dockerfile outside it).
  Cloud Build    every `steps[].name` in infra/cloudbuild/*.yaml carries `@sha256:<64 hex>`; a tagless name floats. The
                 `images:` list holds the build's outputs, not inputs, and is not checked.
  flow style     the reader reads block-style YAML. A line of a workflow (a `uses:` or `image:` key) or of a Cloud Build
                 config (a `name:` key) that it cannot read as exactly that one block-style entry is refused as
                 unparsed (fail closed), never skipped; so is every flow mapping, flow sequence holding one or left
                 open, anchor, alias, tag, explicit key and escaped key in those files, whatever it names.
  :latest        no `image:` value or Cloud Build step name in a YAML file under infra/, and no image-shaped
                 `<host>/<path>:latest` token on a non-comment line of those files, ends in `:latest`. Markdown is not
                 read for this rule, and a secret version alias (`NAME=secret:latest`) is not an image reference.
                 infra/k8s/ is quarantined: its YAML is skipped while infra/k8s/README.md exists and says the manifests
                 are "not a deploy path" (production is Cloud Run); without that README its YAML is checked.

A file whose name matches `*.env*` or `secret*` is never opened, wherever it lies. Every path printed is POSIX.

EXEMPTIONS names each reference that still floats: (file, job or section, exact line text, count, owner and blocker).
The number of floating lines matching an entry must equal its count exactly: more fail as floating, fewer (none
included) fail as a stale entry. The list is empty: every reference is pinned, and no later slice adds an entry
(E17h); a slice that adds an action or image pins it, with values from a one-off CI discovery run.

--prove re-proves every pinned value in the same file set (it needs the network, so it runs in CI):
  actions        `git ls-remote https://github.com/<owner>/<repo> refs/tags/<vX.Y.Z> refs/tags/<vX.Y.Z>^{}`: the peeled
                 commit of the commented tag (the tag's own commit when it is not annotated) equals the pinned SHA.
  images         `docker buildx imagetools inspect <repository>@sha256:<digest>` exits 0 for every digest-pinned FROM,
                 COPY/ADD --from, RUN --mount from= or `# syntax=` image, workflow service, container, docker:// or
                 run: script image and Cloud Build step image: the digest exists in that
                 repository. It is not compared with the moving tag.
  A missing tag, a different commit or a missing digest fails. Exempted lines are not proved; they are listed.
  Transient reads: a read that times out (exit 124) or exits non-zero with a network error on stderr (a name that does
  not resolve, a refused or reset connection, a TLS or i/o timeout, an HTTP 5xx or 429) is retried, at most
  PROCESS_ATTEMPTS times in all, after waits of RETRY_WAIT_SECONDS, and every attempt and wait of one read fits in
  PROCESS_BUDGET_SECONDS; each retry prints one `retry:` line on stderr. A read that answered is never retried: a wrong
  commit, a missing tag (exit 0), and any `not found`, 404, `manifest unknown` or authorization error are judged at once,
  so a retry never turns a mismatch into a pass. A read still failing after its attempts or its budget fails as before.
  (In CI run 46892547227 three `git ls-remote` reads of one tag timed out while 28 of 31 pins proved.)

--discover [REF ...] prints values and changes no file. With REFs (an action `owner/repo[/path]@<tag>` or an image
`<repository>[:<tag>]`) it prints, for an action, the commit of the tag and every vX.Y.Z tag at that commit
(`git ls-remote --tags`), and for an image its tag's top-level digest, a multi-arch index where the repository publishes one (`docker buildx
imagetools inspect <ref>`).
Without REFs it does the same for every exempted reference and reports every pinned line against its tag's current
value (an action against its major tag, an image against its tag): the refresh report. It does not read EXEMPTIONS
when REFs are given.

Every process goes through run_process, whose argv must start with `git ls-remote` or `docker buildx imagetools
inspect` (ALLOWED_PREFIXES), and --prove and --discover read through read_process, the bounded retry above; --check starts no process and makes no network call. Standard library only.

Exit 0 when clean, 1 on any violation, failed proof or failed discovery (each printed as `path:line: rule` or a
`prove:`/`discover:` line), 2 on a usage error.

Run: python scripts/check_supply_chain_pins.py --check
     python scripts/check_supply_chain_pins.py --prove
     python scripts/check_supply_chain_pins.py --discover actions/checkout@v7 postgres:16
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
import os
from pathlib import Path
import re
import subprocess
import sys
import time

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

# Every reference that still floats, as (file, job or section, exact line text, count, owner and blocker). Empty: slice
# 11-E pinned every reference present at its base (values from CI run 46641387439), and no later slice adds one (E17h).
EXEMPTIONS: tuple[tuple[str, str, str, int, str], ...] = ()

SHA_PIN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^v\d+\.\d+\.\d+\b")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
KEY = re.compile(r"""^(?P<key>"[^"]*"|'[^']*'|[A-Za-z0-9_./${}-]+)\s*:(?:\s+(?P<rest>.*)|\s*)$""")
BLOCK_SCALAR = re.compile(r"^[|>][-+0-9]*$")
# A reference key on a line (outside a block scalar and a comment) the reader must turn into an entry of that key: a key
# in a flow collection, or any other form, is RULE_UNPARSED (fail closed). Quoted text not used as a key is ignored.
REFERENCE_KEY = re.compile(r"""(?:^|[\s{\[,?-])["']?(?P<key>[A-Za-z]+)["']?\s*:(?=\s|$)""")
QUOTED = re.compile(r"""(["'])(?:(?!\1).)*\1""")
KEY_FOLLOWS = re.compile(r"\s*:")
WORKFLOW_REFERENCE_KEYS = ("uses", "image")
CLOUD_BUILD_REFERENCE_KEYS = ("name",)
# A docker command in a workflow run: script that starts a container from an image or pulls one.
# (also by path, with global options before the verb, or by the docker-compatible podman and nerdctl)
DOCKER_COMMAND = re.compile(r"(?<![\w.-])(?:docker|podman|nerdctl)(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+(?:(?:container|image)\s+)?(?P<verb>run|create|pull)(?=\s|$)(?P<rest>.*)")
SHELL_TOKEN = re.compile(r"""(?:"(?:\\.|[^"\\])*"|[^\s"])+""")
SHELL_SEPARATORS = ("&&", "||", ";", "|", ">", "<", "&")
# Options of docker run/create/pull: those that take the next word as their value, and those that take none. Any other
# option before the image is RULE_RUN_UNPARSED (fail closed), so the image is never misread.
DOCKER_VALUE_OPTIONS = frozenset((
    "-a", "-c", "-e", "-h", "-l", "-m", "-p", "-u", "-v", "-w", "--add-host", "--annotation", "--attach", "--blkio-weight",
    "--cap-add", "--cap-drop", "--cgroup-parent", "--cgroupns", "--cidfile", "--cpu-shares", "--cpus", "--cpuset-cpus",
    "--cpuset-mems", "--device", "--dns", "--dns-option", "--dns-search", "--entrypoint", "--env", "--env-file", "--expose",
    "--gpus", "--group-add", "--health-cmd", "--health-interval", "--health-retries", "--health-start-period",
    "--health-timeout", "--hostname", "--ip", "--ip6", "--ipc", "--label", "--label-file", "--link", "--log-driver",
    "--log-opt", "--mac-address", "--memory", "--memory-reservation", "--memory-swap", "--mount", "--name", "--net",
    "--network", "--network-alias", "--pid", "--platform", "--publish", "--pull", "--restart", "--runtime",
    "--security-opt", "--shm-size", "--stop-signal", "--stop-timeout", "--storage-opt", "--sysctl", "--tmpfs", "--ulimit",
    "--user", "--userns", "--uts", "--volume", "--volumes-from", "--workdir",
))
DOCKER_FLAG_OPTIONS = frozenset((
    "-d", "-i", "-t", "-it", "-ti", "-q", "-P", "--rm", "--detach", "--init", "--interactive", "--tty", "--privileged",
    "--read-only", "--publish-all", "--quiet", "--all-tags", "--no-healthcheck", "--disable-content-trust",
    "--oom-kill-disable",
))
SYNTAX_DIRECTIVE = re.compile(r"^#\s*syntax\s*=\s*(?P<image>\S+)\s*$", re.IGNORECASE)
LATEST_IMAGE_TOKEN = re.compile(r"(?<![\w./${}-])[A-Za-z0-9][A-Za-z0-9._-]*(?::\d+)?(?:/[A-Za-z0-9._${}-]+)+:latest(?![\w.-])")

RULE_USES_TAG = "uses: not pinned to a 40-hex commit SHA"
RULE_USES_COMMENT = "uses: SHA pin without a '# vX.Y.Z' version comment"
RULE_USES_DOCKER = "uses: docker:// reference without an @sha256 digest"
RULE_SERVICE_IMAGE = "image: service or container image without an @sha256 digest"
RULE_FROM = "FROM: base image without an @sha256 digest"
RULE_FROM_ARG = "FROM: image substituted from an ARG"
RULE_STEP_IMAGE = "Cloud Build step image without an @sha256 digest"
RULE_LATEST = ":latest image reference under infra/"
RULE_UNPARSED = "unparsed reference: use block-style YAML"
RULE_COPY_FROM = "COPY/ADD --from: external image without an @sha256 digest"
RULE_MOUNT_FROM = "RUN --mount from=: external image without an @sha256 digest"
RULE_IMAGE_ARG = "--from or from= image substituted from an ARG"
RULE_SYNTAX = "# syntax= directive: frontend image without an @sha256 digest"
RULE_RUN_IMAGE = "docker run/create/pull in a run: script without an @sha256 image digest"
RULE_RUN_ARG = "docker run/create/pull in a run: script with an image substituted from a variable"
RULE_RUN_UNPARSED = "docker run/create/pull in a run: script the checker cannot read: use the known options"
RULE_README = f"{QUARANTINE_README} is missing or does not say '{QUARANTINE_PHRASE}'"
RULE_MISSING = "listed Dockerfile is missing"

# The only processes this script starts: a remote tag read and an image index read (both read-only).
ALLOWED_PREFIXES = (("git", "ls-remote"), ("docker", "buildx", "imagetools", "inspect"))
PROCESS_TIMEOUT_SECONDS = 120
# A transient read is retried (CI run 46892547227): PROCESS_ATTEMPTS attempts in all, RETRY_WAIT_SECONDS before the second
# and the third, and every attempt and wait of one read within PROCESS_BUDGET_SECONDS (an attempt's timeout is cut to
# what is left; no attempt starts with less than MIN_ATTEMPT_SECONDS left after its wait).
PROCESS_ATTEMPTS = 3
RETRY_WAIT_SECONDS = (5, 15)
PROCESS_BUDGET_SECONDS = 300
MIN_ATTEMPT_SECONDS = 10
TIMED_OUT = 124  # run_process's exit code for a process killed at its timeout (127: the program could not start)
# An answer, never retried: the repository, tag or digest is not there, or the read is not allowed.
ANSWERED = re.compile(r"not found|manifest unknown|\b404\b|unauthori[sz]ed|denied|forbidden|could not read username", re.IGNORECASE)
NETWORK_ERROR = re.compile(
    r"could not resolve host|temporary failure in name resolution|failed to connect|connection (?:timed out|reset|refused)"
    r"|operation timed out|i/o timeout|tls handshake timeout|ssl_error|gnutls|rpc failed|early eof|remote end hung up"
    r"|returned error: 5\d\d|\b50[234]\b|service unavailable|bad gateway|gateway time-?out|\b429\b|too many requests"
    r"|toomanyrequests", re.IGNORECASE)
GITHUB = "https://github.com/"
VERSION_TAG = re.compile(r"^v\d+\.\d+\.\d+$")
ACTION_REFERENCE = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?)@(?P<tag>[A-Za-z0-9_.-]+)$")
INDEX_DIGEST = re.compile(r"^Digest:\s+(sha256:[0-9a-f]{64})\s*$", re.MULTILINE)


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


@dataclass(frozen=True)
class Pin:
    """A pinned reference: an action at a commit SHA with its version comment, or an image at a digest."""

    path: str
    line: int
    kind: str  # "action" or "image"
    reference: str  # owner/repo[/path]@<sha>, or <repository>[:<tag>]@sha256:<digest>
    version: str = ""  # the action's commented vX.Y.Z tag

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.reference}" + (f" # {self.version}" if self.version else "")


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


def yaml_entries(text: str, blocks: dict[int, list[tuple[int, str]]] | None = None) -> list[Entry]:
    """The `key: value` lines of a YAML document with the keys above each one, read by indentation. Block scalar
    content (after `|` or `>`) is not read as keys; with `blocks`, it is collected there as (line, text) under the line
    of the entry whose value it is. Enough YAML for workflows and Cloud Build configs; no library. A line it cannot read
    as a block-style entry is skipped here; unparsed_references() makes each such reference line a violation."""
    entries: list[Entry] = []
    stack: list[tuple[int, str]] = []
    block: int | None = None
    owner = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(" "))
        if block is not None:
            if not stripped or indent > block:
                if blocks is not None:
                    blocks.setdefault(owner, []).append((number, raw))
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
            block, owner = indent, number
    return entries


def _code_part(line: str) -> str:
    """The part of a YAML line before its comment ("" for a comment line)."""
    if line.lstrip().startswith("#"):
        return ""
    match = re.search(r"\s#", line)
    return line[: match.start()] if match else line


def _unreadable(raw: str) -> bool:
    """True when the line's item or value is a flow mapping, a flow sequence that holds one or does not close on the line,
    an anchor, alias, tag or explicit key, or its key is a quoted one with an escape."""
    content = raw.strip()
    if not content or content.startswith("#"):
        return False
    while content.startswith("- "):
        content = content[2:].lstrip(" ")
    if content.startswith(("{", "&", "*", "!", "? ")):
        return True
    match = KEY.match(content)
    if match and match["key"].startswith('"') and "\\" in match["key"]:
        return True
    if not match and content[0] not in "\"'" and re.search(r":\s+[{\[&*!]", content):  # a key this reader does not know
        return True
    value = (match["rest"] or "").strip() if match else content
    if value.startswith("["):
        code = QUOTED.sub("", value)
        return "{" in value or "]" not in code
    return value.startswith(("{", "&", "*", "!"))


def unparsed_references(text: str, keys: tuple[str, ...]) -> list[tuple[int, str]]:
    """(line, text) of every line, outside block scalars and comments, that names one of `keys` as a key but is not read
    as exactly one block-style entry of that key with a plain or quoted value (flow style, two keys on a line ...), and
    of every line, whatever it names, with YAML this reader cannot see into (_unreadable)."""
    blocks: dict[int, list[tuple[int, str]]] = {}
    by_line = {entry.line: entry for entry in yaml_entries(text, blocks)}
    inside = {number for lines in blocks.values() for number, _raw in lines}
    found = []
    for number, raw in enumerate(text.splitlines(), start=1):
        if number in inside:
            continue
        if _unreadable(raw):
            found.append((number, raw.strip()))
            continue
        code = _code_part(raw)  # quoted text is dropped unless it is a key (read left to right, one quote at a time)
        code = QUOTED.sub(lambda quoted: quoted[0] if KEY_FOLLOWS.match(code, quoted.end()) else "", code).strip()
        named = [match["key"] for match in REFERENCE_KEY.finditer(code) if match["key"] in keys]
        if not named:
            continue
        entry = by_line.get(number)
        if len(named) != 1 or entry is None or entry.key != named[0] or entry.value.startswith(("{", "[")):
            found.append((number, raw.strip()))
    return found


def _run_scripts(text: str):
    """(entry, job or "workflow", [(line, shell line)]) for every `run:` of a workflow: a one-line value, or the lines of
    its block scalar with backslash-continued lines joined (each at its first line). Only a whole-line shell comment is
    dropped: a '#' later in a line may stand inside quotes, so the rest of the line is read (fail closed)."""
    blocks: dict[int, list[tuple[int, str]]] = {}
    for entry in yaml_entries(text, blocks):
        if entry.key != "run":
            continue
        section = entry.parents[1] if len(entry.parents) > 1 and entry.parents[0] == "jobs" else "workflow"
        raw_lines = blocks.get(entry.line, []) if BLOCK_SCALAR.match(entry.value) else [(entry.line, entry.value)]
        lines, pending, start = [], "", 0
        for number, raw in raw_lines:
            code = "" if raw.lstrip().startswith("#") else raw.rstrip()
            if not pending:
                start = number
            if code.endswith("\\"):
                pending += code[:-1] + " "
                continue
            lines.append((start, pending + code))
            pending = ""
        if pending:
            lines.append((start, pending))
        yield entry, section, lines


def docker_images(line: str) -> list[tuple[str | None, str | None]]:
    """(image, None) or (None, rule) for each `docker run|create|pull` of a shell line: the image is the first word after
    the command's options; an unknown option before it, or no image, is RULE_RUN_UNPARSED (fail closed)."""
    found = []
    for match in DOCKER_COMMAND.finditer(line):
        words = SHELL_TOKEN.findall(match["rest"])
        image, rule, index = None, RULE_RUN_UNPARSED, 0
        while index < len(words):
            word = words[index]
            if word.startswith(SHELL_SEPARATORS):
                break
            if word.startswith("-"):
                name = word.split("=", 1)[0]
                if name in DOCKER_VALUE_OPTIONS:
                    index += 1 if "=" in word else 2
                    continue
                if name in DOCKER_FLAG_OPTIONS and "=" not in word:
                    index += 1
                    continue
                break
            image = _unquote(word)
            rule = RULE_RUN_ARG if "$" in image else (None if DIGEST.search(image) else RULE_RUN_IMAGE)
            break
        found.append((image if rule is None else None, rule))
    return found


def _workflow_run_images(text: str):
    """(line, job or "workflow", shell line, image or None, rule or None) for each docker image a run: script names."""
    for _entry, section, lines in _run_scripts(text):
        for number, line in lines:
            for image, rule in docker_images(line):
                yield number, section, line.strip(), image, rule


def _workflow_references(text: str):
    """(entry, job or "workflow", "uses" or "image") for every `uses:` and every job service or container image."""
    for entry in yaml_entries(text):
        section = entry.parents[1] if len(entry.parents) > 1 and entry.parents[0] == "jobs" else "workflow"
        if entry.key == "uses":
            yield entry, section, "uses"
        elif entry.parents[:1] == ("jobs",) and (
            (entry.key == "image" and ("services" in entry.parents[2:] or "container" in entry.parents[2:]))
            or (entry.key == "container" and len(entry.parents) == 2 and entry.value and entry.value[0] not in "{[")
        ):
            yield entry, section, "image"


def check_workflow(path: str, text: str) -> list[Violation]:
    found = [Violation(path, number, "workflow", line, RULE_UNPARSED) for number, line in unparsed_references(text, WORKFLOW_REFERENCE_KEYS)]
    found += [Violation(path, number, section, line, rule) for number, section, line, _image, rule in _workflow_run_images(text) if rule]
    for entry, section, kind in _workflow_references(text):
        value = entry.value
        if kind == "image":
            if not DIGEST.search(value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_SERVICE_IMAGE))
        elif value.startswith("./"):
            continue
        elif value.startswith("docker://"):
            if not DIGEST.search(value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_USES_DOCKER))
        elif not SHA_PIN.match(value):
            found.append(Violation(path, entry.line, section, entry.text, RULE_USES_TAG))
        elif not (entry.comment and VERSION_COMMENT.match(entry.comment)):
            found.append(Violation(path, entry.line, section, entry.text, RULE_USES_COMMENT))
    return sorted(found, key=lambda violation: violation.line)


def workflow_pins(path: str, text: str) -> list[Pin]:
    found = []
    for entry, _section, kind in _workflow_references(text):
        value = entry.value
        if kind == "image" and DIGEST.search(value):
            found.append(Pin(path, entry.line, "image", value))
        elif kind == "uses" and value.startswith("docker://") and DIGEST.search(value):
            found.append(Pin(path, entry.line, "image", value[len("docker://"):]))
        elif kind == "uses" and SHA_PIN.match(value) and entry.comment and VERSION_COMMENT.match(entry.comment):
            found.append(Pin(path, entry.line, "action", value, VERSION_COMMENT.match(entry.comment).group(0)))
    found += [Pin(path, number, "image", image) for number, _section, _line, image, rule in _workflow_run_images(text) if not rule]
    return sorted(found, key=lambda pin: pin.line)


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Dockerfile instructions with their first line number; a trailing backslash joins the next line."""
    lines, pending, start = [], "", 0
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.rstrip()
        if stripped.lstrip().startswith("#"):  # a comment continues nothing and ends no continued instruction
            continue
        if not pending:
            start = number
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        lines.append((start, pending + stripped))
        pending = ""
    if pending:
        lines.append((start, pending))
    return lines


def _external(image: str, aliases: set[str], rule: str) -> tuple[str, str | None]:
    """(kind, rule) of an image a COPY/ADD --from= or a RUN --mount from= names: "stage" for an earlier stage alias or a
    stage index, "arg" for an ARG-substituted one, else "base" with `rule`."""
    if "$" in image:
        return "arg", RULE_IMAGE_ARG
    if image.isdigit() or image.lower() in aliases:
        return "stage", None
    return "base", rule


def _dockerfile_images(text: str):
    """(line, section, text, image, kind, rule) for every image a Dockerfile names: the `# syntax=` parser directive
    (section "directive"), every FROM (section: its stage alias or "stage N"), every COPY/ADD --from= and every RUN
    --mount from= (section "stage N" of the stage they are in). kind is "arg" for an ARG-substituted image, "stage" for
    scratch, an earlier stage alias or a stage index, else "base"; rule is the violation an unpinned one breaks."""
    for number, raw in enumerate(text.splitlines(), start=1):  # parser directives: comment lines before any instruction
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            break
        directive = SYNTAX_DIRECTIVE.match(stripped)
        if directive:
            yield number, "directive", stripped, directive["image"], "base", RULE_SYNTAX
    aliases: set[str] = set()
    stage = 0
    for number, line in _logical_lines(text):
        words = line.split()
        if words and words[0].upper() == "ONBUILD":
            words = words[1:]
        if not words or words[0].startswith("#"):
            continue
        instruction = words[0].upper()
        if instruction == "FROM":
            stage += 1
            arguments = [word for word in words[1:] if not word.startswith("--")]
            image = arguments[0] if arguments else ""
            alias = arguments[2] if len(arguments) >= 3 and arguments[1].upper() == "AS" else None
            if "$" in image:
                kind, rule = "arg", RULE_FROM_ARG
            elif image.lower() == "scratch" or image.lower() in aliases:
                kind, rule = "stage", None
            else:
                kind, rule = "base", RULE_FROM
            yield number, alias or f"stage {stage}", line.strip(), image, kind, rule
            if alias:
                aliases.add(alias.lower())
        elif instruction in ("COPY", "ADD"):
            for word in words[1:]:
                if word.startswith("--from="):
                    image = word.removeprefix("--from=")
                    yield (number, f"stage {stage}", line.strip(), image, *_external(image, aliases, RULE_COPY_FROM))
        elif instruction == "RUN":
            for word in words[1:]:
                if word.startswith("--mount="):
                    for option in word.removeprefix("--mount=").split(","):
                        key, _, value = option.partition("=")
                        if key == "from":
                            yield (number, f"stage {stage}", line.strip(), value, *_external(value, aliases, RULE_MOUNT_FROM))


def check_dockerfile(path: str, text: str) -> list[Violation]:
    found = []
    for number, section, line, image, kind, rule in _dockerfile_images(text):
        if kind == "arg" or (kind == "base" and not DIGEST.search(image)):
            found.append(Violation(path, number, section, line, rule))
    return found


def dockerfile_pins(path: str, text: str) -> list[Pin]:
    return [Pin(path, number, "image", image) for number, _section, _line, image, kind, _rule in _dockerfile_images(text)
            if kind == "base" and DIGEST.search(image)]


def check_infra_yaml(path: str, text: str) -> list[Violation]:
    found = []
    cloud_build = path.startswith(CLOUD_BUILD_DIRECTORY + "/")
    if cloud_build:
        found += [Violation(path, number, "steps", line, RULE_UNPARSED)
                  for number, line in unparsed_references(text, CLOUD_BUILD_REFERENCE_KEYS)]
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


def cloud_build_pins(path: str, text: str) -> list[Pin]:
    return [Pin(path, entry.line, "image", entry.value) for entry in yaml_entries(text)
            if entry.key == "name" and entry.parents == ("steps",) and DIGEST.search(entry.value)]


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


def pins(root: Path, dockerfiles: tuple[str, ...] = DOCKERFILES) -> list[Pin]:
    """Every pinned action and image in the workflows, the Dockerfile tuple and the Cloud Build configs under `root`."""
    found: list[Pin] = []
    for path in _files(root / WORKFLOW_DIRECTORY, ("*.yml", "*.yaml"), recursive=False):
        found += workflow_pins(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
    for name in dockerfiles:
        path = root / name
        if not never_opened(path.name) and path.is_file():
            found += dockerfile_pins(Path(name).as_posix(), path.read_text(encoding="utf-8"))
    for path in _files(root / CLOUD_BUILD_DIRECTORY, ("*.yaml", "*.yml"), recursive=False):
        found += cloud_build_pins(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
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


# --- processes -------------------------------------------------------------------------------------------------------


def run_process(argv: list[str], timeout: float = PROCESS_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of one allowed read-only command. Any other argv is refused before it starts. A
    process killed at its timeout is exit TIMED_OUT; one that could not start is exit 127."""
    if not any(tuple(argv[: len(prefix)]) == prefix for prefix in ALLOWED_PREFIXES):
        raise ValueError(f"process not on the allow-list: {' '.join(argv[:4])}")
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=environment)
    except subprocess.TimeoutExpired as error:
        return TIMED_OUT, "", f"{type(error).__name__}: {error}"
    except OSError as error:
        return 127, "", f"{type(error).__name__}: {error}"
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def transient(code: int, err: str) -> bool:
    """True when a failed read may succeed if repeated: a timeout, or a network error exit. An exit 0, a program that
    could not start (127) and an answer (ANSWERED: not found, 404, unauthorized ...) are never transient."""
    if code == 0 or code == 127:
        return False
    if code == TIMED_OUT and err.startswith("TimeoutExpired"):
        return True
    return not ANSWERED.search(err) and bool(NETWORK_ERROR.search(err))


def read_process(argv: list[str]) -> tuple[int, str, str]:
    """run_process with the bounded retry of a transient failure (module docstring): the last attempt's result."""
    start = time.monotonic()
    shown = " ".join(argv)
    attempt = 1
    while True:
        left = PROCESS_BUDGET_SECONDS - (time.monotonic() - start)
        code, out, err = run_process(argv, timeout=min(PROCESS_TIMEOUT_SECONDS, left))
        if not transient(code, err):
            return code, out, err
        failed = f"retry: {shown}: attempt {attempt}/{PROCESS_ATTEMPTS} failed (exit {code}: " + (
            "TimeoutExpired" if code == TIMED_OUT else _first_line(err)) + ")"
        if attempt == PROCESS_ATTEMPTS:
            print(f"{failed}; giving up", file=sys.stderr, flush=True)
            return code, out, err
        wait = RETRY_WAIT_SECONDS[attempt - 1]
        if PROCESS_BUDGET_SECONDS - (time.monotonic() - start) - wait < MIN_ATTEMPT_SECONDS:
            print(f"{failed}; giving up (the read's time budget is spent)", file=sys.stderr, flush=True)
            return code, out, err
        attempt += 1
        print(f"{failed}; attempt {attempt} in {wait} s", file=sys.stderr, flush=True)
        time.sleep(wait)


def _first_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[0][:200] if lines else "(no output)"


def _remote_tags(output: str) -> dict[str, str]:
    """`git ls-remote` output as {ref name: object id}."""
    refs = {}
    for line in output.splitlines():
        sha, _, ref = line.strip().partition("\t")
        if ref:
            refs[ref] = sha
    return refs


def _tag_commit(refs: dict[str, str], tag: str) -> str | None:
    """The commit a tag names: the peeled entry of an annotated tag, else the tag's own entry."""
    return refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")


def _repository_url(action: str) -> str:
    return GITHUB + "/".join(action.split("/")[:2])


def split_image(reference: str) -> tuple[str, str | None, str | None]:
    """(repository, tag or None, digest or None) of an image reference."""
    name, _, digest = reference.partition("@")
    slash, colon = name.rfind("/"), name.rfind(":")
    if colon > slash:
        return name[:colon], name[colon + 1 :], digest or None
    return name, None, digest or None


def prove_action(pin: Pin) -> str | None:
    """None when the pinned SHA is the commit of its commented tag, else the problem."""
    name, _, sha = pin.reference.partition("@")
    code, out, err = read_process(["git", "ls-remote", _repository_url(name), f"refs/tags/{pin.version}", f"refs/tags/{pin.version}^{{}}"])
    if code != 0:
        return f"{pin}: prove: git ls-remote failed (exit {code}): {_first_line(err)}"
    commit = _tag_commit(_remote_tags(out), pin.version)
    if commit is None:
        return f"{pin}: prove: tag {pin.version} not found in {_repository_url(name)}"
    if commit != sha:
        return f"{pin}: prove: tag {pin.version} is commit {commit}, not the pinned {sha}"
    return None


def prove_image(pin: Pin) -> str | None:
    """None when the pinned digest exists in its repository, else the problem."""
    repository, _tag, digest = split_image(pin.reference)
    code, _out, err = read_process(["docker", "buildx", "imagetools", "inspect", f"{repository}@{digest}"])
    if code != 0:
        return f"{pin}: prove: digest not found in {repository} (exit {code}): {_first_line(err)}"
    return None


def _exemption_lines(exemptions) -> list[str]:
    return [f"exempt (not proved): {path} ({section}) {text!r} x{count}" for path, section, text, count, _owner in exemptions]


def prove(root: Path | None = None, exemptions=None, dockerfiles: tuple[str, ...] | None = None) -> tuple[list[str], list[str]]:
    """(report lines, problems): every pin under `root` proved, every exempted line listed."""
    root = REPO_ROOT if root is None else root
    exemptions = EXEMPTIONS if exemptions is None else exemptions
    lines, problems = [], []
    for pin in pins(root, DOCKERFILES if dockerfiles is None else dockerfiles):
        problem = prove_action(pin) if pin.kind == "action" else prove_image(pin)
        if problem:
            problems.append(problem)
        else:
            lines.append(f"proved {pin}")
    return lines + _exemption_lines(exemptions), problems


def discover_action(reference: str) -> tuple[str | None, str | None]:
    """(commit, report line) of `owner/repo[/path]@<tag>`, or (None, problem)."""
    match = ACTION_REFERENCE.match(reference)
    if not match:
        return None, f"discover: {reference}: not an action reference owner/repo[/path]@<tag>"
    name, tag = match["name"], match["tag"]
    code, out, err = read_process(["git", "ls-remote", "--tags", _repository_url(name)])
    if code != 0:
        return None, f"discover: {reference}: git ls-remote failed (exit {code}): {_first_line(err)}"
    refs = _remote_tags(out)
    commit = _tag_commit(refs, tag)
    if commit is None:
        return None, f"discover: {reference}: tag {tag} not found in {_repository_url(name)}"
    versions = sorted({ref.removeprefix("refs/tags/").removesuffix("^{}") for ref in refs if ref.startswith("refs/tags/")}, key=_version_key)
    at_commit = [version for version in versions if VERSION_TAG.match(version) and _tag_commit(refs, version) == commit]
    comment = f" # {at_commit[-1]}" if at_commit else " # (no vX.Y.Z tag at that commit)"
    return commit, f"action {reference} -> {name}@{commit}{comment} (vX.Y.Z tags at that commit: {', '.join(at_commit) or 'none'})"


def _version_key(version: str) -> tuple:
    return tuple(int(part) if part.isdigit() else -1 for part in version.lstrip("v").split("."))


def discover_image(reference: str) -> tuple[str | None, str | None]:
    """(index digest, report line) of an image reference, or (None, problem)."""
    code, out, err = read_process(["docker", "buildx", "imagetools", "inspect", reference])
    if code != 0:
        return None, f"discover: {reference}: imagetools inspect failed (exit {code}): {_first_line(err)}"
    match = INDEX_DIGEST.search(out)
    if not match:
        return None, f"discover: {reference}: no top-level Digest line in the inspect output: {_first_line(out)}"
    repository, tag, _digest = split_image(reference)
    shown = f"{repository}:{tag}" if tag else repository
    return match.group(1), f"image {reference} -> {shown}@{match.group(1)}"


def _is_action(reference: str) -> bool:
    return "@" in reference and "@sha256:" not in reference and bool(ACTION_REFERENCE.match(reference))


def reference_of(text: str) -> str:
    """The action or image an exempted line names (its `uses:`, `image:` or step `name:` value, or its FROM image)."""
    words = text.lstrip("- ").split()
    if words and words[0].upper() == "FROM":
        return next(word for word in words[1:] if not word.startswith("--"))
    return _unquote(text.lstrip("- ").partition(":")[2].strip())


def discover(references: list[str] | None = None, root: Path | None = None, exemptions=None,
             dockerfiles: tuple[str, ...] | None = None) -> tuple[list[str], list[str]]:
    """(report lines, problems). With `references`, only those; else every exempted reference and every pinned line."""
    lines, problems = [], []
    seen: dict[str, str | None] = {}

    def one(reference: str):
        if reference not in seen:  # each reference is read and reported once
            value, line = discover_action(reference) if _is_action(reference) else discover_image(reference)
            (lines if value else problems).append(line)
            seen[reference] = value
        return seen[reference]

    if references:
        for reference in references:
            one(reference)
        return lines, problems
    root = REPO_ROOT if root is None else root
    exemptions = EXEMPTIONS if exemptions is None else exemptions
    for reference in dict.fromkeys(reference_of(text) for _path, _section, text, _count, _owner in exemptions):
        one(reference)
    for pin in pins(root, DOCKERFILES if dockerfiles is None else dockerfiles):
        if pin.kind == "action":
            name, _, sha = pin.reference.partition("@")
            current = one(f"{name}@{pin.version.split('.')[0]}")
            pinned = sha
        else:
            repository, tag, pinned = split_image(pin.reference)
            current = one(f"{repository}:{tag}" if tag else repository)
        if current:
            lines.append(f"pinned {pin}: {'current' if current == pinned else 'differs from its tag now (' + current + ')'}")
    return lines, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail on any tag-pinned action, floating image or :latest image under infra/.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check the pins (the default)")
    mode.add_argument("--prove", action="store_true", help="prove every pinned SHA (git ls-remote) and digest (imagetools)")
    mode.add_argument("--discover", action="store_true", help="print the current values of REFs (or of every exempted and pinned line)")
    parser.add_argument("refs", nargs="*", metavar="REF", help="--discover only: owner/repo[/path]@<tag> or <image>[:<tag>]")
    args = parser.parse_args(argv)
    if args.refs and not args.discover:
        parser.error("REF arguments are read only with --discover")
    if args.prove or args.discover:
        lines, problems = prove() if args.prove else discover(args.refs)
        for line in lines + problems:
            print(line)
        if args.prove:
            proved = sum(line.startswith("proved ") for line in lines)
            print(f"supply-chain proof: {len(problems)} problem(s); {proved} pin(s) proved; {len(lines) - proved} exempted entries listed, not proved")
        else:
            print(f"supply-chain discovery: {len(problems)} problem(s); {len(lines)} line(s) reported")
        return 1 if problems else 0
    problems = check()
    for problem in problems:
        print(problem)
    exempt = sum(count for *_, count, _owner in EXEMPTIONS)
    print(f"supply-chain pins: {len(problems)} problem(s); {exempt} floating line(s) exempted in {len(EXEMPTIONS)} entries")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
