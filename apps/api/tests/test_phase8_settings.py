"""Phase 8 provisional defaults and startup refusal boundaries."""

from types import SimpleNamespace
from copy import deepcopy
import json
from pathlib import Path
import re
from shutil import copytree

import pytest
from pydantic import ValidationError

from app.core import config_package
from app.core.config import Settings
from app.core.phase8_settings import CLIENT_CAS_RETRIES, PHASE8_FLAGS, learner_engineering_policy


def test_settings_phase8_defaults_and_refusals():
    dev = Settings(_env_file=None, environment="development")
    prod = Settings(_env_file=None, environment="production")
    assert tuple(getattr(dev, key) for key in PHASE8_FLAGS) == ("on", "shadow", "off", "on")
    assert tuple(getattr(prod, key) for key in PHASE8_FLAGS) == ("off",) * 4
    assert Settings(_env_file=None, learner_sync="off").learner_sync == "off"
    with pytest.raises(ValidationError, match="DI-312"):
        Settings(_env_file=None, environment="development", learner_planner="on")


@pytest.mark.parametrize(
    ("flag", "value"),
    [("learner_sync", "on"), ("learner_planner", "shadow"), ("learner_planner", "on"),
     ("learner_identity", "on"), ("learner_privacy", "on")],
)
def test_freeze_phase8_refuses_non_off_settings_with_the_current_package(flag, value):
    with pytest.raises(ValidationError, match="phase8_exit_passed is false"):
        Settings(_env_file=None, environment="production", **{flag: value})


@pytest.mark.parametrize(
    ("default_path", "hash_verified", "phase_exit", "message"),
    [
        (False, True, True, "shipped, hash-verified"),
        (True, False, True, "shipped, hash-verified"),
        (True, True, "true", "phase8_exit_passed is false"),
    ],
)
def test_freeze_phase8_rejects_invalid_exit_authority(monkeypatch, default_path, hash_verified, phase_exit, message):
    package = SimpleNamespace(
        raw={"flag_policy": {"phase8_exit_passed": phase_exit}},
        is_default_path=default_path,
        hash_verified=hash_verified,
    )
    monkeypatch.setattr(config_package, "get_config_package", lambda settings: package)
    with pytest.raises(ValidationError, match=message):
        Settings(_env_file=None, environment="production", learner_identity="on")


def test_freeze_phase8_requires_d27_even_after_exit(monkeypatch):
    package = SimpleNamespace(
        raw={"flag_policy": {"phase8_exit_passed": True}}, is_default_path=True, hash_verified=True
    )
    monkeypatch.setattr(config_package, "get_config_package", lambda settings: package)
    assert Settings(_env_file=None, environment="production", learner_sync="on").learner_sync == "on"
    with pytest.raises(ValidationError, match="D-27"):
        Settings(_env_file=None, environment="production", learner_planner="shadow")


def test_phase8_planner_shadow_needs_the_verified_exit_and_a_ratified_d27(monkeypatch):
    raw = {
        "flag_policy": {"phase8_exit_passed": True},
        "owner_decisions": {"D-27": {"state": "decided", "ratified": False}},
    }
    package = SimpleNamespace(raw=raw, is_default_path=True, hash_verified=True)
    monkeypatch.setattr(config_package, "get_config_package", lambda settings: package)
    with pytest.raises(ValidationError, match="LEARNER_PLANNER.*D-27"):
        Settings(_env_file=None, environment="production", learner_planner="shadow")
    raw["owner_decisions"]["D-27"]["ratified"] = True
    assert Settings(_env_file=None, environment="production", learner_planner="shadow").learner_planner == "shadow"
    with pytest.raises(ValidationError, match="DI-312"):
        Settings(_env_file=None, environment="production", learner_planner="on")


def test_freeze_phase8_privacy_requires_d27_even_after_exit(monkeypatch):
    fake = SimpleNamespace(raw={
        "flag_policy": {"phase8_exit_passed": True},
        "owner_decisions": {"D-27": {"state": "open", "ratified": False}},
    }, is_default_path=True, hash_verified=True)
    monkeypatch.setattr(config_package, "get_config_package", lambda settings: fake)
    assert Settings(_env_file=None, environment="production").learner_privacy == "off"
    with pytest.raises(ValidationError, match="LEARNER_PRIVACY.*D-27"):
        Settings(_env_file=None, environment="production", learner_privacy="on")


def test_phase8_package_v8_preserves_v7_contracts_and_hash_chain():
    from app.services.ehmf.vocabulary import EHMF_FIRST_MAJOR
    from app.services.ranking.vocabulary import RANKING_FIRST_MAJOR
    from app.services.learner_record_sync import ASSESSMENT_LIMIT, ASSESSMENT_WINDOW, MAX_ISSUED_REPLICAS
    from app.services.learner_record_shadow import COMPLETION_THRESHOLD, PLANNER_BUDGET_MS

    # Since Phase 11 (design E4 QC-03) the Phase 8 package is the package file whose `phase` is "8", not the shipped one,
    # so a later bump edits nothing here: _check_phase8_package_lineage reads every version from the package files.
    previous = config_package.load_config_package(config_package.V7_PACKAGE_PATH, governed=True)
    assert previous.package_version == "7.0.0" and previous.hash_verified and not previous.is_default_path
    assert config_package.EHMF_SCHEMA_VERSION == EHMF_FIRST_MAJOR == 6
    assert previous.schema_version == config_package.RANKING_SCHEMA_VERSION == RANKING_FIRST_MAJOR == 7
    packages = _package_files()
    _check_phase8_package_lineage({}, packages, config_package.LATEST_SCHEMA_VERSION)
    shipped = config_package.load_config_package(config_package.DEFAULT_PACKAGE_PATH, governed=True)
    assert shipped.schema_version == config_package.LATEST_SCHEMA_VERSION and shipped.is_default_path and shipped.hash_verified
    phase8_path = config_package.PACKAGE_DIRECTORY / f"v{_phase_package(packages, '8')}.json"
    latest = config_package.load_config_package(phase8_path, governed=True)
    after = latest.raw
    assert latest.schema_version == config_package.LEARNER_SCHEMA_VERSION and latest.hash_verified
    assert after["supersedes"]["package_version"] == previous.package_version
    assert after["supersedes"]["sha256"] == previous.sha256
    assert latest.ehmf == previous.ehmf and latest.ehmf is not None
    assert latest.ranking == previous.ranking and latest.ranking is not None
    assert after["v3"]["schemas"]["V3GoldLabel"] == previous.raw["v3"]["schemas"]["V3GoldLabel"]
    assert after["ehmf"]["config_version"]["first_package"] == "6.0.0"
    assert set(after) == set(previous.raw) | {"learner"}
    for key, value in previous.raw.items():
        if key not in {"package_version", "schema_version", "phase", "created", "supersedes", "flag_policy", "owner_decisions"}:
            assert after[key] == value, key
    for name, decision in previous.owner_decisions.items():
        assert latest.owner_decisions[name] == decision
    previous_flags, update_flags = previous.raw["flag_policy"], after["flag_policy"]
    assert update_flags["authority"].startswith(previous_flags["authority"])
    assert {key: update_flags[key] for key in previous_flags if key != "authority"} == {
        key: value for key, value in previous_flags.items() if key != "authority"
    }
    assert after["flag_policy"]["phase8_exit_passed"] is False
    assert after["learner"]["sync"]["active_replicas"] == MAX_ISSUED_REPLICAS
    assert after["learner"]["assessment"] == {
        "attempt_limit": ASSESSMENT_LIMIT, "window_minutes": ASSESSMENT_WINDOW.total_seconds() / 60,
        "completion_threshold": COMPLETION_THRESHOLD,
    }
    assert after["learner"]["planner"]["shadow_budget_ms"] == PLANNER_BUDGET_MS
    for name, block in learner_engineering_policy().items():
        assert after["learner"][name] == block
    source = Path(__file__).resolve().parents[3] / "apps/frontend/src/lib/learner-record-sync.ts"
    match = re.search(r"^const CLIENT_CAS_RETRIES = (\d+);", source.read_text(encoding="utf-8"), re.M)
    assert match and int(match[1]) == CLIENT_CAS_RETRIES


def _package_files(directory=config_package.PACKAGE_DIRECTORY):
    """Every vN.json package file in `directory`, by N (Phase 11, design E4 QC-03: the bump guards read versions here)."""
    return {int(path.stem[1:]): json.loads(path.read_text(encoding="utf-8"))
            for path in directory.glob("v*.json") if re.fullmatch(r"v\d+\.json", path.name)}


def _phase_package(packages, phase):
    """The number of the one package file whose top-level `phase` is `phase`."""
    numbers = [number for number, raw in packages.items() if raw.get("phase") == phase]
    assert len(numbers) == 1, (phase, numbers)
    return numbers[0]


def _check_phase8_package_lineage(texts, packages, latest):
    """Phase 11 (design E4 QC-03): the Phase 8 package is the one package file whose `phase` is "8"; it is schema
    LEARNER_SCHEMA_VERSION, 8.0.0, and supersedes v7 (its version and canonical sha256). The shipped package is the
    newest file, schema `latest` (>= LEARNER_SCHEMA_VERSION), version f"{latest}.0.0", and keeps the Phase 8 learner
    policy. Pure: the test passes the tree's package files, the Phase 11 dry run a package set one version on (`texts`
    is unused here and kept for the shared signature)."""
    eight = _phase_package(packages, "8")
    phase8, shipped = packages[eight], packages[latest]
    assert latest == max(packages) and eight <= latest, (eight, latest, sorted(packages))
    assert phase8["schema_version"] == eight == config_package.LEARNER_SCHEMA_VERSION and phase8["package_version"] == f"{eight}.0.0"
    seven = packages[eight - 1]
    assert phase8["supersedes"]["package_version"] == seven["package_version"] == "7.0.0"
    assert phase8["supersedes"]["sha256"] == config_package.canonical_sha256(seven)
    assert shipped["schema_version"] == latest >= config_package.LEARNER_SCHEMA_VERSION
    assert shipped["package_version"] == f"{latest}.0.0"
    assert shipped["learner"] == phase8["learner"]


@pytest.mark.parametrize("version", [0, config_package.LATEST_SCHEMA_VERSION + 1, True])
def test_phase8_loader_refuses_schema_versions_outside_the_latest_bound(version):
    # Since Phase 11 (design E4 QC-03) the bound is LATEST_SCHEMA_VERSION, read from the loader, not the literal 8.
    latest = config_package.LATEST_SCHEMA_VERSION
    path = config_package.DEFAULT_PACKAGE_PATH
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert config_package.parse_config_package(raw, path=path, sha256="", hash_verified=False).schema_version == latest
    raw["schema_version"] = version
    with pytest.raises(config_package.ConfigPackageError, match=f"schema_version.*integer from 1 to {latest}"):
        config_package.parse_config_package(raw, path=path, sha256="", hash_verified=False)


def test_phase8_schema_eight_still_enforces_ehmf_and_ranking_checks():
    path = config_package.DEFAULT_PACKAGE_PATH
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["ehmf"]["config_version"]["first_package"] = "7.0.0"
    with pytest.raises(config_package.ConfigPackageError, match="ehmf.config_version.*first_package '6.0.0'"):
        config_package.parse_config_package(raw, path=path, sha256="", hash_verified=False)
    original = json.loads(path.read_text(encoding="utf-8"))
    original["ranking"]["version"] = "unknown-ranking-policy"
    with pytest.raises(config_package.ConfigPackageError, match="ranking.version"):
        config_package.parse_config_package(original, path=path, sha256="", hash_verified=False)


@pytest.mark.parametrize(("section", "field", "value"), [
    ("assessment", "attempt_limit", 15), ("planner", "bands", [0.2, 0.8]),
    ("sync", "client_retries", 3), ("privacy", "guard_retention_days", 100), ("privacy", "audit_retention_days", 30),
])
def test_phase8_package_refuses_rehashed_engineering_drift(tmp_path, section, field, value):
    source = config_package.DEFAULT_PACKAGE_PATH
    raw = json.loads(source.read_text(encoding="utf-8"))
    raw["learner"][section][field] = value
    target = tmp_path / source.name
    target.write_text(json.dumps(raw), encoding="utf-8")
    target.with_name(f"{target.name}.sha256").write_text(config_package.canonical_sha256(raw) + "\n", encoding="utf-8")
    copytree(source.parent / "schemas", tmp_path / "schemas")
    with pytest.raises(config_package.ConfigPackageError, match=f"learner\\.{section} engineering policy"):
        config_package.load_config_package(target, governed=True)


@pytest.mark.parametrize("case", ["invalid-exit", "missing-evidence", "default-drift", "open-consent-grant", "exit-with-open-d27"])
def test_phase8_package_refuses_inconsistent_release_policy(case):
    from app.core.phase8_settings import check_phase8_package

    raw = deepcopy(json.loads(config_package.DEFAULT_PACKAGE_PATH.read_text(encoding="utf-8")))
    if case == "invalid-exit":
        raw["flag_policy"]["phase8_exit_passed"] = "true"
    elif case == "missing-evidence":
        raw["flag_policy"]["phase8_exit_passed"] = True
    elif case == "default-drift":
        raw["flag_policy"]["learner_privacy"]["default_elsewhere"] = "on"
    elif case == "exit-with-open-d27":
        assert raw["owner_decisions"]["D-27"]["state"] == "open"
        raw["flag_policy"].update(phase8_exit_passed=True, phase8_exit_evidence="synthetic exit evidence")
    else:
        raw["learner"]["consent_classes"]["adaptation"]["elsewhere"] = "granted"
    reason = "Phase 8 exit with D-27 open" if case == "exit-with-open-d27" else "Phase 8"
    with pytest.raises(config_package.ConfigPackageError, match=reason):
        check_phase8_package(raw)
