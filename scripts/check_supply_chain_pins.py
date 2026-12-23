"""Supply-chain pin checker (Phase 11 design E17a, E17b, E17g, E17h; AC-11-6, plan task 5).

--check (the default) reads a fixed file set and fails on every reference that floats:

  workflows      every `uses:` in .github/workflows/*.yml|yaml is `owner/repo[/path]@<40 lowercase hex>` followed by a
                 `# vX.Y.Z` comment; a `./.github/workflows/<file>` reusable workflow is allowed (its file is checked too)
                 and any other `./` action is refused (its files are not read); a `docker://` reference needs
                 `@sha256:<64 hex>`. Every `image:` under a job's `services:` or `container:` (and an inline
                 `container: <image>`) carries `@sha256:<64 hex>`. So does every image written in an input (`with:`) of an
                 action or a reusable workflow: the value of a key whose name contains "image" is one image at a digest,
                 and so is each `image=<image>` text in an input's value.
  Dockerfiles    every FROM of the fixed tuple DOCKERFILES carries `@sha256:<64 hex>`, except `FROM <an earlier stage
                 alias>` and `FROM scratch`; a FROM whose image is substituted from an ARG is refused. So does the image
                 of a COPY `--from=` (an earlier stage alias excepted, an ARG-substituted one refused) and of a
                 `# syntax=` parser directive. A slice that adds a Dockerfile adds it to the tuple (a test fails on any
                 tracked Dockerfile outside it).
  Cloud Build    every `steps[].name` in infra/cloudbuild/*.yaml carries `@sha256:<64 hex>`; a tagless name floats. The
                 `images:` list holds the build's outputs, not inputs, and is not checked. A step's arguments can name
                 another image, so a step is one of the two forms the real configs use, laid out as they are: a `bash`
                 image with `-c` and one script, or the `gcr.io/cloud-builders/docker` image with `build -f <a file of
                 DOCKERFILES, under the step's dir> -t <an Artifact Registry tag> [--build-arg <a name of
                 BUILD_ARGUMENTS>=<value>]... .`; any other step key, argument or image is refused.
                 Every file in infra/cloudbuild/ is a .yaml or .yml file; a test fails on a Cloud Build config, Dockerfile
                 or Containerfile elsewhere.
  accepted forms Nothing is parsed to find out whether it is safe: what is not a form below is refused (fail closed).
                 YAML (workflows and Cloud Build): each line outside a block scalar is blank, a comment, or dashes and then
                 `key:`, `key: value` or a scalar item, where a value is one line: plain, quoted without escapes, a flow
                 sequence of plain or quoted items, or a `|` or `>-` block header. So flow mappings, anchors, aliases,
                 tags, explicit, quoted or spaced keys, escapes and values that continue on another line are refused.
                 Container tools: every line of those files that names docker, podman, nerdctl, buildah, skopeo, crane,
                 kubectl, trivy, apptainer or kind
                 (CONTAINER_WORD: in any case, as part of a word (kind only as a word), with quotes and backslashes dropped and
                 backslash-continued lines joined), wherever it stands (a script, its comment, an env value, a step name),
                 is an exact line of the reviewed list CONTAINER_LINES, in the file the list names, or is itself a checked
                 `uses:`, `image:`, `container:` or step `name:` reference. YAML comments are excepted.
                 Dockerfiles: an instruction starts in column one with one of DOCKERFILE_INSTRUCTIONS (the ones the two
                 files use, upper case); a backslash continues it on the next line, which is not blank and not a comment;
                 FROM is `FROM <image>[ AS <alias>]`; COPY takes only `--chown=` and `--from=`; RUN takes no option; a
                 `--mount` text, a heredoc, `# escape=` and any other parser directive are refused.
                 Control characters, tabs and other line separators are refused in all three. A form or line that a
                 change needs is added to the accepted set, or to CONTAINER_LINES, in that change, in review.
  :latest        no `image:` value or Cloud Build step name in a YAML file under infra/, and no image-shaped
                 `<host>/<path>:latest` token on a non-comment line of those files, ends in `:latest`. Markdown is not
                 read for this rule, and a secret version alias (`NAME=secret:latest`) is not an image reference.
                 infra/k8s/ is quarantined: its YAML is skipped while infra/k8s/README.md exists and says the manifests
                 are "not a deploy path" (production is Cloud Run); without that README its YAML is checked.

What --check does not claim: it guards against accidental floating references and makes a new container command or file
form visible in review. It is no defence against a committer who obfuscates a command (a tool name built from variables,
decoded or downloaded, a script or program that a workflow or a RUN starts, an action's own code) or who edits this
checker. It does not read scripts, docker-compose.yml, an action input that names an image in another way than `with:`
above, or what a pinned image or action fetches when it runs.

A file whose name matches `*.env*` or `secret*` is never opened, wherever it lies. In the two directories whose files run
(.github/workflows and infra/cloudbuild) such a name, and one the check would not read there, is a violation, reported by
name with the file unopened: rename it. Every path printed is POSIX.

EXEMPTIONS names each reference that still floats: (file, job or section, exact line text, count, owner and blocker).
The number of floating lines matching an entry must equal its count exactly: more fail as floating, fewer (none
included) fail as a stale entry. The list is empty: every reference is pinned, and no later slice adds an entry
(E17h); a slice that adds an action or image pins it, with values from a one-off CI discovery run.

--prove re-proves every pinned value in the same file set (it needs the network, so it runs in CI):
  actions        `git ls-remote https://github.com/<owner>/<repo> refs/tags/<vX.Y.Z> refs/tags/<vX.Y.Z>^{}`: the peeled
                 commit of the commented tag (the tag's own commit when it is not annotated) equals the pinned SHA.
  images         `docker buildx imagetools inspect <repository>@sha256:<digest>` exits 0 for every digest-pinned FROM,
                 action input image, COPY --from or `# syntax=` image, workflow service, container or docker:// image, image of a
                 CONTAINER_LINES line and Cloud Build step image: the digest exists in that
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
# The one accepted shape of a workflow or Cloud Build line outside a block scalar (module docstring, "accepted forms").
PLAIN_KEY = re.compile(r"^(?P<key>[A-Za-z0-9_.-]+):(?: +(?P<rest>.*))?$")
BLOCK_HEADERS = ("|", ">-")
QUOTED_VALUE = r"""(?:"[^"\\]*"|'[^']*')"""
PLAIN_ITEM = r"[A-Za-z0-9_./=$-][A-Za-z0-9_./=@$-]*"
FLOW_SEQUENCE = rf"\[ *(?:(?:{QUOTED_VALUE}|{PLAIN_ITEM})(?: *, *(?:{QUOTED_VALUE}|{PLAIN_ITEM}))*)? *\]"
PLAIN_VALUE = r"""(?![-?:](?: |$)|---|\.\.\.)[^\s\[\]{}&*!|>'"%@`,#](?:(?!:(?: |$)| #).)*"""
VALUE = re.compile(rf"^(?:{QUOTED_VALUE}|{FLOW_SEQUENCE}|{PLAIN_VALUE})(?: +#.*)?$")
ODD_CHARACTER = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff]")
CONTAINER_WORD = re.compile(r"docker|podman|nerdctl|buildah|skopeo|crane|kubectl|trivy|apptainer|(?<![a-z0-9])kind(?![a-z0-9])", re.IGNORECASE)
# Every line of a workflow or Cloud Build config that names a container tool and is not a checked reference, reviewed, as
# (file, exact line without its indentation); <digest> stands for 64 hex digits, and an image it ends is a pin.
CONTAINER_LINES: tuple[tuple[str, str], ...] = (
    (".github/workflows/ci.yml", "- run: python scripts/scan_boundary.py --repo --docker-context apps/api/Dockerfile:. --docker-context apps/frontend/Dockerfile:apps/frontend --report boundary-scan.json"),
    (".github/workflows/ci.yml", "- run: docker build -f apps/api/Dockerfile --build-arg GIT_SHA=${{ github.sha }} -t qcai-api-scan:ci ."),
    (".github/workflows/ci.yml", "- run: docker save qcai-api-scan:ci -o api-image.tar"),
    (".github/workflows/ci.yml", "- run: docker build -f apps/frontend/Dockerfile --build-arg GIT_SHA=${{ github.sha }} -t qcai-frontend-scan:ci apps/frontend"),
    (".github/workflows/ci.yml", "- run: docker save qcai-frontend-scan:ci -o frontend-image.tar"),
    (".github/workflows/ci.yml", r'''printf '#!/bin/sh\nexec docker run --rm --network host --user "$(id -u):$(id -g)" -e PGHOST -e PGPORT -e PGUSER -e PGPASSWORD -e PGDATABASE -e PGSSLMODE -e PGCONNECT_TIMEOUT -v /tmp:/tmp -v "$RUNNER_TEMP:$RUNNER_TEMP" postgres:16@sha256:<digest> %s "$@"\n' "$tool" > "$RUNNER_TEMP/pg16bin/$tool"'''),
    ("infra/cloudbuild/api-image.yaml", "- apps/api/Dockerfile"),
    ("infra/cloudbuild/api-image.yaml", "- us-central1-docker.pkg.dev/$PROJECT_ID/qcai-repo/qcai-api:${_GIT_SHA}"),
    ("infra/cloudbuild/frontend-image.yaml", "- Dockerfile"),
    ("infra/cloudbuild/frontend-image.yaml", "- us-central1-docker.pkg.dev/$PROJECT_ID/qcai-repo/qcai-frontend:${_GIT_SHA}"),
)
# The accepted Cloud Build steps (module docstring, "Cloud Build"): the layout of their lines, and the arguments by image.
STEP_KEY = re.compile(r"^(?P<first>  - |    )(?P<key>[a-z]+):(?: (?P<rest>\S.*))?$")
STEP_ARGUMENT = re.compile(r"^      - (?P<rest>\S.*)$")
STEP_TAG = re.compile(r"^us-central1-docker\.pkg\.dev/\$PROJECT_ID/qcai-repo/[a-z0-9-]+:\$\{_GIT_SHA\}$")
BUILD_ARGUMENTS = frozenset(("GIT_SHA", "API_BASE_URL", "NEXT_PUBLIC_API_BASE_URL", "ENABLE_DEMO_AUTH",
                             "NEXT_PUBLIC_ENABLE_DEMO_AUTH", "NEXT_PUBLIC_COOKIE_DOMAIN", "NEXT_PUBLIC_SITE_URL"))
SCRIPT_STEP_IMAGE = "bash"
BUILD_STEP_IMAGE = "gcr.io/cloud-builders/docker"
PINNED_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?::\d+/)?[A-Za-z0-9._/-]*(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
INPUT_IMAGE = re.compile(r"image\s*=\s*(?P<image>[^\s,;]*)", re.IGNORECASE)
DOCKERFILE_INSTRUCTIONS = frozenset(("FROM", "ARG", "ENV", "WORKDIR", "RUN", "COPY", "USER", "EXPOSE", "CMD"))
FROM_LINE = re.compile(r"^FROM (?P<image>\S+)(?: AS (?P<alias>[a-z][a-z0-9_.-]*))?$")
COPY_OPTION = re.compile(r"^--(?:chown=[A-Za-z0-9_:.-]+|from=(?P<image>[A-Za-z0-9_./:@${}-]+))$")
LOCAL_WORKFLOW = re.compile(r"^\./\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
DIRECTIVE = re.compile(r"^#(?:!|\s*\w+\s*=)")
SYNTAX_DIRECTIVE = re.compile(r"^#\s*syntax\s*=\s*(?P<image>\S+)\s*$", re.IGNORECASE)
LATEST_IMAGE_TOKEN = re.compile(r"(?<![\w./${}-])[A-Za-z0-9][A-Za-z0-9._-]*(?::\d+)?(?:/[A-Za-z0-9._${}-]+)+:latest(?![\w.-])")

RULE_USES_TAG = "uses: not pinned to a 40-hex commit SHA"
RULE_USES_COMMENT = "uses: SHA pin without a '# vX.Y.Z' version comment"
RULE_USES_DOCKER = "uses: docker:// reference without an @sha256 digest"
RULE_SERVICE_IMAGE = "image: service or container image without an @sha256 digest"
RULE_FROM = "FROM: base image without an @sha256 digest"
RULE_FROM_ARG = "FROM: image substituted from an ARG"
RULE_STEP_IMAGE = "Cloud Build step image without an @sha256 digest"
RULE_INPUT_IMAGE = "with: image input of an action that is not one image at an @sha256 digest"
RULE_STEP_FORM = "Cloud Build step outside the accepted forms (bash -c, or docker build of a checked Dockerfile)"
RULE_NOT_READ = "workflow or Cloud Build file the checker does not read (its name is never opened or not YAML): rename it"
RULE_LATEST = ":latest image reference under infra/"
RULE_UNPARSED = "YAML line outside the accepted block-style forms"
RULE_COPY_FROM = "COPY --from: external image without an @sha256 digest"
RULE_IMAGE_ARG = "--from image substituted from an ARG"
RULE_SYNTAX = "# syntax= directive: frontend image without an @sha256 digest"
RULE_DOCKERFILE_FORM = "Dockerfile line outside the accepted forms"
RULE_CONTAINER = "container tool named on a line that is not in the reviewed CONTAINER_LINES"
RULE_USES_LOCAL = "uses: local action (its files are not read)"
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
    as a block-style entry is skipped here; read_lines() makes each such line of a
    workflow or Cloud Build config a violation."""
    entries: list[Entry] = []
    stack: list[tuple[int, str]] = []
    block: int | None = None
    owner = 0
    for number, raw in enumerate(text.split("\n"), start=1):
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


def read_lines(text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """(scanned, refused) lines of a workflow or Cloud Build config, each (line, text). Scanned: every line but the blank
    ones and the YAML comments. Refused: every line outside a block scalar that is not an accepted form, and every line
    anywhere with a control character. A value ends on its line: a line indented under one is refused."""
    scanned, refused = [], []
    block: int | None = None  # the column of the key whose block scalar is being read
    closed: int | None = None  # the column the next line may not be indented past: the last value's key or dash
    for number, raw in enumerate(text.split("\n"), start=1):
        content = raw.strip()
        odd = bool(ODD_CHARACTER.search(raw))
        if not content and not odd:
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if block is not None and indent > block:
            scanned.append((number, raw))
            if odd:
                refused.append((number, content))
            continue
        block = None
        if content.startswith("#") and not odd:
            continue
        scanned.append((number, raw))
        accepted = not odd and (closed is None or indent <= closed)
        owner, rest, dashed = indent, content, False
        while rest == "-" or rest.startswith("- "):
            owner, dashed = len(raw.rstrip()) - len(rest), True
            rest = rest[1:].lstrip(" ")
        key = PLAIN_KEY.match(rest)
        value = rest
        if key:
            owner = len(raw.rstrip()) - len(rest)
            value = (key["rest"] or "").strip()
            value = "" if value.startswith("#") else value
        elif not dashed:
            accepted = False
        closed = None
        if key and re.sub(r" +#.*$", "", value) in BLOCK_HEADERS:
            block = owner
        elif value:
            accepted = accepted and bool(VALUE.match(value))
            closed = owner
        if not accepted:
            refused.append((number, content))
    return scanned, refused


def _container_line(path: str, text: str) -> bool:
    """True when `text` is, in the file `path`, a line of the reviewed list."""
    return any(path == name and re.fullmatch("[0-9a-f]{64}".join(map(re.escape, line.split("<digest>"))), text)
               for name, line in CONTAINER_LINES)


def container_lines(path: str, text: str, checked: set[int]) -> list[tuple[int, str, bool]]:
    """(line, text, reviewed) for every scanned line that names a container tool, except the lines `checked` as
    references. Backslash-continued lines are one line; quotes and backslashes do not split a name."""
    joined: list[tuple[int, str]] = []
    continues = False
    for number, raw in read_lines(text)[0]:
        if number in checked:  # a reference line: checked on its own, and it continues nothing
            continues = False
            continue
        line = raw.strip()
        if continues:
            joined[-1] = (joined[-1][0], joined[-1][1][:-1] + line)
        else:
            joined.append((number, line))
        continues = line.endswith("\\")
    return [(number, line, _container_line(path, line)) for number, line in joined
            if CONTAINER_WORD.search(re.sub(r"[\"'\\]", "", line))]


def _form_violations(path: str, text: str, section: str, checked: set[int]) -> list[Violation]:
    """The lines of a workflow or Cloud Build config outside the accepted YAML forms or the reviewed container lines."""
    refused = read_lines(text)[1]
    numbers = {number for number, _line in refused}
    found = [Violation(path, number, section, line, RULE_UNPARSED) for number, line in refused]
    return found + [Violation(path, number, section, line, RULE_CONTAINER)
                    for number, line, reviewed in container_lines(path, text, checked) if not reviewed and number not in numbers]


def _container_pins(path: str, text: str, checked: set[int]) -> list[Pin]:
    return [Pin(path, number, "image", image) for number, line, reviewed in container_lines(path, text, checked) if reviewed
            for image in re.findall(r"\S+@sha256:[0-9a-f]{64}(?![0-9a-f])", line)]


def _workflow_references(text: str):
    """(entry, job or "workflow", "uses", "image" or "input") for every `uses:`, every job service or container image and
    every image key of an action's or reusable workflow's inputs."""
    for entry in yaml_entries(text):
        section = entry.parents[1] if len(entry.parents) > 1 and entry.parents[0] == "jobs" else "workflow"
        if entry.key == "uses":
            yield entry, section, "uses"
        elif entry.parents[:1] == ("jobs",) and (
            (entry.key == "image" and ("services" in entry.parents[2:] or "container" in entry.parents[2:]))
            or (entry.key == "container" and len(entry.parents) == 2 and entry.value and entry.value[0] not in "{[")
        ):
            yield entry, section, "image"
        elif "with" in entry.parents and "image" in entry.key.lower():
            yield entry, section, "input"


def _input_images(text: str):
    """(line, job or "workflow", line text, image) for every `image=<image>` text in the value of an input (`with:`)."""
    blocks: dict[int, list[tuple[int, str]]] = {}
    for entry in yaml_entries(text, blocks):
        if "with" in entry.parents:
            section = entry.parents[1] if len(entry.parents) > 1 and entry.parents[0] == "jobs" else "workflow"
            for number, line in [(entry.line, entry.value), *blocks.get(entry.line, [])]:
                for match in INPUT_IMAGE.finditer(line):
                    yield number, section, line.strip(), match["image"].strip("\"'")


def check_workflow(path: str, text: str) -> list[Violation]:
    checked = {entry.line for entry, _section, _kind in _workflow_references(text)}
    found = _form_violations(path, text, "workflow", checked)
    found += [Violation(path, number, section, line, RULE_INPUT_IMAGE)
              for number, section, line, image in _input_images(text) if not PINNED_IMAGE.match(image)]
    for entry, section, kind in _workflow_references(text):
        value = entry.value
        if kind == "input":
            if not PINNED_IMAGE.match(value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_INPUT_IMAGE))
        elif kind == "image":
            if not DIGEST.search(value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_SERVICE_IMAGE))
        elif value.startswith("./"):
            if not LOCAL_WORKFLOW.match(value):
                found.append(Violation(path, entry.line, section, entry.text, RULE_USES_LOCAL))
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
        if (kind == "image" and DIGEST.search(value)) or (kind == "input" and PINNED_IMAGE.match(value)):
            found.append(Pin(path, entry.line, "image", value))
        elif kind == "uses" and value.startswith("docker://") and DIGEST.search(value):
            found.append(Pin(path, entry.line, "image", value[len("docker://"):]))
        elif kind == "uses" and SHA_PIN.match(value) and entry.comment and VERSION_COMMENT.match(entry.comment):
            found.append(Pin(path, entry.line, "action", value, VERSION_COMMENT.match(entry.comment).group(0)))
    found += [Pin(path, number, "image", image) for number, _section, _line, image in _input_images(text) if PINNED_IMAGE.match(image)]
    found += _container_pins(path, text, {entry.line for entry, _section, _kind in _workflow_references(text)})
    return sorted(found, key=lambda pin: pin.line)


def _dockerfile_lines(text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """(instructions, refused), each (line, text): the instructions with their continued lines joined as the builder joins
    them (the backslash and the line end go, nothing is added), and what is outside the accepted forms."""
    instructions, refused = [], []
    pending, start = None, 0
    for number, raw in enumerate(text.split("\n"), start=1):
        skipped = not raw.strip() or raw.lstrip().startswith("#")
        ended = raw.rstrip()
        if ODD_CHARACTER.search(raw) or (skipped and pending is not None) or ended.endswith("\\\\") or (
                ended != raw and ended.endswith("\\")):
            refused.append((number, raw.strip()))
        if skipped:  # inside a continuation: refused above; the instruction is still read to its end
            continue
        if pending is None:
            pending, start = "", number
        pending += raw
        if pending.endswith("\\"):
            pending = pending[:-1]
            continue
        instructions.append((start, pending.rstrip()))
        pending = None
    if pending is not None:
        refused.append((start, pending.strip()))
    return instructions, refused


def _dockerfile_images(text: str):
    """(line, section, text, image, kind, rule) for every image a Dockerfile names: the `# syntax=` parser directive
    (section "directive"), every FROM (section: its stage alias or "stage N") and every COPY --from= (section "stage N" of
    the stage it is in), and for every line outside the accepted forms (kind "form"). kind is "arg" for an ARG-substituted
    image, "stage" for scratch or an earlier stage alias, else "base"; rule is the violation an unpinned one breaks."""
    for number, raw in enumerate(text.split("\n"), start=1):  # the comments before the first instruction
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            break
        directive = SYNTAX_DIRECTIVE.match(stripped)
        if directive:
            yield number, "directive", stripped, directive["image"], "base", RULE_SYNTAX
        elif DIRECTIVE.match(stripped):
            yield number, "directive", stripped, "", "form", RULE_DOCKERFILE_FORM
    instructions, refused = _dockerfile_lines(text)
    for number, line in refused:
        yield number, "document", line, "", "form", RULE_DOCKERFILE_FORM
    aliases: set[str] = set()
    current: str | None = None  # the open stage's alias, usable from the next stage on
    stage = 0
    for number, line in instructions:
        section = f"stage {stage}"
        instruction, _, rest = line.partition(" ")
        from_line = FROM_LINE.match(line)
        if instruction not in DOCKERFILE_INSTRUCTIONS or "<<" in line or "--mount" in line.lower() or (
                (instruction == "FROM") != bool(from_line)) or (instruction == "RUN" and rest.lstrip().startswith("--")):
            yield number, section, line.strip(), "", "form", RULE_DOCKERFILE_FORM
        elif from_line:
            stage += 1
            if current:
                aliases.add(current)
            image, current = from_line["image"], from_line["alias"]
            if "$" in image:
                kind, rule = "arg", RULE_FROM_ARG
            elif image == "scratch" or image in aliases:
                kind, rule = "stage", None
            else:
                kind, rule = "base", RULE_FROM
            yield number, current or f"stage {stage}", line, image, kind, rule
        elif instruction == "COPY":
            for word in (word for word in rest.split() if word.startswith("--")):
                option = COPY_OPTION.match(word)
                image = option["image"] if option else None
                if not option:
                    yield number, section, line, "", "form", RULE_DOCKERFILE_FORM
                elif image and "$" in image:
                    yield number, section, line, image, "arg", RULE_IMAGE_ARG
                elif image:
                    yield number, section, line, image, "stage" if image in aliases else "base", RULE_COPY_FROM


def check_dockerfile(path: str, text: str) -> list[Violation]:
    found = []
    for number, section, line, image, kind, rule in _dockerfile_images(text):
        if kind in ("arg", "form") or (kind == "base" and not DIGEST.search(image)):
            found.append(Violation(path, number, section, line, rule))
    return found


def dockerfile_pins(path: str, text: str) -> list[Pin]:
    return [Pin(path, number, "image", image) for number, _section, _line, image, kind, _rule in _dockerfile_images(text)
            if kind == "base" and DIGEST.search(image)]


def _step_arguments_accepted(step: dict[str, str], arguments: list[str]) -> bool:
    """True when a Cloud Build step's keys and arguments are one of the two accepted forms."""
    repository = split_image(step.get("name", ""))[0]
    if repository == SCRIPT_STEP_IMAGE:
        return set(step) <= {"id", "name", "args"} and len(arguments) == 2 and arguments[0] == "-c"
    if repository != BUILD_STEP_IMAGE or not set(step) <= {"id", "name", "dir", "args"} or len(arguments) < 6:
        return False
    build, file_option, file, tag_option, tag, *rest = arguments
    pairs, context = rest[:-1], rest[-1]
    directory = step.get("dir", "")
    return ((build, file_option, tag_option, context) == ("build", "-f", "-t", ".")
            and (f"{directory}/{file}" if directory else file) in DOCKERFILES and bool(STEP_TAG.match(tag))
            and len(pairs) % 2 == 0 and all(option == "--build-arg" for option in pairs[::2])
            and all("=" in pair and pair.split("=", 1)[0] in BUILD_ARGUMENTS for pair in pairs[1::2]))


def _step_violations(path: str, text: str) -> list[Violation]:
    """The steps of a Cloud Build config outside the accepted forms, and a config without exactly one `steps:` list."""
    found: list[Violation] = []
    lines = text.split("\n")

    def refuse(number: int) -> None:
        found.append(Violation(path, number, "steps", lines[number - 1].strip(), RULE_STEP_FORM))

    steps: list[tuple[int, dict[str, str], list[str]]] = []  # (first line, keys, arguments)
    lists, inside, in_arguments = 0, False, False
    for number, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "-")):
            inside, in_arguments = line == "steps:", False
            lists += inside
            continue
        if not inside:
            continue
        key, argument = STEP_KEY.match(line), STEP_ARGUMENT.match(line)
        if key and key["first"].strip():
            steps.append((number, {}, []))
        if key and steps:
            name, value = key["key"], _split_comment(key["rest"] or "")[0]
            in_arguments = name == "args" and not value
            if name in steps[-1][1] or (bool(value) == (name == "args")) or value.startswith(("|", ">", "[")):
                refuse(number)
            steps[-1][1][name] = _unquote(value)
        elif argument and in_arguments:
            value = _split_comment(argument["rest"])[0]
            if value.startswith(("|", ">", "[", "- ")) or value == "-" or PLAIN_KEY.match(value):
                refuse(number)
            steps[-1][2].append(_unquote(value))
        else:
            refuse(number)
    for number, step, arguments in steps:
        if not _step_arguments_accepted(step, arguments):
            refuse(number)
    if lists != 1 or not (steps or found):
        refuse(1)
    return sorted(found, key=lambda violation: violation.line)


def check_infra_yaml(path: str, text: str) -> list[Violation]:
    found = []
    cloud_build = path.startswith(CLOUD_BUILD_DIRECTORY + "/")
    if cloud_build:
        steps = {entry.line for entry in yaml_entries(text) if entry.key == "name" and entry.parents == ("steps",)}
        found += _form_violations(path, text, "steps", steps)
        reported = {violation.line for violation in found}
        found += [violation for violation in _step_violations(path, text) if violation.line not in reported]
    for entry in yaml_entries(text):
        if cloud_build and entry.key == "name" and entry.parents == ("steps",):
            if not DIGEST.search(entry.value):
                found.append(Violation(path, entry.line, "steps", entry.text, RULE_STEP_IMAGE))
            if entry.value.endswith(":latest"):
                found.append(Violation(path, entry.line, "steps", entry.text, RULE_LATEST))
        elif entry.key == "image" and entry.value.endswith(":latest"):
            found.append(Violation(path, entry.line, entry.parents[0] if entry.parents else "document", entry.text, RULE_LATEST))
    flagged = {violation.line for violation in found if violation.rule == RULE_LATEST}
    for number, raw in enumerate(text.split("\n"), start=1):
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


def _not_read(root: Path) -> list[Violation]:
    """The files of the two directories whose files run that the check does not read, by name (none is opened): a workflow
    with a name never opened, and in infra/cloudbuild/ also any file that is not .yaml or .yml."""
    found = []
    workflows, cloud_build = root / WORKFLOW_DIRECTORY, root / CLOUD_BUILD_DIRECTORY
    read = {*_files(workflows, ("*.yml", "*.yaml"), recursive=False), *_files(cloud_build, ("*.yaml", "*.yml"), recursive=True)}
    for path in _entries(workflows, recursive=False):
        if path not in read and path.suffix.lower() in (".yml", ".yaml"):
            found.append(path)
    found += [path for path in _entries(cloud_build, recursive=True) if path not in read]
    return [Violation(path.relative_to(root).as_posix(), 0, "", "", RULE_NOT_READ) for path in found]


def _entries(directory: Path, recursive: bool) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in (directory.rglob("*") if recursive else directory.iterdir()) if not path.is_dir())


def violations(root: Path, dockerfiles: tuple[str, ...] = DOCKERFILES) -> list[Violation]:
    """Every floating reference in the checked file set under `root`, before exemptions."""
    found: list[Violation] = _not_read(root)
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
    for path in _files(root / CLOUD_BUILD_DIRECTORY, ("*.yaml", "*.yml"), recursive=True):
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
