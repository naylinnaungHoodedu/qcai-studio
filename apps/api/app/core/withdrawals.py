"""The withdrawals list: corpus items withdrawn for good (Phase 11 slice 11-D; design E14e; PD-116, PD-117, SC-11D-28).

`corpus/public/withdrawals.json` names each corpus item that must never be served again, whatever a manifest approves.
This module is its one parser, for every reader: the rollback planner (scripts/rollback_by_digest.py), and from later
11-D commits the application's governance, scripts/validate_corpus.py, scripts/stage_assets.py and
scripts/check_asset_store.py.

The file (PD-116) is `{"schema_version": "1.0", "withdrawals": [...]}`, LF, and empty at merge (EMPTY_FILE_TEXT). Each
entry holds exactly four keys:
- item_id: the manifest item id, an id slug (lowercase letters and digits, then also ".", "_" and "-");
- sha256: the item's content sha256, 64 lowercase hex;
- basis: a decision id of the project's registers (D, OD, Q, DI, PD, P1-D, P2-12-D or a slice's SC rows, such as
  D-16(b), P2-12-D-14 or SC-11D-20) or a licence-register row reference (license-register:<item id>);
- withdrawn_on: an ISO date (YYYY-MM-DD).
No other key, no repeated key in any object, no duplicate item_id or sha256, and ASCII digits only. Every field has an
id's shape, so free text cannot pass (no spaces or capitals, and a decision id needs one of the registers' prefixes);
the shape alone cannot tell a slug-shaped name from an id. An item is listed when its id OR its sha256 equals an
entry's, so a re-ingest of the same bytes under a new id stays withdrawn. Any other shape is refused (WithdrawalsError),
never read as an empty list: the older bare-list and one-key forms the planner once read are refused.

The path is code-relative (withdrawals_path): /app/corpus/public in the image, the repository's corpus/public in a
checkout; never from a setting, the manifest's directory or the working directory, so every governance input ships in
the reviewed image (E14a). Standard library only: the stdlib-only planner and the plan-only scripts import it, and the
cloud-write gate follows imports into the app package.
"""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re

FILE_NAME = "withdrawals.json"
SCHEMA_VERSION = "1.0"
EMPTY_FILE_TEXT = '{\n  "schema_version": "1.0",\n  "withdrawals": []\n}\n'
ENTRY_KEYS = frozenset({"item_id", "sha256", "basis", "withdrawn_on"})
SCHEMA_MAJOR = re.compile(r"1\.[0-9]+")
SHA256 = re.compile(r"[0-9a-f]{64}")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ITEM_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")
# A decision id of the project's registers (D-16(b), P2-12-D-14, OD-1, Q-20, DI-193, PD-116, SC-11D-20) or a
# licence-register row reference: id shapes only, so free text and a surname-shaped id (SURNAME-1) cannot pass.
BASIS = re.compile(r"(?:(?:D|OD|Q|DI|PD|P1-D|P2-12-D|SC-[0-9]{1,2}[A-Z])-[0-9]+(?:\([a-z0-9]+\))?"
                   r"|license-register:[a-z0-9][a-z0-9._-]*)")


class WithdrawalsError(ValueError):
    """The withdrawals file is missing, unreadable or not the PD-116 shape; never treated as an empty list."""


def withdrawals_path() -> Path:
    """The committed list beside the corpus manifest the image ships: /app/corpus/public in the image (parents[2]), the
    repository's corpus/public in a checkout (parents[4]). Never from a setting or the working directory."""
    here = Path(__file__).resolve()
    candidates = [here.parents[2]] + ([here.parents[4]] if len(here.parents) > 4 else [])
    for root in candidates:
        if (root / "corpus" / "public" / FILE_NAME).is_file():
            return root / "corpus" / "public" / FILE_NAME
    return candidates[-1] / "corpus" / "public" / FILE_NAME


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    """json.loads keeps a repeated key's last value: refuse the object instead, so no entry can hide behind another."""
    keys = [key for key, _value in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise WithdrawalsError(f"an object repeats the key(s) {', '.join(repeated)}")
    return dict(pairs)


def _entry_problem(index: int, entry: object) -> str | None:
    if not isinstance(entry, dict):
        return f"entry {index} is not an object"
    if set(entry) != ENTRY_KEYS:
        missing, extra = sorted(ENTRY_KEYS - set(entry)), sorted(set(entry) - ENTRY_KEYS)
        return f"entry {index} must hold exactly item_id, sha256, basis and withdrawn_on (missing {missing}, extra {extra})"
    item_id, sha256, basis, withdrawn_on = (entry[key] for key in ("item_id", "sha256", "basis", "withdrawn_on"))
    if not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id):
        return f"entry {index}: item_id must be a manifest id slug (lowercase letters, digits, '.', '_' and '-')"
    if not isinstance(sha256, str) or not SHA256.fullmatch(sha256):
        return f"entry {index}: sha256 must be 64 lowercase hex characters"
    if not isinstance(basis, str) or not BASIS.fullmatch(basis):
        return f"entry {index}: basis must be a decision id or license-register:<item id>"
    if not isinstance(withdrawn_on, str) or not ISO_DATE.fullmatch(withdrawn_on):
        return f"entry {index}: withdrawn_on must be an ISO date (YYYY-MM-DD)"
    try:
        date.fromisoformat(withdrawn_on)
    except ValueError:
        return f"entry {index}: withdrawn_on is not a calendar date"
    return None


def parse_withdrawals(payload: object) -> list[dict[str, str]]:
    """The entries of a parsed withdrawals document, checked strictly (PD-116); WithdrawalsError on any other shape."""
    if not isinstance(payload, dict) or set(payload) != {"schema_version", "withdrawals"}:
        raise WithdrawalsError('the withdrawals file must be an object holding exactly "schema_version" and "withdrawals"')
    version = payload["schema_version"]
    if not isinstance(version, str) or not SCHEMA_MAJOR.fullmatch(version):
        raise WithdrawalsError(f"schema_version {version!r} is not a 1.x version this reader knows")
    entries = payload["withdrawals"]
    if not isinstance(entries, list):
        raise WithdrawalsError('"withdrawals" must be a list')
    for index, entry in enumerate(entries):
        problem = _entry_problem(index, entry)
        if problem:
            raise WithdrawalsError(problem)
    for key in ("item_id", "sha256"):
        values = [entry[key] for entry in entries]
        duplicates = sorted({value for value in values if values.count(value) > 1})
        if duplicates:
            raise WithdrawalsError(f"duplicate {key} in the withdrawals list ({len(duplicates)} value(s))")
    return [dict(entry) for entry in entries]


def load_withdrawals_file(path: Path) -> list[dict[str, str]]:
    """Read and check one withdrawals file; a missing, unreadable or malformed file raises WithdrawalsError, whose message
    names the file once (callers add no name of their own)."""
    if not path.is_file():
        raise WithdrawalsError(f"{path.name} is missing; the withdrawals list is a required governance input")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise WithdrawalsError(f"{path.name} cannot be read ({type(error).__name__})") from error
    except WithdrawalsError as error:
        raise WithdrawalsError(f"{path.name} cannot be read: {error}") from error
    try:
        return parse_withdrawals(payload)
    except WithdrawalsError as error:
        raise WithdrawalsError(f"{path.name}: {error}") from error


def is_listed(item_id: str | None, sha256: str | None, entries: list[dict[str, str]]) -> bool:
    """True when the item's id or its content sha256 equals a listed entry's (a re-ingest stays withdrawn)."""
    return any((item_id and entry["item_id"] == item_id) or (sha256 and entry["sha256"] == sha256) for entry in entries)
