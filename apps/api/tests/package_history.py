"""Historical configuration inputs for tests. The API image ships neither this module nor these files."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil

from app.core import config_package as cp


HISTORY = Path(__file__).resolve().parent / "data" / "config_package_history"


def history_path(number: int) -> Path:
    assert number in range(1, cp.FIRST_RETAINED_SCHEMA)
    return HISTORY / f"v{number}.json"


def historical_package(number: int, tmp_path: Path | None = None) -> cp.ConfigPackage:
    """Read the frozen bytes via the structural parser, never the runtime selection or cache."""
    path = history_path(number)
    if tmp_path is not None:
        # Structural checks look up pins beside the package. Use the real schema files, never a second pinned set.
        directory = tmp_path / "historical"
        if not directory.exists():
            directory.mkdir()
            shutil.copytree(cp.PACKAGE_DIRECTORY / "schemas", directory / "schemas")
        for source in (path, path.with_suffix(".json.sha256")):
            shutil.copyfile(source, directory / source.name)
        path = directory / path.name
    package = parse_fixture(path)
    assert package.schema_version == number and package.package_version == f"{number}.0.0"
    assert package.hash_verified and not package.is_default_path
    return package


def parse_fixture(path: Path) -> cp.ConfigPackage:
    """Check integrity before exercising the old structural rules, including planted faults."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    digest = cp.canonical_sha256(raw)
    assert cp.recorded_sha256(path) == digest
    return cp.parse_config_package(raw, path=path, sha256=digest, hash_verified=True)


def check_historical_pipeline(package: cp.ConfigPackage) -> list[str]:
    """Apply the original ledger contracts only to historical test inputs."""
    from app.services.tutor_pipeline import contracts, package_check

    n = package.schema_version
    assert 2 <= n < cp.FIRST_RETAINED_SCHEMA
    assert package_check.check_tutor_pipeline_package(package, structural=True) == ["retired configuration package"]
    models = (contracts.LedgerEntry, contracts.LedgerEntryV2, contracts.LedgerEntryV3, contracts.LedgerEntryV4)
    count = 4 if n >= cp.EHMF_SCHEMA_VERSION else {2: 1, 3: 2, 4: 3, 5: 3}[n]
    entries = [] if n == 2 else [f"ledger-entry-v{i}" for i in range(1, count + 1)]
    return package_check._check_pins(package, structural=True, entry_model=models[count - 1], expected_entries=entries)


def with_history(directory: Path) -> dict[int, dict]:
    """Join history to a live or simulated inventory for lineage assertions only."""
    active = {int(path.stem[1:]): json.loads(path.read_text(encoding="utf-8"))
              for path in directory.glob("v*.json") if re.fullmatch(r"v\d+\.json", path.name)}
    assert all(n >= cp.FIRST_RETAINED_SCHEMA for n in active), "a retired configuration package is still shipped"
    older = {n: json.loads(history_path(n).read_text(encoding="utf-8")) for n in range(1, cp.FIRST_RETAINED_SCHEMA)}
    return {**older, **active}
