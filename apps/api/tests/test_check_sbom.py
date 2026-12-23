"""scripts/check_sbom.py: the CycloneDX dependency SBOM checker (Phase 11 design E17d; AC-11-6 "SBOMs checked in CI").

Fixture SBOMs are built from the real apps/api/requirements.txt, requirements-dev.txt and requirements.lock and from
the real apps/frontend/package-lock.json, so a control SBOM that equals the repository's own dependency set passes and
each planted defect fails: a dropped, a wrong-version or an extra (dev) component for Python and for npm, the pydantic
floor's range, absent optional platform binaries (allowed), and a file that is not CycloneDX. The npm fixtures have the
shape `npm sbom --sbom-format cyclonedx` writes for the whole installed tree: every dev package carries the property
`cdx:npm:package:development` "true", and the production set is the unmarked components (npm's `--omit dev` also drops
production packages a dev package shares, which the checker would report as dropped). The checker prints the sha256 of
the bytes it checked (which a deployment record cites) and exits 0 or 1. No test runs pip-audit or npm.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("check_sbom", REPO_ROOT / "scripts" / "check_sbom.py")
check_sbom = importlib.util.module_from_spec(_spec)
sys.modules["check_sbom"] = check_sbom
_spec.loader.exec_module(check_sbom)

REQUIREMENTS = REPO_ROOT / "apps" / "api" / "requirements.txt"
DEV_REQUIREMENTS = REPO_ROOT / "apps" / "api" / "requirements-dev.txt"
LOCK = REPO_ROOT / "apps" / "api" / "requirements.lock"
PACKAGE_LOCK = REPO_ROOT / "apps" / "frontend" / "package-lock.json"
NPM_LOCK = "apps/frontend/package-lock.json"
DEV_MARK = [{"name": "cdx:npm:package:development", "value": "true"}]


def _bom(components: list[dict], spec_version: str = "1.4") -> dict:
    return {"bomFormat": "CycloneDX", "specVersion": spec_version, "version": 1, "components": components}


def _write(tmp_path: Path, document, name: str = "sbom.cdx.json") -> Path:
    path = tmp_path / name
    path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    return path


def _python_components() -> list[dict]:
    # The lock's packages at the lock's versions, as pip-audit names them (the lock's PEP 503 names).
    locked = check_sbom.read_lock(LOCK.read_text(encoding="utf-8"))
    assert len(locked) >= 70 and "fastapi" in locked and "pytest" not in locked
    return [{"type": "library", "name": name, "version": version} for name, version in sorted(locked.items())]


def _package_lock() -> dict:
    return json.loads(PACKAGE_LOCK.read_text(encoding="utf-8"))


def _npm_components(optional: bool = True, dev: bool = True) -> list[dict]:
    # Every lock entry but the root (key ""), as npm sbom writes the installed tree: the scope kept in the name, each
    # dev entry with the development mark; the optional entries only when asked, the dev entries only when asked.
    found = []
    for key, entry in _package_lock()["packages"].items():
        if not key or (entry.get("dev") and not dev):
            continue
        if not optional and not entry.get("dev") and (entry.get("optional") or entry.get("devOptional")):
            continue
        component = {"type": "library", "name": key.rsplit("node_modules/", 1)[-1], "version": entry["version"]}
        found.append(dict(component, properties=DEV_MARK) if entry.get("dev") else component)
    return found


def _replace(components: list[dict], name: str, **changes) -> list[dict]:
    assert any(component["name"] == name for component in components), name
    return [dict(component, **changes) if component["name"] == name else component for component in components]


def _problems(tmp_path: Path, kind: str, document, root: Path = REPO_ROOT) -> list[str]:
    problems, digest = check_sbom.check(kind, _write(tmp_path, document), root=root)
    assert digest is not None
    return problems


def test_python_sbom_fails_on_a_dropped_root(tmp_path):
    components = _python_components()
    assert _problems(tmp_path, "python", _bom(components)) == []
    dropped = [component for component in components if component["name"] != "fastapi"]
    assert _problems(tmp_path, "python", _bom(dropped)) == [
        "python: dropped: fastapi (apps/api/requirements.txt) is not a component",
        "python: dropped: fastapi==0.137.2 (apps/api/requirements.lock) is not a component"]
    # A transitive package the lock holds is a dropped component too.
    transitive = [component for component in components if component["name"] != "anyio"]
    assert _problems(tmp_path, "python", _bom(transitive)) == [
        "python: dropped: anyio==4.16.0 (apps/api/requirements.lock) is not a component"]


def test_python_sbom_fails_on_a_wrong_version(tmp_path):
    wrong = _replace(_python_components(), "fastapi", version="0.137.1")
    assert _problems(tmp_path, "python", _bom(wrong)) == [
        "python: wrong version: fastapi is 0.137.1, apps/api/requirements.txt pins 0.137.2",
        "python: wrong version: fastapi is 0.137.1, apps/api/requirements.lock locks 0.137.2"]
    # An extras line (uvicorn[standard]) names its distribution; a second version of one package fails as well.
    twice = _python_components() + [{"type": "library", "name": "Uvicorn", "version": "0.39.0"}]
    problems = _problems(tmp_path, "python", _bom(twice))
    assert "python: uvicorn appears with more than one version: 0.39.0, 0.40.0" in problems
    assert "python: wrong version: uvicorn is 0.39.0, 0.40.0, apps/api/requirements.txt pins 0.40.0" in problems


def test_python_sbom_fails_on_an_extra_dev_component(tmp_path):
    extra = _python_components() + [{"type": "library", "name": "pytest", "version": "9.0.3"}]
    assert _problems(tmp_path, "python", _bom(extra)) == [
        "python: extra: pytest is named in apps/api/requirements-dev.txt (test tooling never ships)",
        "python: extra: pytest 9.0.3 is not in apps/api/requirements.lock"]
    # Any package outside the lock is extra, not only a dev one (SC-11E-19).
    outside = _python_components() + [{"type": "library", "name": "requests_oauthlib", "version": "2.0.0"}]
    assert _problems(tmp_path, "python", _bom(outside)) == [
        "python: extra: requests-oauthlib 2.0.0 is not in apps/api/requirements.lock"]


def _tree_without_lock(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "apps" / "api").mkdir(parents=True)
    shutil.copyfile(REQUIREMENTS, root / "apps" / "api" / "requirements.txt")
    shutil.copyfile(DEV_REQUIREMENTS, root / "apps" / "api" / "requirements-dev.txt")
    return root


def test_python_sbom_accepts_pydantic_in_range_and_refuses_out_of_range(tmp_path):
    # Without a lock only requirements.txt binds: every == line exactly, and pydantic inside >=2.12.4,<3.
    root = _tree_without_lock(tmp_path)
    for version in ("2.12.4", "2.14.4", "2.99.0"):
        components = _replace(_python_components(), "pydantic", version=version)
        assert _problems(tmp_path, "python", _bom(components), root=root) == [], version
    for version in ("2.12.3", "3.0.0", "3.0", "2.13.0rc1", "1.10.0"):
        components = _replace(_python_components(), "pydantic", version=version)
        assert _problems(tmp_path, "python", _bom(components), root=root) == [
            f"python: wrong version: pydantic is {version}, outside apps/api/requirements.txt's >=2.12.4,<3"], version
    # With the lock, a version inside the range that is not the locked one fails against the lock only.
    locked = check_sbom.read_lock(LOCK.read_text(encoding="utf-8"))["pydantic"]
    assert check_sbom.in_range(locked, ">=2.12.4,<3")
    other = "2.12.4" if locked != "2.12.4" else "2.13.0"
    assert _problems(tmp_path, "python", _bom(_replace(_python_components(), "pydantic", version=other))) == [
        f"python: wrong version: pydantic is {other}, apps/api/requirements.lock locks {locked}"]


def test_npm_sbom_fails_on_a_dropped_required_package(tmp_path):
    components = _npm_components()
    assert _problems(tmp_path, "npm", _bom(components, "1.5")) == []
    required = [name for name, entry in ((key.rsplit("node_modules/", 1)[-1], entry)
                                         for key, entry in _package_lock()["packages"].items() if key)
                if not entry.get("dev") and not entry.get("optional") and not entry.get("devOptional")]
    assert len(required) == 18 and {"next", "react", "react-dom", "@tanstack/react-query", "clsx"} <= set(required)
    for name in ("next", "@tanstack/react-query", "caniuse-lite"):
        dropped = [component for component in components if component["name"] != name]
        assert _problems(tmp_path, "npm", _bom(dropped, "1.5")) == [
            f"npm: dropped: {name} ({NPM_LOCK}, required) is not a production component"], name
    # What npm's --omit dev writes: the production packages a dev package also needs are missing, and fail.
    shared = {"baseline-browser-mapping", "caniuse-lite", "picocolors", "tslib"}
    omitted = [component for component in _npm_components(dev=False) if component["name"] not in shared]
    assert _problems(tmp_path, "npm", _bom(omitted, "1.5")) == [
        f"npm: dropped: {name} ({NPM_LOCK}, required) is not a production component" for name in sorted(shared)]
    # A required package present only with the development mark is not in the production set.
    marked = _replace(components, "scheduler", properties=DEV_MARK)
    assert _problems(tmp_path, "npm", _bom(marked, "1.5")) == [
        f"npm: wrong mark: scheduler 0.27.0 is a production entry of {NPM_LOCK} marked as development",
        f"npm: dropped: scheduler ({NPM_LOCK}, required) is not a production component"]


def test_npm_sbom_fails_on_a_wrong_version(tmp_path):
    wrong = _replace(_npm_components(), "react", version="19.2.3")
    assert _problems(tmp_path, "npm", _bom(wrong, "1.5")) == [
        f"npm: wrong version: react 19.2.3 is no version {NPM_LOCK} locks (19.2.4)",
        f"npm: wrong version: react is 19.2.3, {NPM_LOCK} locks 19.2.4"]
    # An optional entry and a dev entry at another version fail too; a CycloneDX group is read as the npm scope.
    swc = "@next/swc-linux-x64-gnu"
    locked = next(component["version"] for component in _npm_components() if component["name"] == swc)
    optional = _replace(_npm_components(), swc, version="16.4.2")
    assert _problems(tmp_path, "npm", _bom(optional, "1.5")) == [
        f"npm: wrong version: {swc} 16.4.2 is no version {NPM_LOCK} locks ({locked})"]
    dev = _replace(_npm_components(), "typescript", version="5.9.2")
    assert _problems(tmp_path, "npm", _bom(dev, "1.5")) == [
        f"npm: wrong version: typescript 5.9.2 is no version {NPM_LOCK} locks (5.9.3)"]
    grouped = [dict(component, group="@tanstack", name="react-query") if component["name"] == "@tanstack/react-query"
               else component for component in _npm_components()]
    assert _problems(tmp_path, "npm", _bom(grouped, "1.5")) == []


def test_npm_sbom_fails_on_an_extra_dev_component(tmp_path):
    packages = _package_lock()["packages"]
    dev = {key.rsplit("node_modules/", 1)[-1]: entry["version"] for key, entry in packages.items() if key and entry.get("dev")}
    assert len(dev) > 400 and dev["typescript"] == "5.9.3"
    # A dev entry without the development mark is an extra component of the production set.
    unmarked = [{key: value for key, value in component.items() if key != "properties"}
                if component["name"] == "typescript" else component for component in _npm_components()]
    assert _problems(tmp_path, "npm", _bom(unmarked, "1.5")) == [
        f"npm: extra: typescript 5.9.3 is a dev entry of {NPM_LOCK} without the development mark"]
    production_only = _npm_components(dev=False) + [{"type": "library", "name": "typescript", "version": "5.9.3"}]
    assert _problems(tmp_path, "npm", _bom(production_only, "1.5")) == [
        f"npm: extra: typescript 5.9.3 is a dev entry of {NPM_LOCK} without the development mark"]
    # A name outside the lock is extra, marked or not.
    for properties in ([], DEV_MARK):
        unknown = _npm_components() + [{"type": "library", "name": "left-pad", "version": "1.3.0", "properties": properties}]
        assert _problems(tmp_path, "npm", _bom(unknown, "1.5")) == [f"npm: extra: left-pad 1.3.0 is not in {NPM_LOCK}"]


def test_npm_sbom_accepts_absent_optional_platform_binaries(tmp_path):
    # The runner's glibc binaries, the image's musl ones, or none: the optional entries may each be present or absent,
    # and npm marks an optional package the tree holds but does not need as development, which is allowed.
    required_only = _npm_components(optional=False)
    assert not any(component["name"].startswith(("@next/swc-", "@img/sharp-")) for component in required_only)
    assert _problems(tmp_path, "npm", _bom(required_only, "1.6")) == []
    assert _problems(tmp_path, "npm", _bom(_npm_components(optional=False, dev=False), "1.6")) == []
    glibc = required_only + [component for component in _npm_components()
                             if component["name"] in {"@next/swc-linux-x64-gnu", "@img/sharp-linux-x64", "sharp"}]
    assert len(glibc) == len(required_only) + 3
    assert _problems(tmp_path, "npm", _bom(glibc, "1.6")) == []
    extraneous = glibc + [{"type": "library", "name": "@img/sharp-wasm32", "version": "0.35.5", "properties": DEV_MARK}]
    assert _problems(tmp_path, "npm", _bom(extraneous, "1.6")) == []
    # The root package, which npm sbom may list, is the lock's own entry and is allowed.
    root = _package_lock()["packages"][""]
    assert _problems(tmp_path, "npm", _bom(required_only + [{"name": root["name"], "version": root["version"]}])) == []


@pytest.mark.parametrize("document, problem", [
    ("{not json", "not JSON (UTF-8)"),
    ({"bomFormat": "SPDX", "specVersion": "1.4", "components": []}, 'not a CycloneDX document (bomFormat is not "CycloneDX")'),
    ([], 'not a CycloneDX document (bomFormat is not "CycloneDX")'),
    ({"bomFormat": "CycloneDX", "specVersion": "1.3", "components": []}, "specVersion '1.3' is not one of 1.4, 1.5, 1.6"),
    ({"bomFormat": "CycloneDX", "specVersion": "1.4"}, "no components list"),
])
def test_sbom_rejects_a_non_cyclonedx_file(tmp_path, document, problem):
    for kind in ("python", "npm"):
        assert _problems(tmp_path, kind, document) == [problem]
    # A component without a string name and version is refused, and an empty SBOM drops every required package.
    nameless = _bom(_npm_components() + [{"type": "library", "name": "x"}])
    assert _problems(tmp_path, "npm", nameless) == [
        'a component without a string name and version: {"name": "x", "type": "library"}']
    assert len(_problems(tmp_path, "npm", _bom([]))) == 18


def test_check_prints_the_sbom_sha256(tmp_path, capsys):
    good = _write(tmp_path, _bom(_python_components()), "good.cdx.json")
    assert check_sbom.main(["python", str(good)]) == 0
    digest = hashlib.sha256(good.read_bytes()).hexdigest()
    assert capsys.readouterr().out.splitlines() == [f"sbom-sha256 python {digest}", "sbom check (python): 0 problem(s)"]
    bad = _write(tmp_path, _bom(_replace(_npm_components(), "clsx", version="2.1.0")), "bad.cdx.json")
    assert check_sbom.main(["npm", str(bad)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == [f"sbom-sha256 npm {hashlib.sha256(bad.read_bytes()).hexdigest()}", "sbom check (npm): 2 problem(s)"]
    # A missing file prints no digest; a usage error exits 1, as a failed check does.
    assert check_sbom.main(["npm", str(tmp_path / "absent.json")]) == 1
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("sbom-sha256")] == []
    with pytest.raises(SystemExit) as raised:
        check_sbom.main(["pip", str(good)])
    assert raised.value.code == 1
