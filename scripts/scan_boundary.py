"""Boundary scans for the public/private corpus planes (plan Phase 2 task 2.8, AC-2-7; Phase 2 spec 2.9, 3.13).

Run: python scripts/scan_boundary.py --repo --docker-context apps/api/Dockerfile:. \\
         --docker-context apps/frontend/Dockerfile:apps/frontend [--image-tar PATH] [--release-zip PATH]
         [--fingerprints PATH] [--require-passage-scan] [--require-ac-2-7] [--report PATH]

Targets:
- --repo: the tracked tree (git ls-files; --working-tree adds untracked files that are not ignored);
- --docker-context DOCKERFILE:CONTEXT: a filesystem walk of CONTEXT filtered by CONTEXT's own .dockerignore,
  with Docker semantics (patterns relative to the context, matching a path or any parent; "!" lines refused).
  It is a proxy for the image: it shows what the build can copy, not what the image holds;
- --image-tar PATH: a built image's filesystem, from `docker save` (every layer, so a file a later layer deletes
  still counts, because the image still ships it) or a flat `docker export` tar;
- --release-zip PATH: a release bundle: its namelist, and each member's bytes for the media sniff and the PD-121
  content rules (a member with a secret-like or key-file name is never opened).
Each target is scanned for private-plane paths and licensed volumes (configuration package `boundary`); image
contexts, images and zips also fail on a secret-like name (never opened).

Media category (Phase 11 slice 11-D, PD-119; AC-11-5 "Image holds no MP4 or DOCX", E15). Build contexts, images and
release zips fail on:
- media_paths: a member named .mp4, .docx, .pdf, .mov, .webm or .m4a (any case; a name that is only the suffix, such as
  ".docx", too), counted by its own name whatever its type (a regular file, a symlink or a hardlink); in a release zip
  also a member named as an archive (ARCHIVE_EXTENSIONS);
- media_content: a regular member whose first bytes (SNIFF_BYTES) are an MP4 (an ISO BMFF `ftyp` box at offset 4 whose
  major brand is not an image brand: avif, avis, heic, heix, mif1, msf1), a QuickTime movie (a top-level moov, mdat,
  wide, free, skip or pnot atom after a size whose first byte is 0), a Matroska or WebM file (the EBML magic), an AVI
  (RIFF ... AVI), a PDF (`%PDF-` at the start of a line of the first bytes, after spaces; a UTF-8 byte-order mark
  allowed) or a legacy Office file (an OLE2 compound document, as a .doc, .xls or .ppt is), whatever its name or size, so
  a renamed video or a staged object `media/sha256/<hex>` with no suffix still fails; in a release zip also a member
  whose first bytes are an archive's (zip, gzip, bzip2, xz, zstd, 7z, rar, lz4, tar, ar as in a .deb, compress (.Z),
  lzip, cab, rpm or a cpio: an ASCII one, or a binary one whose first name ends in a NUL where its header says, a first
  name of up to 485 bytes, so that its NUL is inside the first SNIFF_BYTES), so a renamed DOCX fails there.
Inside an image only, THIRD_PARTY_MEDIA allows a library's own file by its exact full in-image path AND its sha256 (each
with its reason); a match is reported under allowed_third_party_media and does not fail. --repo is exempt: the
repository tracks the course media on purpose (Git LFS videos and the DOCX sources), so the category would fail every
checkout; the report says "not applied" for it. Limits (stated): a renamed DOCX inside an image or a build context (a
zip like any other there), an archive inside an image file, an MP4 whose major brand is rewritten to an image brand, a
`%PDF-` that does not start a line of the first SNIFF_BYTES, a binary cpio in a release zip whose first name is longer
than 485 bytes (its NUL is past the first SNIFF_BYTES), and a file named .mkv, .avi or .doc whose bytes are not media
(they are no media names; Matroska, AVI and OLE2 bytes are sniffed) are not seen. A docker-save layer's whiteout marker
(an empty regular file named .wh.<name>) is skipped; any other
member named .wh.*, and every member of a flat export tar, is scanned. Member names are read with their leading ./ and /
removed and then normalised (`blobs/../manifest.json` is `manifest.json`), so a re-tarred docker-save archive (`tar -C
dir -cf x.tar .`) is read by its manifest.json; a name that normalises outside the archive root, and two outer members
with one normalised name, are exit 2. An image tar in
the OCI layout only (index.json or oci-layout and no manifest.json) is refused with exit 2 instead of being read as a
flat filesystem, and so is a manifest.json that is not a non-empty list of objects with a Layers list or that names no
layer. A member with a secret-like name is never opened by any rule, and an input that cannot be read (a missing layer,
an encrypted member, a corrupt deflate, LZMA, bzip2 or Zstandard member, an image tar or layer whose reading stops at a
member header it cannot parse before its end-of-archive blocks or the end of its data, one compressed with gzip that is
damaged or cut short anywhere, its checksum included, or one with any other compression) is exit 2.

Release content scans (Phase 11 slice 11-D, PD-121): every --release-zip member up to MAX_SCAN_BYTES (a larger one is
the finding "unscanned_large_member") is decoded (UTF-8; UTF-16 by its byte-order mark; with none, UTF-16LE when, in its
first 4096 bytes, at least half of the bytes at odd offsets and at most a tenth of those at even offsets are zero, and
UTF-16BE when the same holds with odd and even swapped) and read line by line for:
- secrets: private-key blocks; token formats (GitHub, AWS, Google API, Anthropic, Slack with xoxe- and xapp-); a
  literal assigned to a secret name that is 24 or more characters at 4.0 or more bits per character or holds 32 or
  more hex characters. Every name on a line is tested (a run of letters, digits, "_" and "-"), so a name that is not
  a secret's never hides a later one (`--set-env-vars=API_KEY="..."`, `$env:API_KEY = "..."`, `a = API_KEY = "..."`).
  A secret name's last segment (split at "_", "-", a lower-to-upper camelCase boundary and the end of a capital run,
  as in API|Key; a bare name is one segment) is key, token or secret in any case, alone or run together after api,
  auth, access, client, session, refresh, bearer, signing, private, secret or master (`apikey`, `AUTHTOKEN`), or the
  name holds "password". The assignment is `=`, `:=` or `:` (a JSON or YAML key), typed (`name: str = ...`,
  `api_key: str="..."`, `const NAME:string = ...`, a TypeScript `name?: string = ...`, a Go `var name string = ...`
  or a `name string = ...` line) or a subscript (`env["NAME"] = ...`); `==`, `!=`, `<=` and `>=` are no assignment, and
  a type annotation is up to 60 letters, digits, spaces, `_.|?*` and bracket pairs (`[...]`, `<...>` or `(...)`, three
  deep) before its `=`, after an optional `&` or `&&` and Rust lifetime (`&str`, `&&[u8]`, `&'static str`,
  `&'static[u8]`), and may start with a bracket
  pair (`&[u8]`, `[string, string]`); inside a bracket pair `,`, `&`, `'` and `;` are type text too (`Dict[str, Any]`,
  `Record<string, string>`, `[&str; 2]`), a `#`, `!`, `/` or a quote ends it, and so does a `;` or a `,` outside
  brackets, so a comment or a later clause is never read as one; a type nested deeper is read in the flat form: from a
  letter, `_`, `[` or `<` (`[[[[string]]]]`, `&[[[[u8]]]]`), up to 60 letters, digits, spaces and `_.|?*[]<>`. A quoted
  literal may carry a string prefix (b, r, u, f) or backticks; an interpolation inside it (`{...}` or `${...}`, an
  f-string's or a template's) is an expression, so only the text outside it counts. In a configuration member
  (CONFIG_SUFFIXES and Dockerfiles) an unquoted value counts too: it runs to the next whitespace, quote or `,` (a
  `--set-env-vars` or `--set-secrets` list separates its items with `,`), or, when it starts with a `${...}` that holds
  no `{`, `}`, whitespace, quote or backtick, to that substitution's `}` first, so it may hold `=` and
  `:` (in an INI, CFG or CONF member a `;` ends it too, as INI and supervisord lists separate items), and one that
  starts with `$` is a substitution, of which only a `${NAME:-default}`, `${NAME-default}`, `${NAME:=default}` or
  `${NAME=default}` default counts (it may hold `,` and `;`, never `{`, `}`, whitespace, a quote or a backtick); a name
  inside an unquoted value already read is read for a quoted literal only (its text is part of that value). A Dockerfile
  `ENV NAME value` counts too (the value to its end, `=` and padding kept). In code an unquoted value is an expression,
  never a literal. A Secret Manager resource name (`projects/<project>/secrets/<name>`, with an optional `:<version>` or
  `/versions/<version>`, the version a number or `latest`) is a reference, never a value, quoted or not.
  url_credentials: the password of a URL's userinfo (`scheme://user:password@host`, not a `docker://` image reference)
  under the same thresholds. Each URL is read up to the next URL on the line, so a failover list's URLs are read one by
  one (a `scheme://` starts a URL after a character that cannot be in a scheme, and after a URL-encoded list separator,
  `%2C`, `%3B` or `%7C`); a
  `scheme://` right after a URL's user part belongs to that URL (as a password that starts with `//`) only when the user
  part holds no `,`, `;`, `|`, `#`, `?` or `/` and the URL is no `docker://` reference, so the item after a list
  separator, and every `scheme://` after a `docker://` reference, is a URL of its own. The user part runs to the first
  `:` or `/`, or to an `@` directly before a `[` (`user@[::1]`, an IPv6 host), and may hold any other `@`
  (`user@server:password@host`); an authority that starts with `[` (an IPv6 host) has no user part. The password is read
  both as SQLAlchemy reads a database URL (from that `:` to the first `@` after it, so it may hold `/`, `?` and `#`;
  none when the user part is a host name, one holding a `.` or `localhost`, followed by a port of 1 to 5 digits and a
  `/`, `?` or `#`, unless a `://` comes before that `@`) and as the URL standard does (to the userinfo's last `@`,
  below, so it may hold `@`). key_file: a member named as a key file (KEY_FILE_NAMES; never opened) or
  whose first bytes are a DER private key or PKCS#12 store (an ASN.1 sequence opening with a version integer) or a
  Java keystore;
- personal data: e-mail addresses outside the reserved names (example.com, example.net, example.org and their
  subdomains, and the .example, .test, .invalid, .localhost and .local top-level names: RFC 2606 and RFC 6761) and the
  two addresses ALLOWED_ADDRESS_SHA256 pins by digest, an IDN (xn--) top-level name included, never one that starts
  inside a URL's userinfo, which runs to the last `@` before the first `/`, `?` or `#` and ends before a `,`, `;` or `|`
  outside its SQLAlchemy password (a port before one, a host name and port as above, and a `docker://` reference have
  no password), so an address in a URL's path or query, or in a list field after it, counts; international phone
  numbers (+ and 8 to 15 digits,
  with spaces, hyphens, dots or brackets between them); one with a dot is a phone number only when its first group has
  1 to 3 digits, it has two or more separators, every later group has 1 to 8 digits and, when its first separator is a
  dot, every separator is a dot, so a signed decimal such as +1.2345678, an ISO 6709 coordinate (+40.6894-074.0447)
  and a dotted number with a longer first group are none; both rules also over each member's name (line null).
Limits (stated): a value written on another line than its name (the Kubernetes `- name: X_SECRET` then `value: ...`
form) is not seen; a literal or URL password below the thresholds passes; a run-together name other than those above
(`dbkey`, `mytoken`) and an all-capital one with no separator before its last word (`MYAPIKEY`) are not secret names; in
a configuration member an unquoted value holding `,` (in an INI, CFG or CONF member also `;`) is read up to it, outside
a `${...}` that starts it; a type annotation nested more than three deep that holds a `,`, `&`, `'`, `;`, `(` or `)`
(`Dict[str, List[List[List[str]]]]`) is not read as one, so its literal is not read; in a configuration member a
substitution default that holds a `{`, `}`, whitespace, a quote or a backtick (`${A:-${B:-...}}`, `${A:-...${B}}`,
`${A:-... x}`) is not read; a single
`=` comparison (`[ "$API_TOKEN" = "..." ]`, `test`, SQL `WHERE api_key = '...'`) is read as an assignment, so its
literal counts as one (it is in the file either way); a URL password that holds `://` after its start
(`user:ab+cd://...@host`) starts a new URL at the scheme-shaped text before that `://`, so it is not read (one that
starts with `//` is read whole); a `scheme://` is read from the start of the run of letters, digits, `+`, `.` and `-`
before its `://`, so when that run starts with a digit, `+`, `.` or `-` (`.../+redis://`, `img:3.21+mysql://`,
`/9redis://`, `%2Fredis://`) it is no URL of its own (after a URL-encoded list separator it is one), since those are
scheme characters (`git+ssh`), so its password is read only as part of the URL before it, if any; after a user part that
is a host name (one holding a `.`, or `localhost`), a URL password of 1 to 5 digits and then `/`, `?` or `#`
(`user.name:1234/...@host`) is read as a port, so it is not read unless a `://` comes before its `@`; a URL password
holding an `@` and, after it, a `,`, `;` or `|` (`user:ab@cd,ef@host`) is read only to the last `@` before that field
break; a BOM-less UTF-16 member is decoded as UTF-8, or as UTF-16 in the other byte order, when, in its first 4096
bytes, fewer than half of the bytes at its high-byte offsets (odd ones for UTF-16LE, even ones for UTF-16BE) are zero,
or more than a tenth of those at its other offsets are, so its text is not read; an encrypted DER key has a
certificate's shape and is caught by its name only; personal names are not machine-detected.
FIXTURE_FINDINGS allows a known synthetic line by (path, rule, line sha256, reason); an entry whose file is in the
bundle without that line is a finding. In GENERATED_DIGEST_FILES only, an exact 64-character lowercase hex value is a
sha256 digest. Findings report path, line and rule (secret_findings, personal_data_findings), never the value. The
content rules apply to release bundles only.

Passage scanning needs the salted
fingerprint file from the private plane (--fingerprints); public CI has none, so the report says passage scanning
was not run and never claims it passed. For each target, passage_counts partitions all listed occurrences
into scanned, skipped by sensitive name, excluded by binary signature and not read by reason. With fingerprints
any unread entry fails. Positions are one-based across targets and within each target. For an image, the tar
does not establish the registry digest. Never use its path or byte hash as an image digest. The CLI emits no
file contents and redacts sensitive names in its saved report.

The report's "ac_2_7" block says what the run evidences. AC-2-7 ("Scans find zero private-plane paths or licensed
passages") with task 2.8 ("licensed-passage scans of images and releases") is "met" only when the path and the
passage scans both ran and passed over at least one built image and one release bundle; otherwise it is
"partial" (nothing found, but a half is missing) or "fail". --require-passage-scan makes a passage scan that did
not run a failure, and --require-ac-2-7 makes anything short of "met" a failure (the Phase 2 exit-gate run).
Exit 1 when anything is found or a requirement is not met, 2 on a usage error or an input that cannot be read (one
line on stderr, never a traceback), 0 otherwise.
"""

from __future__ import annotations

import argparse
import bisect
from collections import Counter
from fnmatch import fnmatch
from functools import cache
import hashlib
import hmac
import io
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
import tarfile
import unicodedata
import zipfile
import zlib

try:  # Python 3.14: zipfile reads a ZIP_ZSTANDARD member through compression.zstd
    from compression.zstd import ZstdError
except ImportError:  # an older zipfile cannot read such a member at all (NotImplementedError, a RuntimeError)
    ZstdError = None

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
for path in (REPO_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.core.config_package import BoundaryPolicy, get_config_package  # noqa: E402
from app.core.data_planes import glob_match, is_licensed_volume_path, is_private_plane_path, is_secret_like_name  # noqa: E402

REPORT_NAME = "qcai-boundary-scan"
FINGERPRINT_FORMAT = "qcai-licensed-fingerprints/1"
DEFAULT_CONTEXTS = ("apps/api/Dockerfile:.", "apps/frontend/Dockerfile:apps/frontend")
TEXT_EXTENSIONS = {
    ".py", ".md", ".txt", ".json", ".jsonl", ".csv", ".ts", ".tsx", ".js", ".mjs", ".html", ".css", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".sql", ".xml", ".svg",
}
MAX_SCAN_BYTES = 20 * 1024 * 1024
WORDS = re.compile(r"[^\W_]+")
NOT_RUN_REASON = "no licensed-passage fingerprint file was supplied; passage scanning was not run"

# Phase 11 (media): slice 11-D, PD-119. Stricter than design E15, which names .mov, .webm and .m4a for images and
# releases only; the repository target is exempt (see the module docstring).
MEDIA_EXTENSIONS = frozenset({".mp4", ".docx", ".pdf", ".mov", ".webm", ".m4a"})
ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tgz", ".gz", ".7z", ".xz", ".bz2", ".zst", ".tbz2", ".tbz", ".txz", ".tzst",
                      ".lz4", ".lzma", ".rar", ".jar", ".war", ".whl", ".egg", ".cpio", ".deb", ".z", ".lz", ".cab", ".rpm")
IMAGE_BRANDS = frozenset({b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1"})
QUICKTIME_ATOMS = frozenset({b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"})
# Archive magic, release zips only (an image legitimately holds compressed files): (offset, bytes).
ARCHIVE_MAGIC = ((0, b"PK\x03\x04"), (0, b"PK\x05\x06"), (0, b"\x1f\x8b"), (0, b"\xfd7zXZ\x00"), (0, b"\x28\xb5\x2f\xfd"),
                 (0, b"7z\xbc\xaf\x27\x1c"), (0, b"Rar!\x1a\x07"), (0, b"\x04\x22\x4d\x18"), (257, b"ustar"),
                 (0, b"!<arch>\n"), (0, b"\x1f\x9d"), (0, b"LZIP"), (0, b"MSCF"), (0, b"\xed\xab\xee\xdb"))
BZIP2_MAGIC = re.compile(rb"BZh[1-9]1AY&SY")
CPIO_ASCII_MAGIC = re.compile(rb"07070[127][0-9A-Fa-f]{6}")  # newc, crc and odc cpio headers
CPIO_BINARY_MAGIC = (b"\xc7\x71", b"\x71\xc7")  # an old binary cpio header: octal 070707 in either byte order
PDF_HEADER = re.compile(rb"(?:^|[\r\n])[ \t\f]*%PDF-")  # at the start of a line of the first bytes
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # a compound document: a legacy .doc, .xls or .ppt
SNIFF_BYTES = 512
REPO_MEDIA_NOT_APPLIED = ("not applied: the repository tracks the course media on purpose (Git LFS videos and the DOCX "
                          "sources); build contexts, images and release bundles are checked (PD-119)")
# Third-party package files that are media by name, allowed in an image only at this exact full in-image path with
# these bytes (SC-11D-21, confirmed by the lead). A blanket site-packages exemption would hide a planted file, so both
# match; the path is the API image's (apps/api/Dockerfile: FROM python:3.13-slim, pip into the system site-packages).
THIRD_PARTY_MEDIA = (
    {
        "path": "usr/local/lib/python3.13/site-packages/docx/templates/default.docx",
        "sha256": "2094b5bddffe9cf973d61fe03388413804f034160718494a65db7e98da40d35d",
        "reason": "the empty document template that the locked python-docx==1.2.0 package ships "
                  "(apps/api/requirements.lock); a library file, not course media (SC-11D-21)",
    },
)


class DockerIgnoreError(ValueError):
    """A .dockerignore this scanner cannot apply safely (a "!" re-include)."""


def policy() -> BoundaryPolicy:
    return get_config_package(Settings()).boundary


# --- .dockerignore and the build context ---


def dockerignore_patterns(path: Path) -> list[str]:
    if not path.exists():
        return []
    patterns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!"):
            raise DockerIgnoreError(f"{path}: '!' re-includes are refused (the boundary scan cannot prove them safe)")
        cleaned = PurePosixPath(line.lstrip("/")).as_posix().rstrip("/")
        if cleaned and cleaned != ".":
            patterns.append(cleaned)
    return patterns


def docker_ignored(rel: str, patterns: list[str]) -> bool:
    parts = rel.split("/")
    prefixes = ["/".join(parts[: index + 1]) for index in range(len(parts))]
    return any(glob_match(prefix, pattern) for pattern in patterns for prefix in prefixes)


def walk_context(context: Path, patterns: list[str]) -> list[str]:
    """Files Docker would send: every file under context not matched (or under a directory matched) by a pattern."""
    files: list[str] = []
    for current, directories, names in os.walk(context):
        rel_dir = Path(current).relative_to(context).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        directories[:] = sorted(d for d in directories if not docker_ignored(f"{rel_dir}/{d}".lstrip("/"), patterns))
        for name in sorted(names):
            rel = f"{rel_dir}/{name}".lstrip("/")
            if not docker_ignored(rel, patterns):
                files.append(rel)
    return files


def dockerfile_sources(dockerfile: Path) -> list[str]:
    """COPY/ADD sources taken from the build context (multi-stage --from= copies are skipped)."""
    sources: list[str] = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith(("COPY ", "ADD ")):
            continue
        tokens = stripped.split()[1:]
        if any(token.startswith("--from=") for token in tokens):
            continue
        arguments = [token for token in tokens if not token.startswith("--")]
        sources.extend("." if source in {".", "./"} else (source[2:] if source.startswith("./") else source) for source in arguments[:-1])
    return sources


def image_source_files(files: list[str], sources: list[str]) -> list[str]:
    selected = []
    for rel in files:
        for source in sources:
            if source == "." or rel == source or rel.startswith(source.rstrip("/") + "/") or glob_match(rel, source):
                selected.append(rel)
                break
    return selected


# --- path checks ---


def check_paths(paths: list[str], root: Path, boundary: BoundaryPolicy) -> dict[str, list[str]]:
    private, licensed, secret = [], [], []
    for rel in paths:
        absolute = root / rel
        if is_private_plane_path(absolute, root, boundary):
            private.append(rel)
        if is_licensed_volume_path(absolute, root, boundary):
            licensed.append(rel)
        if is_secret_like_name(rel, boundary):
            secret.append(rel)
    return {"private_plane_paths": private, "licensed_volume_paths": licensed, "secret_like_paths": secret}


# --- the media category (Phase 11 slice 11-D, PD-119) ---


def is_media_name(rel: str, archives: bool = False) -> bool:
    """A media file by its own name (any case); with archives, also an archive (a release zip's nested bundle)."""
    name = PurePosixPath(rel.replace("\\", "/")).name.lower()
    return name.endswith(tuple(MEDIA_EXTENSIONS)) or (archives and name.endswith(ARCHIVE_EXTENSIONS))


def media_kind(head: bytes | None) -> str | None:
    """'mp4', 'mov', 'webm', 'avi', 'pdf' or 'ole2' when the first bytes say so, whatever the name; None otherwise (an
    image-brand ftyp is no video)."""
    if not head:
        return None
    text = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
    if PDF_HEADER.search(text):
        return "pdf"
    if head.startswith(OLE2_MAGIC):
        return "ole2"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] in (b"AVI ", b"AVIX"):
        return "avi"
    if len(head) >= 8 and head[4:8] == b"ftyp" and head[8:12] not in IMAGE_BRANDS:
        return "mp4"
    if len(head) >= 8 and head[0] == 0 and head[4:8] in QUICKTIME_ATOMS:
        return "mov"
    return None


def is_archive_content(head: bytes | None) -> bool:
    """True when the first bytes are an archive's (ARCHIVE_MAGIC, bzip2, an ASCII or a binary cpio): a release zip's
    nested bundle, renamed or not."""
    return bool(head) and (any(head[offset:offset + len(magic)] == magic for offset, magic in ARCHIVE_MAGIC)
                           or BZIP2_MAGIC.match(head) is not None or CPIO_ASCII_MAGIC.match(head) is not None
                           or _is_binary_cpio(head))


def _is_binary_cpio(head: bytes) -> bool:
    """An old binary cpio header: CPIO_BINARY_MAGIC, then a first name whose size (bytes 20-21, in the magic's byte
    order) ends it with a NUL inside the first bytes, right after the 26-byte header, so a first name of up to
    SNIFF_BYTES - 27 bytes (485) is seen; text that starts with the same two bytes is none."""
    if len(head) < 28 or head[:2] not in CPIO_BINARY_MAGIC:
        return False
    namesize = int.from_bytes(head[20:22], "little" if head[:2] == CPIO_BINARY_MAGIC[0] else "big")
    return 1 <= namesize <= len(head) - 26 and head[26 + namesize - 1] == 0


def third_party_media(rel: str, sha256: str | None) -> dict | None:
    """The THIRD_PARTY_MEDIA entry this image member is, by its exact full in-image path and sha256; else None."""
    for entry in THIRD_PARTY_MEDIA:
        if rel == entry["path"] and sha256 == entry["sha256"]:
            return entry
    return None


class _MediaFindings:
    """Media findings of one scan: names, content kinds and allowed third-party files, each path reported once."""

    def __init__(self, archives: bool = False) -> None:
        self.archives = archives
        self.paths: set[str] = set()
        self.content: dict[str, str] = {}
        self.allowed: dict[str, int] = {}

    def member(self, rel: str, head: bytes | None, allowed: bool = False) -> None:
        if allowed:
            self.allowed[rel] = self.allowed.get(rel, 0) + 1
            return
        if is_media_name(rel, self.archives):
            self.paths.add(rel)
        kind = media_kind(head) or ("archive" if self.archives and is_archive_content(head) else None)
        if kind:
            self.content[rel] = kind

    def report(self, images: bool = False) -> dict:
        block = {
            "media_category": "applied",
            "media_paths": sorted(self.paths),
            "media_content": [{"path": rel, "kind": self.content[rel]} for rel in sorted(self.content)],
        }
        if images:
            block["allowed_third_party_media"] = [{"path": rel, "count": self.allowed[rel]} for rel in sorted(self.allowed)]
        return block


# --- release content scans (Phase 11 slice 11-D, PD-121) ---

PRIVATE_KEY_BLOCK = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
TOKEN_FORMATS = (
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("slack_token", re.compile(r"\bx(?:ox[abprse]|app)-[A-Za-z0-9\-]{10,}")),
)
# Every name on a line is tested: a name is one run of letters, digits, "_" and "-" (the runs do not overlap, so a long
# line is read in linear time), and a name that is not a secret's never hides a later one. After a secret name,
# SECRET_ASSIGNMENT_TAIL reads an optional TypeScript `?`, a closing quote or subscript bracket, then `=`, `:=` or `:`,
# or a type annotation (`:`, an optional `&` or `&&` and Rust lifetime, type-shaped text of up to 60 letters, digits,
# spaces, `_.|?*` and bracket pairs three deep, which may start it and inside which `,`, `&`, `'` and `;` are type text
# too, or, deeper, the flat form, from a letter, `_`, `[` or `<`, of up to 60 letters, digits, spaces and `_.|?*[]<>`,
# then `=`), and a quoted literal, with
# an optional string prefix or backticks (group 1). `==`, `!=`, `<=` and `>=` are no assignment, and a `#`, `!`, `/`,
# a quote, or a `;` or `,` outside brackets (a comment or another clause) ends a type annotation; a single `=`
# comparison (shell `[ ... = ... ]` or `test`, SQL `WHERE`) is read as an assignment (a stated limit). In a
# configuration member, where no quoted literal follows, SECRET_UNQUOTED_TAIL reads an unquoted value after `=`, `:=` or
# `:`: everything to the next whitespace, quote or `,` (after a leading `${...}` holding no `{`, `}`,
# whitespace, quote or backtick, which runs to its `}`), so it may hold
# `=` and `:` (in an INI, CFG or CONF member
# SECRET_UNQUOTED_LIST_TAIL, where `;` ends it too: INI and supervisord lists). GO_TYPED_TAIL reads a Go declaration
# with a type and no colon (`var NAME TYPE = ...`, or `NAME TYPE = ...` at the start of a line, a `var (...)` block's
# form). Entropy alone misses hex keys (hex tops out at 4.0 bits per character), hence the second rule.
NAME_RUN = re.compile(r"[A-Za-z0-9_\-]+")
_QUOTED = r"[bBrRuUfF]{0,2}[\"'`]([^\"'`\s]+)[\"'`]"
_AFTER_NAME = r"\??(?:[\"'`]\s*\]|[\"'`]|\s*\])?\s*"
_ASSIGN = r"(?::=|=(?!=)|:)\s*"
_TYPE_INNER = r"[A-Za-z0-9_.|?*,&'; ]"
_TYPE_PAIR = r"[\[<(]" + _TYPE_INNER + r"{0,60}[\]>)]"
_TYPE_PAIR_2 = r"[\[<(](?:" + _TYPE_INNER + r"|" + _TYPE_PAIR + r"){0,60}[\]>)]"
_TYPE_BRACKETS = r"[\[<(](?:" + _TYPE_INNER + r"|" + _TYPE_PAIR_2 + r"){0,60}[\]>)]"
_TYPE_FLAT = r"[A-Za-z_\[<][A-Za-z0-9_.\[\]|<>?* ]{0,60}"
_ANNOTATION = (r":\s*&{0,2}(?:'[A-Za-z_][A-Za-z0-9_]*(?:\s+|(?=[\[<(])))?(?:(?:[A-Za-z_]|" + _TYPE_BRACKETS
               + r")(?:[A-Za-z0-9_.|?* ]|" + _TYPE_BRACKETS + r"){0,60}|" + _TYPE_FLAT + r")(?<![<>])=\s*")
SECRET_ASSIGNMENT_TAIL = re.compile(_AFTER_NAME + r"(?:" + _ANNOTATION + r"|" + _ASSIGN + r")" + _QUOTED)
_SUBSTITUTION = r"\$\{[^{}\s\"'`]*\}"
SECRET_UNQUOTED_TAIL = re.compile(_AFTER_NAME + _ASSIGN + r"(" + _SUBSTITUTION + r"[^\s\"'`,]*|[^\s\"'`,]+)")
SECRET_UNQUOTED_LIST_TAIL = re.compile(_AFTER_NAME + _ASSIGN + r"(" + _SUBSTITUTION + r"[^\s\"'`,;]*|[^\s\"'`,;]+)")
GO_TYPED_TAIL = re.compile(r"\s+[A-Za-z_*\[\]][A-Za-z0-9_.*\[\]]{0,60}\s*=(?!=)\s*" + _QUOTED)
# A substitution is no literal, but the default it names is: `${NAME:-default}`, `${NAME-default}`, `${NAME:=default}`
# or `${NAME=default}` (group 1), a default holding no `{` or `}`; one holding those, whitespace, a quote or a
# backtick is a stated limit.
SHELL_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?[-=]([^{}]+)\}")
GO_DECLARATION = re.compile(r"(?<![A-Za-z0-9_\-])(?:var|const)\s+$")
SECRET_NAME = re.compile(
    r"(?:^|[_\-]|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]))"
    r"(?i:(?:api|auth|access|client|session|refresh|bearer|signing|private|secret|master)?(?:key|token|secret))$"
    r"|(?i:password)")
# A Secret Manager resource name (projects/<project>/secrets/<name>, with an optional `:<version>` or
# `/versions/<version>`): a reference to a secret, never its value.
SECRET_REFERENCE = re.compile(r"projects/[a-z0-9][a-z0-9.:\-]*/secrets/[A-Za-z0-9_\-]+"
                              r"(?:/versions/(?:[0-9]+|latest)|:(?:[0-9]+|latest))?")
DOCKERFILE_ENV = re.compile(r"^\s*(?i:ENV)\s+([A-Za-z0-9_]+)\s+[\"']?([^\s\"']+)[\"']?\s*$")
# Configuration members, where a value needs no quotes: YAML, INI, TOML, CFG and CONF files, Java properties, shell
# scripts and Dockerfiles. In every one a `,` ends an unquoted value (a `--set-env-vars` list); in LIST_SUFFIXES
# members a `;` does too (INI and supervisord lists).
CONFIG_SUFFIXES = (".yaml", ".yml", ".ini", ".toml", ".cfg", ".conf", ".properties", ".sh", ".bash")
LIST_SUFFIXES = (".ini", ".cfg", ".conf")
# A scheme starts a URL after a character that cannot be in a scheme, or after a URL-encoded list separator
# (`%2C`, `%3B` or `%7C`, either case).
URL_SCHEME = re.compile(r"(?:(?<![A-Za-z0-9+.\-])|(?<=%2[Cc])|(?<=%3[Bb])|(?<=%7[Cc]))([A-Za-z][A-Za-z0-9+.\-]*)://")
URL_USER = re.compile(r"(?=\[)|(?:[^:/\s\"'`@]|@(?!\[))*")
URL_TO_AT = re.compile(r"[^@\s\"'`]*")
URL_AUTHORITY = re.compile(r"[^/?#\s\"'`]*")
URL_LIST_BREAK = re.compile(r"[,;|#?/]")
URL_FIELD_BREAK = re.compile(r"[,;|]")
URL_HOST_PORT = re.compile(r"(?:[A-Za-z0-9\-]*\.[A-Za-z0-9.\-]*|localhost):[0-9]{1,5}[/?#]")
URL_PORT_FIELD = re.compile(r"[0-9]+[,;|]")
KEY_FILE_NAMES = ("*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*", "id_dsa*", "id_ecdsa*",
                  "id_ed25519*")
JAVA_KEYSTORE_MAGIC = (b"\xfe\xed\xfe\xed", b"\xce\xce\xce\xce")
HEX_RUN = re.compile(r"[0-9a-fA-F]{32,}")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# P-6 tuning (recorded in the 11-D build): generated files whose every 64-character lowercase hex value is a SHA-256
# digest by construction. In these files only, such a literal is not a hex_assignment; any other hex literal in them,
# and every other rule, still applies.
GENERATED_DIGEST_FILES = {
    "apps/api/tests/data/phase8_shared_baseline_v1.json":
        "the Phase 8 shared test baseline: declaration names mapped to the sha256 of each declaration's source "
        "(scripts/refresh_test_baseline.py)",
    "evaluation/fixtures/recorded_responses_synthetic_v1.jsonl":
        "the synthetic recorded-response fixture: each request_key is the sha256 of a synthetic request",
}
ENTROPY_MIN_LENGTH = 24
ENTROPY_MIN_BITS = 4.0
EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
# RFC 2606 and RFC 6761 names only, never widened (PD-121): the three second-level names and their subdomains, and the
# reserved top-level names.
RESERVED_DOMAINS = frozenset({"example.com", "example.net", "example.org"})
RESERVED_LAST_LABELS = frozenset({"example", "test", "invalid", "localhost", "local"})
PHONE = re.compile(r"(?<![\w+])\+\d(?:[ .()\-]{0,2}\d){7,14}(?![\d])")
PHONE_SEPARATORS = re.compile(r"[ .()\-]+")
PERSONAL_RULES = ("email_address", "phone_number")
SECRET_RULES = frozenset({"private_key_block", *(rule for rule, _ in TOKEN_FORMATS), "high_entropy_assignment",
                          "hex_assignment", "url_credentials", "key_file", "unscanned_large_member"})
# Real addresses a release may hold, by the sha256 of the lowercased address only (fence 4: no address in code, and
# nothing is read from site.ts at scan time, so editing that file widens nothing).
ALLOWED_ADDRESS_SHA256 = {
    "c75f384637ebb47bd159090edea6bf27c032e8d5828113de10ae018b11e6571f":
        "the site's public contact address (apps/frontend/src/lib/site.ts CONTACT_EMAIL and README.md)",
    "cd29c5ac348a026a3ec5286890908fffb5bf6ab77f20672171be323a70c95026":
        "the AI vendor's no-reply commit-attribution address (the Co-Authored-By lines of the phase specs)",
}
# Known synthetic fixtures a release may hold: (path, rule, sha256 of the line with trailing whitespace removed,
# reason). An entry whose path is in the bundle but whose line no longer gives that finding fails as stale.
FIXTURE_FINDINGS: tuple[dict, ...] = (
    {"path": "apps/api/tests/test_tutor_warmup.py", "rule": "high_entropy_assignment",
     "line_sha256": "68d07275b0d8b22ae3dedd1574e30c63877e5e5e0901984448748400b59b1867",
     "reason": "a synthetic fake key in a test, never a real credential"},
    {"path": "apps/api/tests/test_gateway_adapters.py", "rule": "high_entropy_assignment",
     "line_sha256": "999e3f55ed909ff6354c8b1946d1935c39b15287e79cc2b378b12930ae02db5d",
     "reason": "a synthetic fake key in a test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "high_entropy_assignment",
     "line_sha256": "68d07275b0d8b22ae3dedd1574e30c63877e5e5e0901984448748400b59b1867",
     "reason": "a synthetic fake key in a test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "phone_number",
     "line_sha256": "9e32d4cf76181ec34bb3e94a56c719649acc80774003b42f266056a629611582",
     "reason": "a synthetic phone number in the tutor redaction test"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "anthropic_key",
     "line_sha256": "86a14ac1bd9732b11091b9531a1727ba8709a09eab1f2a6500b675a3efce29e7",
     "reason": "a synthetic token-format sample in the tutor redaction test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "github_token",
     "line_sha256": "6242af8a84f64f16809122b69524af839ef36a2f5fa30d26014c5e3b7ba6f44b",
     "reason": "a synthetic token-format sample in the tutor redaction test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "github_token",
     "line_sha256": "5a5e81f5c117ba01b14f7cf608b0630bd3632a2eb38f89885e89b9bff1d4c85c",
     "reason": "a synthetic token-format sample in the tutor redaction test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "aws_access_key",
     "line_sha256": "d596c1d36d0109bb47775c7c59bc46bae67af58bfa4aa3e06a8147edbf9ac626",
     "reason": "a synthetic token-format sample in the tutor redaction test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "slack_token",
     "line_sha256": "bfe58e791eb915fcf5eb7bfb0f573050bd492f18086c2c63b9438f52d24cb601",
     "reason": "a synthetic token-format sample in the tutor redaction test, never a real credential"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "phone_number",
     "line_sha256": "6d5c5fbc2e077d88dd348abfd406fcfe3f159c98b2f7d56c452b17c601a052ae",
     "reason": "a synthetic phone number in the tutor redaction test"},
    {"path": "apps/api/tests/test_claude_tutor.py", "rule": "phone_number",
     "line_sha256": "7ca83ac30e4ce82240363a7efb14811c430c459364cf024cff06f84df9a09ae5",
     "reason": "a synthetic phone number in the tutor redaction test"},
    {"path": "apps/api/tests/test_python_sources.py", "rule": "email_address",
     "line_sha256": "228b3a56781910dffa261904b85ca52a7826b88d75d10e5dcd860e2748b4a4ba",
     "reason": "an escaped newline before a pytest decorator inside a test string, not an address"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "6a4b2855fba40fd79d9f5433ab7a5925d616c5c824bbcd68388b06f2f74bca8b",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "2b4fa151e4fe976472c2937508041d75d22c6583ff0bc377403cdbb04fddd1bf",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "198df2fa7b9f0c3eb5cb97c7241e57c4d63d0b39d6f51e2ab720d806beb39a58",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "57fed42c2bd21b0298a63735a94e117f4ca0ba07c90dca5314a23ed741420523",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "4572f80030fdcafbbce395e91e5bf8b54dc6a5e4bc27e3f3e58faaaffa5267f7",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "02d268217a2d16088377e76ccbeb993d67bbf31d261d699c9457e2451dab0931",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "a1409e50c77eae1230e501fb6bb031a1c4387d953b9bbc8385a33eb617c5dd8e",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "e7f6a4feb89b18a65dca51e0718366b94d5f90dfad1ccf22fd5a6f06f95719bf",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "ddef479aeeebb345e30cd9969e792c86ae339bb949bc2325562a9baf5da79334",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "75e677cfd52d9153ad03b00aa62ffd8ac1422c0e52e92482552509cc1c5d0501",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "3be28d2d0ddab79d83c316a7668124369e64b7d046ab43ffa46ab2c185330c98",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "4f8836e2ff04652d428ad360d28da979a6bdc3413014ee5f8186c8e396d9ea2a",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "605dd00ff0519833067a4e37e81ff591fff8e39031b1fa0f8aafd30c80e08050",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "852bce47cfba571819d50819f107ae3bc7e122a98afde8c46b8b9816dd7bed7c",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "0637d2ce808c802c5fbc16ec5128149dc36cec3fae6108f7157610ad7ddd4655",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "apps/frontend/src/lib/audit-user-fixtures.ts", "rule": "phone_number",
     "line_sha256": "d756fcfac1c5736458296b700d09d87af4f03830bda911ff7d245081fe808914",
     "reason": "a fictional audit persona's phone number (the personas documented on /audit-fixtures)"},
    {"path": "docs/architecture/phase5-implementation-spec.md", "rule": "high_entropy_assignment",
     "line_sha256": "1da337b3f4806b866abe99f4353cd56f9b21c1436871d5c8333c4c9a710d65fb",
     "reason": "the Phase 5 spec quoting the configuration package's refused_within_token regular expression"},
    {"path": "apps/api/tests/data/config_package_history/v4.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/tests/data/config_package_history/v5.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/tests/data/config_package_history/v6.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/tests/data/config_package_history/v7.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/tests/data/config_package_history/v8.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/app/config_package/v9.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/app/config_package/v10.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/app/config_package/v11.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/app/config_package/v12.json", "rule": "high_entropy_assignment",
     "line_sha256": "1202b90b58b722218f20e8194ff05bfc44847d64b1094227d19e6d538416fa85",
     "reason": "a configuration-package regular expression (refused_within_token), not a secret"},
    {"path": "apps/api/tests/test_corpus_catalogue.py", "rule": "high_entropy_assignment",
     "line_sha256": "061e8da55b2d28a3ccbd3b02f6ea5e58a0013bc1f3c4d99efc9426c28a40399b",
     "reason": "a synthetic signing secret of a test, named SECRET or KEY (a bare secret name), never a real credential"},
    {"path": "apps/api/tests/test_gateway_adapters.py", "rule": "high_entropy_assignment",
     "line_sha256": "5cd0f661d1830f51b8d39a63b7e0d23d7f024ddc4b475024224b6c4b16941c83",
     "reason": "a synthetic signing secret of a test, named SECRET or KEY (a bare secret name), never a real credential"},
    {"path": "apps/api/tests/test_phase11_ready.py", "rule": "high_entropy_assignment",
     "line_sha256": "9a55f7434214eb0eab2c165bd4af46d57a8928f06ba8f1b46a455e90ad314f18",
     "reason": "a synthetic signing secret of a test, named SECRET or KEY (a bare secret name), never a real credential"},
    {"path": "apps/api/tests/test_structured_logging.py", "rule": "high_entropy_assignment",
     "line_sha256": "d084ca713dd95357d9c133d965fec30df5b6f8daad6d6a6de2d74fedd7392fb7",
     "reason": "a synthetic signing secret of a test, named SECRET or KEY (a bare secret name), never a real credential"},
    {"path": "apps/api/tests/test_video_serving.py", "rule": "high_entropy_assignment",
     "line_sha256": "a9783f85bf478ac69d3f046d3f982fffae35573a474a65036bb59c9eab500c3f",
     "reason": "a synthetic signing secret of a test, named SECRET or KEY (a bare secret name), never a real credential"},
    {"path": "apps/frontend/tests/server-log.integration.test.ts", "rule": "high_entropy_assignment",
     "line_sha256": "39a26da08443aaa4d110ee9cc115ffd1316e593c7e3288c64382f0e49c852556",
     "reason": "a synthetic signing secret of a test, named SECRET or KEY (a bare secret name), never a real credential"},
    {"path": "apps/api/tests/test_cs595_increment.py", "rule": "email_address",
     "line_sha256": "5d0f0a16f29e25782328e7a8958f693025c7478294f7d34091427b2fd434c0a0",
     "reason": "a synthetic learner address of a test at example.edu, which is no RFC 2606 name, never a real person's (two identical lines)"},
    {"path": "apps/api/tests/test_gateway_policy.py", "rule": "email_address",
     "line_sha256": "9392e2b759197442066faa8bf4a5890c51bebf9e15b1d7baf59944125d61d361",
     "reason": "a synthetic learner address of a test at example.edu, which is no RFC 2606 name, never a real person's"},
    {"path": "apps/api/tests/test_phase5_acceptance.py", "rule": "email_address",
     "line_sha256": "0c29a869f2e0ae9fc1906b55353cf49257d06d109218c07ff586876417424fe0",
     "reason": "a synthetic learner address of a test at example.edu, which is no RFC 2606 name, never a real person's"},
)


def shannon_bits(text: str) -> float:
    """Bits per character of the text's own character counts, in time linear in its length."""
    import math

    return -sum(count / len(text) * math.log2(count / len(text)) for count in Counter(text).values()) if text else 0.0


def _email_allowed(address: str, domain: str) -> bool:
    domain = domain.lower()
    if domain.split(".")[-1] in RESERVED_LAST_LABELS or any(domain == name or domain.endswith("." + name)
                                                             for name in RESERVED_DOMAINS):
        return True
    return hashlib.sha256(address.lower().encode("utf-8")).hexdigest() in ALLOWED_ADDRESS_SHA256


def is_config_member(name: str) -> bool:
    """A configuration member, where an unquoted value is a literal: CONFIG_SUFFIXES and Dockerfiles."""
    base = PurePosixPath(name.replace("\\", "/")).name.lower()
    return base.endswith(CONFIG_SUFFIXES) or base == "dockerfile" or base.startswith("dockerfile.") or base.endswith(".dockerfile")


def is_list_member(name: str) -> bool:
    """An INI, CFG or CONF member (LIST_SUFFIXES), where `;` also ends an unquoted value (INI and supervisord lists; `,`
    ends one in every configuration member)."""
    return PurePosixPath(name.replace("\\", "/")).name.lower().endswith(LIST_SUFFIXES)


def is_key_file_name(name: str) -> bool:
    """A key-like name (any case). In release ZIPs it is never opened and is always a finding."""
    base = PurePosixPath(name.replace("\\", "/")).name.lower()
    return any(fnmatch(base, pattern) for pattern in KEY_FILE_NAMES)


def is_key_file_content(head: bytes) -> bool:
    """A Java keystore, or a DER private key or PKCS#12 store: an ASN.1 sequence whose first element is a version
    integer (02 01). A certificate opens with a nested sequence and is not one."""
    if head.startswith(JAVA_KEYSTORE_MAGIC):
        return True
    if len(head) < 4 or head[0] != 0x30:
        return False
    start = {0x81: 3, 0x82: 4, 0x83: 5}.get(head[1], 2 if head[1] < 0x80 else None)
    return start is not None and head[start:start + 2] == b"\x02\x01"


def decode_member(data: bytes) -> str:
    """A member's text: UTF-16 by its byte-order mark; else UTF-16LE when, in the first 4096 bytes, at least half of the
    bytes at odd offsets and at most a tenth of those at even offsets are zero (for an even number of bytes: at least
    half of the code units are at most U+00FF and at most a tenth have a zero low byte; with an odd number the last byte
    counts among the even offsets), and UTF-16BE when the same holds with odd and even swapped; else UTF-8 (a UTF-8 mark
    dropped)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    sample = data[:4096]
    if len(sample) >= 4:
        even, odd = sample[0::2], sample[1::2]
        if odd.count(0) >= 0.5 * len(odd) and even.count(0) <= 0.1 * len(even):
            return data.decode("utf-16-le", errors="replace")
        if even.count(0) >= 0.5 * len(even) and odd.count(0) <= 0.1 * len(odd):
            return data.decode("utf-16-be", errors="replace")
    return data.decode("utf-8", errors="replace")


INTERPOLATION = re.compile(r"\$?\{[^{}\n]*\}")


def _secret_rule(literal: str) -> str | None:
    if HEX_RUN.search(literal):
        return "hex_assignment"
    if len(literal) >= ENTROPY_MIN_LENGTH and shannon_bits(literal) >= ENTROPY_MIN_BITS:
        return "high_entropy_assignment"
    return None


def _assignment_literals(line: str, config: bool, lists: bool = False) -> list[str]:
    """The literal of each secret assignment on one line; every name is tested (SECRET_ASSIGNMENT_TAIL, GO_TYPED_TAIL,
    and in a configuration member SECRET_UNQUOTED_TAIL, or SECRET_UNQUOTED_LIST_TAIL with lists). A name inside an
    unquoted value already read is tested for a quoted literal only, so each run of the line is read a bounded number
    of times."""
    literals = []
    indent = len(line) - len(line.lstrip())
    unquoted = SECRET_UNQUOTED_LIST_TAIL if lists else SECRET_UNQUOTED_TAIL
    read_to = 0
    for name in NAME_RUN.finditer(line):
        if not SECRET_NAME.search(name.group(0)):
            continue
        match = SECRET_ASSIGNMENT_TAIL.match(line, name.end())
        if match is None and (name.start() == indent
                              or GO_DECLARATION.search(line, max(0, name.start() - 16), name.start())):
            match = GO_TYPED_TAIL.match(line, name.end())
        if match is not None:
            literals.append(match.group(1))
        elif config and name.start() >= read_to:
            match = unquoted.match(line, name.end())
            if match is not None:
                read_to = match.end()
                value = match.group(1)
                if not value.startswith("$"):
                    literals.append(value)
                elif default := SHELL_DEFAULT.match(value):  # a substitution: only its default is a literal
                    literals.append(default.group(1))
    return literals


def _url_userinfo(line: str) -> list[tuple[str, int, int, list[str]]]:
    """(scheme, start, end, passwords) of each URL userinfo on one line, in order. Each URL is read up to the next one
    on the line (a failover list's next URL is read on its own), so each run of the line is read a bounded number of
    times; a scheme whose `://` directly follows a URL's user part is part of that URL (its password starts with `//`),
    not another URL, unless the user part holds a `,`, `;`, `|`, `#`, `?` or `/` (URL_LIST_BREAK: a list item) or the
    URL is a `docker://` reference, which never has a password of that kind. The user part runs to the first `:` or `/`,
    or to an `@` directly before a `[` (an IPv6 host), and may hold any other `@`; an authority that starts with `[`
    has none. After a `:`, the password is read as
    SQLAlchemy reads a database URL (to the first `@` after the `:`, so `/`, `?` and `#` may be in it), except after a
    host name and port followed by `/`, `?` or `#` (URL_HOST_PORT) with no `://` before that `@`. The userinfo (start
    to end, where no address is read) runs to the last `@` before the first `/`, `?` or `#`, and ends before a `,`, `;`
    or `|` (URL_FIELD_BREAK: a list field) outside the SQLAlchemy password, of which a `docker://` reference and a port
    before a list field have none; the password is also read as the URL standard does, to the userinfo's last `@`, so
    `@` may be in it. A URL with no userinfo and no password is not listed."""
    found = []
    schemes: list[re.Match] = []
    user_end = -1
    for scheme in URL_SCHEME.finditer(line):
        if (scheme.end() - 3 != user_end or schemes[-1].group(1).lower() == "docker"
                or URL_LIST_BREAK.search(line, schemes[-1].end(), user_end)):
            schemes.append(scheme)
            user_end = URL_USER.match(line, scheme.end()).end()
    for index, scheme in enumerate(schemes):
        start = scheme.end()
        limit = schemes[index + 1].start() if index + 1 < len(schemes) else len(line)
        authority_end = URL_AUTHORITY.match(line, start, limit).end()
        end = line.rfind("@", start, authority_end) + 1 or start
        passwords = []
        password_end = start
        user_end = URL_USER.match(line, start, limit).end()
        colon = line[user_end:user_end + 1] == ":"
        if colon:  # SQLAlchemy's password, unless a host name and port come first and no `://` before its `@`
            first_at = URL_TO_AT.match(line, user_end + 1, limit).end()
            if line[first_at:first_at + 1] == "@" and not (URL_HOST_PORT.match(line, start, limit)
                                                           and line.find("://", user_end, first_at) < 0):
                passwords.append(line[user_end + 1:first_at])
                password_end = first_at
        if (password_end > start and scheme.group(1).lower() != "docker"
                and not URL_PORT_FIELD.match(line, user_end + 1)):
            field_break = (URL_FIELD_BREAK.search(line, start, min(user_end, end))
                           or URL_FIELD_BREAK.search(line, max(user_end, password_end), end))
        else:  # no password: a docker reference's tag, or a port before a list field
            field_break = URL_FIELD_BREAK.search(line, start, end)
        if field_break is not None:
            end = line.rfind("@", start, field_break.start()) + 1 or start
        if colon and end - 1 > user_end:  # the URL standard's password: to the userinfo's last `@`
            passwords.append(line[user_end + 1:end - 1])
        if end > start or passwords:
            found.append((scheme.group(1), start, end, passwords))
    return found


def _is_phone(candidate: str) -> bool:
    """A PHONE match is a phone number unless it holds a dot. One with a dot is a phone number only when its first group
    (the country code) has 1 to 3 digits, it has two or more separators, every later group has 1 to 8 digits, and, when
    its first separator is a dot, every separator is a dot: so a signed decimal (+1.2345678), an ISO 6709 coordinate
    (+40.6894-074.0447) and a dotted number with a longer first group (+2026.12.0512345) are none."""
    if "." not in candidate:
        return True
    separators = PHONE_SEPARATORS.findall(candidate[1:])
    groups = PHONE_SEPARATORS.split(candidate[1:])
    return (1 <= len(groups[0]) <= 3 and len(separators) >= 2 and all(1 <= len(group) <= 8 for group in groups[1:])
            and (separators[0] != "." or all(separator == "." for separator in separators)))


def line_findings(line: str, digest_file: bool = False, config: bool = False, lists: bool = False) -> list[str]:
    """The PD-121 rules one line breaks, by rule name; the matched value is never returned. config: the line is from a
    configuration member, where an unquoted value is a literal (to the next whitespace, quote or `,`, after a leading
    `${...}`); lists: from an
    INI, CFG or CONF member, where `;` also ends an unquoted value."""
    rules = []
    if PRIVATE_KEY_BLOCK.search(line):
        rules.append("private_key_block")
    rules += [rule for rule, pattern in TOKEN_FORMATS if pattern.search(line)]
    literals = _assignment_literals(line, config, lists)
    docker_env = DOCKERFILE_ENV.match(line) if config else None
    if docker_env and SECRET_NAME.search(docker_env.group(1)):
        literals.append(docker_env.group(2))
    for literal in literals:
        if (digest_file and SHA256_HEX.fullmatch(literal)) or SECRET_REFERENCE.fullmatch(literal):
            continue  # a generated digest, or a Secret Manager resource name (a reference, not a value)
        rule = _secret_rule(INTERPOLATION.sub("", literal))  # an f-string's or a template's {...} is an expression
        if rule:
            rules.append(rule)
    userinfo = _url_userinfo(line)
    for scheme, _, _, passwords in userinfo:
        if scheme.lower() != "docker" and any(_secret_rule(password) for password in passwords):
            rules.append("url_credentials")
    starts = [start for _, start, _, _ in userinfo]  # in order and disjoint, so one bisection finds the span
    for match in EMAIL.finditer(line):
        index = bisect.bisect_right(starts, match.start()) - 1
        if index >= 0 and match.start() < userinfo[index][2]:
            continue  # a URL's userinfo, never an address
        top = match.group(1).split(".")[-1]
        if (top.isalpha() and len(top) >= 2 or top.lower().startswith("xn--")) and not _email_allowed(match.group(0), match.group(1)):
            rules.append("email_address")
    if any(_is_phone(match.group(0)) for match in PHONE.finditer(line)):
        rules.append("phone_number")
    return list(dict.fromkeys(rules))


def content_findings(name: str, data: bytes) -> list[tuple[int, str, str]]:
    """(line number, rule, sha256 of the line) for each PD-121 finding in one member; values are never kept."""
    found = []
    digest_file = name in GENERATED_DIGEST_FILES
    config, lists = is_config_member(name), is_list_member(name)
    for number, line in enumerate(decode_member(data).splitlines(), start=1):
        for rule in line_findings(line, digest_file, config, lists):
            found.append((number, rule, hashlib.sha256(line.rstrip().encode("utf-8")).hexdigest()))
    return found


class _ContentFindings:
    """Release content findings of one bundle: secrets and personal data (path, line, rule), allowed fixtures, stale ones."""

    def __init__(self, boundary: BoundaryPolicy) -> None:
        self.boundary = boundary
        self.secret: list[dict] = []
        self.personal: list[dict] = []
        self.allowed: list[dict] = []
        self.skipped_secret_like = 0

    def member(self, name: str, size: int, read) -> None:
        self.personal += [{"path": name, "line": None, "rule": rule}
                          for rule in line_findings(name) if rule in PERSONAL_RULES]  # the member's own name
        if is_secret_like_name(name, self.boundary):
            self.skipped_secret_like += 1  # never opened; its path finding stays
            return
        if is_key_file_name(name):
            self.secret.append({"path": name, "line": None, "rule": "key_file"})  # never opened
            return
        if size > MAX_SCAN_BYTES:
            self.secret.append({"path": name, "line": None, "rule": "unscanned_large_member"})
            return
        data = read()
        if is_key_file_content(data[:16]):
            self.secret.append({"path": name, "line": None, "rule": "key_file"})
            return
        fixtures = [entry for entry in FIXTURE_FINDINGS if entry["path"] == name]
        matched: set[int] = set()
        for number, rule, line_hash in content_findings(name, data):
            index = next((index for index, entry in enumerate(fixtures)
                          if entry["rule"] == rule and entry["line_sha256"] == line_hash), None)
            if index is not None:
                matched.add(index)
                self.allowed.append({"path": name, "line": number, "rule": rule})
            else:
                (self.secret if rule in SECRET_RULES else self.personal).append({"path": name, "line": number, "rule": rule})
        for index, entry in enumerate(fixtures):
            if index not in matched:
                self.secret.append({"path": name, "line": None, "rule": "stale_fixture_finding:" + entry["rule"]})

    def report(self) -> dict:
        return {"content_scan": "applied", "secret_findings": self.secret, "personal_data_findings": self.personal,
                "allowed_fixture_findings": self.allowed, "content_skipped_secret_like": self.skipped_secret_like}


def _head_of_file(path: Path) -> bytes | None:
    if path.is_symlink() or not path.is_file():
        return None  # a link carries no content of its own, and a FIFO or device is never opened; the name is still checked
    try:
        with path.open("rb") as handle:
            return handle.read(SNIFF_BYTES)
    except OSError:
        return None


# --- fingerprints (salted shingles from the private plane) ---


def normalized_words(text: str) -> list[str]:
    return WORDS.findall(unicodedata.normalize("NFKC", text).casefold())


def fingerprint_shingles(text: str, salt: bytes, n: int) -> set[str]:
    words = normalized_words(text)
    return {
        hmac.new(salt, " ".join(words[index : index + n]).encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        for index in range(max(0, len(words) - n + 1))
    }


def load_fingerprints(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("format") != FINGERPRINT_FORMAT or payload.get("hash") != "hmac-sha256-trunc32":
        raise ValueError(f"{path}: not a {FINGERPRINT_FORMAT} file")
    return {
        "id": str(payload.get("fingerprint_set_id", "unknown")),
        "salt": bytes.fromhex(payload["salt_hex"]),
        "n": int(payload.get("shingle_words", 12)),
        "set": frozenset(payload["fingerprints"]),
    }


# DI-429. A suffix can identify a container that needs a reader, never grant a binary exemption.
_DOCUMENT_NAMES = (".pdf", ".doc", ".docm", ".xls", ".xlsx", ".xlsm", ".ppt", ".pptx", ".pptm", ".odt", ".ods",
                   ".odp", ".rtf", ".epub", ".pages", ".one", ".xps")
_DATABASE_NAMES = (".sqlite", ".sqlite3", ".db", ".db3", ".mdb", ".accdb")
_COMPRESSED_NAMES = ARCHIVE_EXTENSIONS + (".br", ".lzma", ".zlib", ".sz", ".zstd", ".bz", ".apk", ".a", ".npz")
_BINARY_HEADERS = (
    ("elf", b"\x7fELF"), ("png", b"\x89PNG\r\n\x1a\n"), ("jpeg", b"\xff\xd8\xff"),
    ("gif", b"GIF87a"), ("gif", b"GIF89a"), ("ico", b"\x00\x00\x01\x00"),
    ("woff", b"wOFF"), ("woff2", b"wOF2"), ("opentype", b"OTTO"), ("truetype", b"\x00\x01\x00\x00"),
    ("tzif", b"TZif"),
)
_TOO_LARGE = object()
_MAX_POSITIONS = 20


def _binary_rule(head: bytes) -> str | None:
    """Positive signatures only. Never use a generic 'contains NUL' exemption."""
    for rule, signature in _BINARY_HEADERS:
        if head.startswith(signature):
            return rule
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and head[8:12] in IMAGE_BRANDS:
        return "image_ftyp"
    if head.startswith(b"MZ") and len(head) >= 64:
        offset = int.from_bytes(head[60:64], "little")
        if offset >= 64 and head[offset:offset + 4] == b"PE\0\0":
            return "pe"
    # CPython 3.8 through 3.14. The remaining header includes the flags and timestamp or hash.
    if (len(head) >= 16 and head[2:4] == b"\r\n" and int.from_bytes(head[:2], "little") in
            (3413, 3425, 3439, 3495, 3531, 3571, 3627) and int.from_bytes(head[4:8], "little") in (0, 1, 3)):
        return "python_bytecode"
    return None


def _word_paragraphs(data: bytes) -> str | None:
    """Read the current and the previous version of the whole document, grouping text by nearest paragraph."""
    from docx.oxml import parse_xml

    readings, nested = ([], [], []), False
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_SCAN_BYTES:
            return None
        if not any(re.fullmatch(r"word/document\d*\.xml", name) for name in archive.namelist()):
            return None
        for info in archive.infolist():
            name = info.filename
            if (info.is_dir() or not name.startswith("word/") or name.startswith(("word/media/", "word/fonts/"))
                    or name.endswith(".rels")):
                continue
            if not name.endswith(".xml"):
                return None  # Embedded objects and alternative document payloads need their own readers.
            part = parse_xml(archive.read(info))
            if part.getroottree().docinfo.doctype:
                return None
            own = {paragraph: [] for paragraph in part.iter("{*}p")}
            for node in part.iter("{*}t", "{*}delText", "{*}tab", "{*}br", "{*}cr", "{*}ptab", "{*}noBreakHyphen"):
                owner = next(node.iterancestors("{*}p"), None)
                if owner is not None:
                    own[owner].append(node)
            for nodes in own.values():
                rows = [], [], []
                for node in nodes:
                    tag = node.tag.rsplit("}", 1)[-1]
                    text = (node.text or "") if tag in ("t", "delText") else " "
                    parents = {element.tag.rsplit("}", 1)[-1] for element in node.iterancestors()}
                    removed = tag == "delText" or bool(parents & {"del", "moveFrom"})
                    added = bool(parents & {"ins", "moveTo"})
                    nested = nested or (removed and added)
                    for row, keep in zip(rows, (not removed, not added, True)):
                        if keep:
                            row.append(text)
                for blocks, row in zip(readings, rows):
                    if (joined := "".join(row)).strip():
                        blocks.append(joined)
    versions = readings if nested else readings[:2]
    return "\n".join(dict.fromkeys("\n".join(blocks) for blocks in versions if blocks)) or None


def _text_of(name: str, data: bytes) -> str | None:
    if name.lower().endswith(".docx"):
        try:
            return _word_paragraphs(data)
        except Exception:
            return None
    # A replacement character could break a matching shingle. Decode strictly even for familiar suffixes.
    encoding = "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif len(data) >= 8 and len(data) % 2 == 0:
        sample = data[:4096]
        even, odd = sample[::2].count(0), sample[1::2].count(0)
        if odd >= len(sample) / 4 and even == 0:
            encoding = "utf-16-le"
        elif even >= len(sample) / 4 and odd == 0:
            encoding = "utf-16-be"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        return None
    return None if re.search(r"[\x00-\x08\x0e-\x1f\x7f]", text) else text


def _passage_input(name: str, read) -> tuple[str, str]:
    """One terminal classification. Only a scanned entry returns decoded text to the caller."""
    try:
        data = read()
    except UNREADABLE_INPUT:
        return "not_read", "unreadable"
    if data is None:
        return "not_read", "unreadable"
    if data is _TOO_LARGE or len(data) > MAX_SCAN_BYTES:
        return "not_read", "too_large"
    head = data[:SNIFF_BYTES]
    lower = name.lower()
    if (lower.endswith(_DATABASE_NAMES) or head.startswith(b"SQLite format 3\0")
            or head[4:19] in (b"Standard Jet DB", b"Standard ACE DB")):
        return "not_read", "database"
    if lower.endswith(_DOCUMENT_NAMES) or media_kind(head) in ("pdf", "ole2") or head.startswith(b"{\\rtf"):
        return "not_read", "unsupported_document"
    if lower.endswith(".docx"):
        text = _text_of(name, data)
        return ("scanned", text) if text is not None else ("not_read", "extraction_failed")
    if lower.endswith(_COMPRESSED_NAMES) or is_archive_content(head) or head.startswith((b"PK\x07\x08", b"BZh")):
        return "not_read", "archive"
    # Try text even under a binary name. Printable prefixes such as "OTTO" or "TZif" can start ordinary text.
    text = _text_of(name, data)
    if text is not None:
        return "scanned", text
    rule = _binary_rule(head)
    if rule and PurePosixPath(lower).suffix not in TEXT_EXTENSIONS:
        return ("not_read", "archive") if zipfile.is_zipfile(io.BytesIO(data)) else ("not_text", rule)
    return "not_read", "undecodable"


def _protected(name: str, boundary: BoundaryPolicy) -> bool:
    return is_secret_like_name(name, boundary) or is_key_file_name(name)


def _scan_passages(entries, fingerprints, boundary, *, target=1, prefix=""):
    hits, positions = [], []
    per_kind = Counter()
    scanned = skipped = 0
    binary, missed = Counter(), Counter()
    for position, (name, read) in enumerate(entries, 1):
        if _protected(name, boundary):
            skipped += 1
            name_kind = "secret_like" if is_secret_like_name(name, boundary) else "key_file"
            if per_kind[name_kind] < _MAX_POSITIONS:
                positions.append({"target": target, "position": position, "kind": name_kind})
                per_kind[name_kind] += 1
            continue
        if fingerprints is None:
            missed["not_run"] += 1
            continue
        # Use the same bounded bytes for both strict classification and any partial positive evidence.
        once = cache(read)
        kind, value = _passage_input(name, once)
        if kind == "not_text":
            binary[value] += 1
            continue
        if kind == "not_read":
            missed[value] += 1
            if value == "undecodable":
                value = once().decode("utf-8", errors="replace")
            elif value == "database" and name.lower().endswith((".mdb", ".accdb")):
                # A new database suffix must not hide a positive match on a plain text file.
                # Keep the database gap in all cases. Never extract runs from a database binary.
                text = _text_of(name, once())
                if text is None:
                    continue
                value = text
            else:
                continue
        else:
            scanned += 1
        count = len(fingerprint_shingles(value, fingerprints["salt"], fingerprints["n"]) & fingerprints["set"])
        if count >= boundary.passage_min_hits:
            hits.append({"path": prefix + name, "hits": count})
    counts = {"files_listed": len(entries), "files_scanned": scanned, "skipped_secret_like_files": skipped,
              "files_not_text": sum(binary.values()), "not_text_by_rule": dict(binary),
              "files_not_read": sum(missed.values()), "not_read_by_reason": dict(missed)}
    return hits, counts, positions


def passage_hits(entries: list[tuple[str, callable]], fingerprints: dict, boundary: BoundaryPolicy) -> tuple[list[dict], int, int]:
    """Compatibility projection. Use the report's passage counts for the completeness verdict."""
    hits, counts, _ = _scan_passages(entries, fingerprints, boundary)
    return hits, counts["files_scanned"], counts["skipped_secret_like_files"]


def _passage_summary(scans, fingerprints, boundary):
    totals = dict.fromkeys(("files_listed", "files_scanned", "skipped_secret_like_files", "files_not_text", "files_not_read"), 0)
    binary, missed = Counter(), Counter()
    findings, locations = [], []
    for index, (scan, entries) in enumerate(scans, 1):
        prefix = Path(scan["path"]).name + ":" if scan["target"] == "image" else ""
        hits, counts, positions = _scan_passages(entries, fingerprints, boundary, target=index, prefix=prefix)
        scan["passage_counts"] = counts
        for field in totals:
            totals[field] += counts[field]
        binary.update(counts["not_text_by_rule"])
        missed.update(counts["not_read_by_reason"])
        findings.extend({**hit, "target": scan["target"]} for hit in hits)
        locations.extend(positions)
    # Stable order inside each priority. A protected key-like name alone does not fail the path gate.
    locations.sort(key=lambda row: not (row["kind"] == "secret_like"
                                        and scans[row["target"] - 1][0]["fails_on_secret_like"]))
    locations = locations[:_MAX_POSITIONS]
    totals.update(not_text_by_rule=dict(binary), not_read_by_reason=dict(missed), secret_like_positions=locations,
                  secret_like_positions_omitted=totals["skipped_secret_like_files"] - len(locations))
    if fingerprints is None:
        return {"status": "not_run", "reason": NOT_RUN_REASON}, "not_run", totals
    passage = {"status": "run", "fingerprint_set_id": fingerprints["id"], "files_with_hits": findings, **totals}
    return passage, ("fail" if findings or totals["files_not_read"] else "pass"), totals


def _file_reader(path: Path):
    def read():
        if path.is_symlink() or not path.is_file():
            return None  # do not follow links or block on a device
        if path.stat().st_size > MAX_SCAN_BYTES:
            return _TOO_LARGE
        with path.open("rb") as stream:
            return stream.read(MAX_SCAN_BYTES + 1)

    return read


# --- targets ---


def git_files(root: Path, working_tree: bool) -> list[str]:
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout.decode("utf-8")
    files = [name for name in tracked.split("\0") if name]
    if working_tree:
        others = subprocess.run(["git", "ls-files", "-z", "--others", "--exclude-standard"], cwd=root, capture_output=True, check=True)
        files += [name for name in others.stdout.decode("utf-8").split("\0") if name]
    return sorted(set(files))


def scan_repository(root: Path, boundary: BoundaryPolicy, working_tree: bool = False) -> tuple[dict, list]:
    files = git_files(root, working_tree)
    found = check_paths(files, root, boundary)
    scan = {
        "target": "repository",
        "listing": "git ls-files" + (" plus untracked, not ignored" if working_tree else ""),
        "files": len(files),
        "private_plane_paths": found["private_plane_paths"],
        "licensed_volume_paths": found["licensed_volume_paths"],
        # Informational for the repository (templates such as .env.example are tracked on purpose) [R16].
        "secret_like_paths": found["secret_like_paths"],
        "fails_on_secret_like": False,
        "media_category": REPO_MEDIA_NOT_APPLIED,
    }
    return scan, [(name, _file_reader(root / name)) for name in files]


def scan_docker_context(root: Path, spec: str, boundary: BoundaryPolicy) -> tuple[dict, list]:
    dockerfile_text, _, context_text = spec.partition(":")
    dockerfile = (root / dockerfile_text).resolve()
    context = (root / (context_text or ".")).resolve()
    ignore_file = context / ".dockerignore"
    patterns = dockerignore_patterns(ignore_file)
    files = walk_context(context, patterns)
    found = check_paths(files, context, boundary)
    # Paths relative to the repository read better in the report; the checks above used the context root.
    prefix = context.relative_to(root).as_posix() if context != root else ""
    as_repo = (lambda rel: f"{prefix}/{rel}" if prefix else rel)
    sources = dockerfile_sources(dockerfile) if dockerfile.exists() else []
    media = _MediaFindings()
    for rel in files:
        media.member(as_repo(rel), None if is_secret_like_name(rel, boundary) else _head_of_file(context / rel))
    scan = {
        "target": "docker-context",
        "dockerfile": dockerfile_text,
        "context": context_text or ".",
        "ignore_file": (Path(context_text or ".") / ".dockerignore").as_posix() if ignore_file.exists() else None,
        "listing": "filesystem walk filtered by the context's .dockerignore",
        "files": len(files),
        "image_source_files": len(image_source_files(files, sources)),
        "private_plane_paths": [as_repo(rel) for rel in found["private_plane_paths"]],
        "licensed_volume_paths": [as_repo(rel) for rel in found["licensed_volume_paths"]],
        "secret_like_paths": [as_repo(rel) for rel in found["secret_like_paths"]],
        "fails_on_secret_like": True,
        **media.report(),
    }
    return scan, [(as_repo(rel), _file_reader(context / rel)) for rel in files]


def scan_release_zip(path: Path, boundary: BoundaryPolicy, opened: list) -> tuple[dict, list]:
    media = _MediaFindings(archives=True)
    content = _ContentFindings(boundary)
    bundle = zipfile.ZipFile(path)
    opened.append(bundle)
    infos = [info for info in bundle.infolist() if not info.is_dir()]
    names = [info.filename for info in infos]
    for info in infos:
        if _protected(info.filename, boundary):
            media.member(info.filename, None)  # never opened: the name checks still apply
            content.member(info.filename, info.file_size, lambda: b"")
            continue
        with bundle.open(info) as member:
            head = member.read(SNIFF_BYTES)
            media.member(info.filename, head)
            if info.file_size <= MAX_SCAN_BYTES:
                data = head + member.read()
                content.member(info.filename, info.file_size, lambda data=data: data)
            else:
                content.member(info.filename, info.file_size, lambda: b"")
    found = check_paths(names, Path("/zip-root"), boundary)

    def reader(info):
        # A lookup by name would read the last duplicate twice.
        def read():
            if info.file_size > MAX_SCAN_BYTES:
                return _TOO_LARGE
            return bundle.read(info)

        return read

    scan = {
        "target": "release-zip",
        "path": path.as_posix(),
        "entries": len(names),
        "private_plane_paths": found["private_plane_paths"],
        "licensed_volume_paths": found["licensed_volume_paths"],
        "secret_like_paths": found["secret_like_paths"],
        "fails_on_secret_like": True,
        **media.report(),
        **content.report(),
    }
    return scan, [(info.filename, reader(info)) for info in infos]


def _tar_mode(head: bytes) -> str:
    """The tarfile mode for a tar that starts with these two bytes: gzip or plain, the forms that CI scans. Any other
    compression is refused (tarfile.ReadError, exit 2), because Python drops a damaged later stream of a bzip2 or xz file
    without an error, and with it the files that it holds."""
    return "r:gz" if head == b"\x1f\x8b" else "r:"


class _ImageArchive:
    """A built image tar kept open while it is scanned; each layer is opened once, in order."""

    def __init__(self, path: Path) -> None:
        with path.open("rb") as raw:
            mode = _tar_mode(raw.read(2))
        self.outer = tarfile.open(path, mode)
        self._layer_name: str | None = None
        self._layer: tarfile.TarFile | None = None
        # Member names normalised (_image_path), so a re-tarred archive is read by its manifest; a name that leaves the
        # archive root, or two members with one normalised name, are refused (exit 2). The archive must be read to its
        # end (_check_read_to_end).
        self.members: dict[str, tarfile.TarInfo] = {}
        for member in self.outer.getmembers():
            name = _image_path(member.name)
            if name and name in self.members:
                raise ValueError(f"two image members have one normalised name: {name}")
            self.members[name] = member
        _check_read_to_end(self.outer, path.name)

    def member(self, name: str) -> tarfile.TarInfo:
        """The outer member of this name, both names normalised (_image_path); KeyError when there is none."""
        return self.members[_image_path(name)]

    def regular_layer(self, name: str, boundary: BoundaryPolicy) -> str:
        """Resolve aliases only in the outer tar. No filesystem path or link is followed."""
        seen = set()
        while True:
            name = _image_path(name)
            if name in seen or _protected(name, boundary):
                raise ValueError("cyclic or protected image layer")
            seen.add(name)
            member = self.member(name)
            if member.isfile():
                return name
            link = member.linkname.replace("\\", "/")
            if not link or posixpath.isabs(link) or re.match(r"^[A-Za-z]:", link):
                raise ValueError("invalid image layer link")
            if member.issym():
                name = posixpath.join(posixpath.dirname(name), link)
            elif member.islnk():
                name = link
            else:
                raise ValueError("image layer is not a regular file")

    def layer(self, name: str | None) -> tarfile.TarFile:
        if name is None:
            return self.outer
        if self._layer_name != name:
            if self._layer is not None:
                self._layer.close()
            stream = self.outer.extractfile(self.member(name))
            if stream is None:
                raise ValueError(f"image layer {name} is not a file")
            mode = _tar_mode(stream.read(2))
            stream.seek(0)
            self._layer = tarfile.open(fileobj=stream, mode=mode)
            self._layer_name = name
        return self._layer

    def close(self) -> None:
        if self._layer is not None:
            self._layer.close()
        self.outer.close()


def _image_layers(archive: _ImageArchive) -> list[str | None]:
    """The layer tars of a `docker save` archive (manifest.json "Layers"), or [None] for a flat filesystem tar.

    An archive in the OCI image layout only (index.json or oci-layout, no manifest.json) is refused: read as a flat
    filesystem it would show blobs, not the image's files (PD-119). A dual-layout archive is read by its manifest.json."""
    try:
        member = archive.member("manifest.json")
    except KeyError:
        if set(archive.members) & {"index.json", "oci-layout"}:
            raise ValueError("an OCI-only image layout (index.json or oci-layout without manifest.json) is refused; "
                             "scan a `docker save` archive or a `docker export` filesystem tar")
        return [None]
    if not member.isfile():
        raise ValueError("image manifest must be a regular file")
    stream = archive.outer.extractfile(member)
    manifest = json.loads(stream.read()) if stream is not None else None
    if not (isinstance(manifest, list) and manifest and all(isinstance(entry, dict) and isinstance(entry.get("Layers"), list)
                                                            for entry in manifest)):
        raise ValueError("manifest.json is not a `docker save` manifest (a non-empty list of objects with a Layers list)")
    layers = [layer for entry in manifest for layer in entry["Layers"]]
    if not layers or not all(isinstance(layer, str) and layer for layer in layers):
        raise ValueError("manifest.json names no layer, or a layer that is not a path")
    return list(dict.fromkeys(layers))


def _image_path(name: str) -> str:
    """A member name with its leading ./ and / removed, then normalised (posixpath.normpath: `a/../b` is `b`); "" for
    the archive root. A name that normalises outside the archive root is refused (ValueError, exit 2)."""
    cleaned = name.replace("\\", "/")
    while cleaned.startswith(("./", "/")):
        cleaned = cleaned[2:] if cleaned.startswith("./") else cleaned[1:]
    cleaned = posixpath.normpath(cleaned) if cleaned else "."
    if cleaned == ".." or cleaned.startswith("../"):
        raise ValueError(f"an image member name leaves the archive root: {name}")
    return "" if cleaned == "." else cleaned


def _check_read_to_end(archive: tarfile.TarFile, label: str) -> None:
    """tarfile ends a read silently at a member header it cannot parse after the first one, so a tar is refused
    (tarfile.ReadError, exit 2) unless the block where its read stopped is an end-of-archive (zero) block or the end of
    the data. The rest is read too: the checksum of a gzip tar is checked only at its end."""
    archive.fileobj.seek(archive.offset)
    if archive.fileobj.read(tarfile.BLOCKSIZE).strip(b"\0"):
        raise tarfile.ReadError(f"{label}: a member header at offset {archive.offset} cannot be read, so the tar was "
                                "not read to its end")
    while archive.fileobj.read(1024 * 1024):
        pass


def scan_image_tar(path: Path, boundary: BoundaryPolicy, opened: list) -> tuple[dict, list]:
    archive = _ImageArchive(path)
    opened.append(archive)
    layers = _image_layers(archive)
    files: list[str] = []
    entries: list = []
    media = _MediaFindings()
    physical = set()
    for layer in layers:
        if layer is not None:
            layer = archive.regular_layer(layer, boundary)
            if layer in physical:
                continue
            physical.add(layer)
        layer_tar = archive.layer(layer)
        for member in layer_tar:
            name = _image_path(member.name)
            if not name:
                continue
            if layer is not None and PurePosixPath(name).name.startswith(".wh.") and member.isfile() and member.size == 0:
                continue  # a docker-save whiteout marker: an empty file that hides a lower layer's file, no content of its own
            if member.issym() or member.islnk():
                media.member(name, None)  # a link counts by its own name for the media category (PD-119)
                continue
            if not member.isfile():
                continue  # directories and devices carry no content of their own
            if is_secret_like_name(name, boundary):
                media.member(name, None)  # never opened: the name checks still apply
            else:
                _image_media(media, layer_tar, member, name)
            files.append(name)

            def read(layer=layer, member=member):
                if member.size > MAX_SCAN_BYTES:
                    return _TOO_LARGE
                stream = archive.layer(layer).extractfile(member)
                if stream is None:
                    return None
                with stream:
                    return stream.read(MAX_SCAN_BYTES + 1)

            entries.append((name, read))
        if layer is not None:
            _check_read_to_end(layer_tar, f"image layer {layer}")
    unique = sorted(set(files))
    found = check_paths(unique, Path("/image-root"), boundary)
    scan = {
        "target": "image",
        "path": path.as_posix(),
        "format": "docker-save" if layers != [None] else "filesystem-tar",
        "layers": len(physical),
        "files": len(entries),
        "unique_files": len(unique),
        "image_digest": "not bound",
        "private_plane_paths": found["private_plane_paths"],
        "licensed_volume_paths": found["licensed_volume_paths"],
        "secret_like_paths": found["secret_like_paths"],
        "fails_on_secret_like": True,
        **media.report(images=True),
    }
    return scan, entries


def _image_media(media: _MediaFindings, layer_tar: tarfile.TarFile, member: tarfile.TarInfo, name: str) -> None:
    """Sniff one regular image member (the first bytes, any size) and hash it only when its path is a pinned one."""
    stream = layer_tar.extractfile(member)
    if stream is None:
        return
    head = stream.read(SNIFF_BYTES)
    sha256 = None
    if any(name == entry["path"] for entry in THIRD_PARTY_MEDIA):
        digest = hashlib.sha256(head)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        sha256 = digest.hexdigest()
    media.member(name, head, allowed=third_party_media(name, sha256) is not None)


def ac_2_7_summary(scans: list[dict], path_result: str, passage_result: str) -> dict:
    """What this run evidences for AC-2-7 and task 2.8; "met" needs both halves over an image and a release."""
    targets: dict[str, int] = {}
    for scan in scans:
        targets[scan["target"]] = targets.get(scan["target"], 0) + 1
    missing = []
    if passage_result == "not_run":
        missing.append("licensed-passage scan not run: it needs the private-plane fingerprint file (D-14)")
    if not targets.get("image"):
        missing.append("no built image scanned (--image-tar); a build context is only a proxy for the image")
    if not targets.get("release-zip"):
        missing.append("no release bundle scanned (--release-zip)")
    if path_result == "fail" or passage_result == "fail":
        status = "fail"
    else:
        status = "partial" if missing else "met"
    return {"status": status, "path_scan": path_result, "passage_scan": passage_result, "targets": targets, "missing": missing}


def run(args: argparse.Namespace) -> dict:
    opened: list[_ImageArchive | zipfile.ZipFile] = []
    try:
        return _run(args, opened)
    finally:
        for archive in opened:
            archive.close()


def _run(args: argparse.Namespace, opened: list) -> dict:
    boundary = policy()
    root = Path(args.root).resolve()
    sources = [*(getattr(args, "image_tar", None) or ()), *(args.release_zip or ()), args.fingerprints]
    sources.extend(spec.partition(":")[0] for spec in args.docker_context or ())
    if any(_protected(str(path), boundary) for path in sources if path):
        raise ValueError("protected scan input")
    scans: list[tuple[dict, list]] = []
    if args.repo:
        scans.append(scan_repository(root, boundary, args.working_tree))
    for spec in args.docker_context or []:
        scans.append(scan_docker_context(root, spec, boundary))
    for image_path in getattr(args, "image_tar", None) or []:
        scans.append(scan_image_tar(Path(image_path), boundary, opened))
    for zip_path in args.release_zip or []:
        scans.append(scan_release_zip(Path(zip_path), boundary, opened))
    path_fail = any(
        scan["private_plane_paths"] or scan["licensed_volume_paths"] or (scan["fails_on_secret_like"] and scan["secret_like_paths"])
        for scan, _ in scans
    )
    fingerprints = load_fingerprints(Path(args.fingerprints)) if args.fingerprints else None
    passage, passage_result, counts = _passage_summary(scans, fingerprints, boundary)
    path_result = "fail" if path_fail else "pass"
    return {
        "report": REPORT_NAME,
        "format_version": 1,
        "policy": get_config_package(Settings()).raw["boundary"]["version"],
        "scans": [scan for scan, _ in scans],
        "passage_scan": passage,
        "passage_counts": counts,
        "path_scan_result": path_result,
        "passage_scan_result": passage_result,
        "media_scan_result": media_scan_result([scan for scan, _ in scans]),
        "content_scan_result": content_scan_result([scan for scan, _ in scans]),
        "ac_2_7": ac_2_7_summary([scan for scan, _ in scans], path_result, passage_result),
    }


def content_scan_result(scans: list[dict]) -> str:
    """'fail' on any secret or personal-data finding of a release bundle (PD-121); 'pass' when at least one bundle was
    scanned and held none; 'not_applied' when no bundle was scanned (the content rules apply to releases only)."""
    applied = [scan for scan in scans if scan.get("content_scan") == "applied"]
    if any(scan["secret_findings"] or scan["personal_data_findings"] for scan in applied):
        return "fail"
    return "pass" if applied else "not_applied"


def media_scan_result(scans: list[dict]) -> str:
    """'fail' on any media path or media content; 'pass' when at least one context, image or zip was checked and held
    none; 'not_applied' when only the repository was scanned (the category does not apply to it, PD-119)."""
    applied = [scan for scan in scans if scan.get("media_category") == "applied"]
    if any(scan["media_paths"] or scan["media_content"] for scan in applied):
        return "fail"
    return "pass" if applied else "not_applied"


# An input that cannot be read: exit 2 with one line, never a traceback. RuntimeError: an encrypted or unsupported
# member; zlib, LZMA and Zstandard errors (and OSError for bzip2): a corrupt compressed member.
UNREADABLE_INPUT = tuple(error for error in (OSError, ValueError, KeyError, RuntimeError, EOFError, zlib.error, lzma.LZMAError,
                                             ZstdError, subprocess.CalledProcessError, zipfile.BadZipFile, tarfile.TarError)
                         if error is not None)


def _public_report(report, boundary):
    """Keep raw paths for callers of run(), but never expose sensitive names through the CLI or a CI artifact."""
    def redact(value):
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, str) and _protected(value, boundary):
            return "[redacted]"
        return value

    return redact(report)


def _input_error(exc: Exception) -> str:
    # Archive and filesystem exceptions may include a member path or input bytes.
    for reason in ("two image members have one normalised name", "an image member name leaves the archive root",
                   "not read to its end", "OCI-only"):
        if reason in str(exc):
            return reason
    return "unreadable input"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", action="store_true")
    parser.add_argument("--working-tree", action="store_true", help="with --repo: add untracked files that are not ignored")
    parser.add_argument("--docker-context", action="append", metavar="DOCKERFILE:CONTEXT")
    parser.add_argument("--image-tar", action="append", metavar="PATH", help="a built image: `docker save` or `docker export` tar")
    parser.add_argument("--release-zip", action="append", metavar="PATH")
    parser.add_argument("--fingerprints", metavar="PATH", help="salted licensed-passage fingerprints from the private plane")
    parser.add_argument("--require-passage-scan", action="store_true", help="a passage scan that did not run fails")
    parser.add_argument("--require-ac-2-7", action="store_true", help="fail unless the run evidences AC-2-7 in full (exit gate)")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--root", default=str(REPO_ROOT))
    args = parser.parse_args(argv)
    if not (args.repo or args.docker_context or args.image_tar or args.release_zip):
        args.repo = True
        args.docker_context = list(DEFAULT_CONTEXTS)
    try:
        report = _public_report(run(args), policy())
    except DockerIgnoreError:
        print("boundary scan refused: Docker ignore re-includes are not supported", file=sys.stderr)
        return 1
    except UNREADABLE_INPUT as exc:
        print(f"boundary scan error: an input cannot be read ({type(exc).__name__}: {_input_error(exc)})", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2)
    if args.report:
        try:
            if _protected(str(args.report), policy()):
                raise ValueError("protected destination")
            args.report.write_text(text + "\n", encoding="utf-8", newline="\n")
        except (OSError, ValueError):
            print("boundary scan error: report could not be written", file=sys.stderr)
            return 2
    summary = {scan["target"] + (":" + scan.get("dockerfile", scan.get("path", "")) if scan["target"] != "repository" else ""):
               {"files": scan.get("files", scan.get("entries")), "private": len(scan["private_plane_paths"]),
                "licensed": len(scan["licensed_volume_paths"]), "secret_like": len(scan["secret_like_paths"]),
                **({"image_digest": scan["image_digest"]} if "image_digest" in scan else {}),
                **({"media_paths": len(scan["media_paths"]), "media_content": len(scan["media_content"])}
                   if scan.get("media_category") == "applied" else {}),
                **({"allowed_third_party_media": len(scan["allowed_third_party_media"])}
                   if "allowed_third_party_media" in scan else {}),
                **({"secret_findings": len(scan["secret_findings"]), "personal_data_findings": len(scan["personal_data_findings"]),
                    "allowed_fixture_findings": len(scan["allowed_fixture_findings"])}
                   if scan.get("content_scan") == "applied" else {})}
               for scan in report["scans"]}
    print(json.dumps({"path_scan_result": report["path_scan_result"], "passage_scan_result": report["passage_scan_result"],
                      "media_scan_result": report["media_scan_result"], "content_scan_result": report["content_scan_result"],
                      "passage_scan": report["passage_scan"].get("reason", report["passage_scan"]["status"]),
                      "passage_counts": report["passage_counts"],
                      "ac_2_7": report["ac_2_7"]["status"], "targets": summary}, indent=2))
    failed = (report["path_scan_result"] == "fail" or report["passage_scan_result"] == "fail"
              or report["media_scan_result"] == "fail" or report["content_scan_result"] == "fail")
    if args.require_passage_scan and report["passage_scan_result"] == "not_run":
        print("boundary scan requirement not met: the licensed-passage scan did not run (--require-passage-scan)", file=sys.stderr)
        failed = True
    if args.require_ac_2_7 and report["ac_2_7"]["status"] != "met":
        print("boundary scan requirement not met: AC-2-7 is " + report["ac_2_7"]["status"] + " ("
              + "; ".join(report["ac_2_7"]["missing"]) + ")", file=sys.stderr)
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
