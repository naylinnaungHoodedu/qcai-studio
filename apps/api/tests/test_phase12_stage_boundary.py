"""Compare the existing deployment tool with the Phase 12 entry blob without running it."""

import ast
import os
import subprocess

import pytest

from test_deployment_pipeline import REPO_ROOT, _gcloud_argvs


ENTRY_COMMIT = "5880ed0ee9e0fe5707ce1a79859c98ceb927de08"
DEPLOY_PATH = "scripts/deploy_by_digest.py"
# Git object id of ENTRY_COMMIT:DEPLOY_PATH for a shallow CI checkout that has the blob but not the commit. A shallow one has
# the blob only while the script is unchanged; without it these tests skip there, and CI's api-and-evaluation job, which
# checks out the whole history and sets QCAI_REQUIRE_BASE_COMPARISON=1, still runs them.
ENTRY_BLOB = "b13d92ae6ae8e16ed3b4a8387236b833b460d1b5"


def _entry_source():
    presence = subprocess.run(
        ["git", "cat-file", "-e", ENTRY_COMMIT + "^{commit}"], cwd=REPO_ROOT, capture_output=True,
    )
    ref = ENTRY_BLOB
    if presence.returncode == 0:
        ref = f"{ENTRY_COMMIT}:{DEPLOY_PATH}"
        assert subprocess.check_output(["git", "rev-parse", ref], cwd=REPO_ROOT, text=True).strip() == ENTRY_BLOB
    blob = subprocess.run(["git", "cat-file", "blob", ref], cwd=REPO_ROOT, capture_output=True)
    if blob.returncode:
        shallow = subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=REPO_ROOT, text=True)
        if shallow.strip() != "true" or os.environ.get("QCAI_REQUIRE_BASE_COMPARISON") == "1":
            pytest.fail(f"missing Phase 12 entry version of {DEPLOY_PATH}")
        pytest.skip(f"Phase 12 entry version of {DEPLOY_PATH} unavailable in shallow checkout")
    return blob.stdout.decode("utf-8")


def _write_sites(source):
    tree = ast.parse(source)
    # Use the Phase 11 argv resolver, including its ordering and rejection of unreadable argv.
    # Associate each resolved command with the function and argument expression at its call site.
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    calls = [(scope.name, node) for scope in functions for node in ast.walk(scope)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_gcloud"]
    accesses = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "_gcloud"]
    assert {id(node) for node in accesses} == {id(call.func) for _, call in calls}, "unclassified cloud call site"
    sites = []
    for (caller, call), argv in zip(calls, _gcloud_argvs(source), strict=True):
        if "describe" not in argv[:4]:
            sites.append((caller, argv, ast.dump(call)))
    return sorted(sites)


def test_phase12_deploy_write_sites_match_the_entry_git_blob():
    expected = _write_sites(_entry_source())
    assert expected
    assert _write_sites((REPO_ROOT / DEPLOY_PATH).read_text(encoding="utf-8")) == expected


@pytest.mark.parametrize("change", ["duplicate", "relocated", "different-command"])
def test_phase12_offline_guard_detects_a_changed_write_site(change):
    source = _entry_source()
    call = "_gcloud(deploy)"
    assert source.count(call) == 1
    if change == "duplicate":
        changed = source.replace(call, call + "\n    " + call)
    elif change == "relocated":
        changed = source.replace("def main(", "def relocated(")
    else:
        changed = source.replace(call, '_gcloud(["run", "services", "describe"])')
    assert _write_sites(changed) != _write_sites(source)
