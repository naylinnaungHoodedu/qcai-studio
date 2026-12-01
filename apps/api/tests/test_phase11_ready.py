"""Phase 11 slice 11-A: /ready reports source_assets_approved and revision (Phase 11 design E15; build plan C8).

AC-11-5's in-repo half is the invariant source_assets == source_assets_approved in a governed build, not a number: the
served count equals the manifest's approved count when every approved file is present, and one missing approved file
lowers the served count only. With the reviewed manifest as it is today (D-31: no item approved) the invariant is
0 == 0, which is vacuous, and these tests say so rather than claiming more. revision is the Cloud Run revision
(K_REVISION, INFERRED to be set by Cloud Run), never the Alembic revision; it is a build field, so it also reaches the
startup line and the 503 bodies. The two source-asset counts are on the 200 /ready body only.

Each case starts a fresh governed production process (ENFORCE_CORPUS_GOVERNANCE=true) over its own database and its own
source-asset root, because the course store and the settings are read once at start-up.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from app.core.config import SOURCE_VIDEO_NAMES

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SECRET = "phase11-ready-test-secret-0123456789abcdef"
MARKER = "READY-JSON "
# The 2026 lecture is unbound while Q-10 is open (package q10_unbound_filenames): an approved item for it counts in
# neither field.
UNBOUND_VIDEO = "Quantum Computing and Artificial Intelligence 2026.mp4"
BOUND_VIDEOS = [name for name in SOURCE_VIDEO_NAMES if name != UNBOUND_VIDEO]
# A fresh process: settings, the corpus registry and the course store are all read at start-up.
READY = """
import json, sys
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app, base_url="https://qantumlearn.academy") as client:
    response = client.get("/ready")
    print("READY-JSON " + json.dumps({"status_code": response.status_code, "body": response.json()}), flush=True)
"""


def _manifest(tmp_path: Path, approved: list[str]) -> Path:
    """A reviewed schema 1.0 manifest approving one item per file (the corpus catalogue tests' shape)."""
    items = [
        {"id": f"item-{index}", "version": "v1", "source": "Course author", "license": "CC-BY-4.0",
         "permitted_use": "public course material", "public_service": True, "asset_filenames": [name]}
        for index, name in enumerate(approved)
    ]
    path = tmp_path / "corpus" / "public" / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": "1.0", "items": items}), encoding="utf-8")
    return path


def _asset_root(tmp_path: Path, present: list[str]) -> Path:
    """A source-asset root holding a small placeholder for each present file (no update_data/ below it)."""
    root = tmp_path / "assets"
    root.mkdir(parents=True, exist_ok=True)
    for name in present:
        (root / name).write_bytes(b"phase11 ready placeholder\n")
    return root


def _governed_ready(database_url: str, tmp_path: Path, *, approved: list[str], present: list[str], **env: str) -> tuple[dict, str]:
    """GET /ready from a fresh governed production process; returns the response and the process output."""
    base = {key: value for key, value in os.environ.items()
            if key not in {"TEST_DATABASE_URL", "ENFORCE_CORPUS_GOVERNANCE", "ENABLE_DEMO_AUTH", "ENVIRONMENT", "K_REVISION",
                           "CONFIG_PACKAGE_PATH", "SOURCE_ASSETS_ROOT", "CORPUS_MANIFEST_PATH"}}
    base.update({
        "ENVIRONMENT": "production",
        "ENFORCE_CORPUS_GOVERNANCE": "true",
        "DATABASE_URL": database_url,
        "CORPUS_MANIFEST_PATH": str(_manifest(tmp_path, approved)),
        "SOURCE_ASSETS_ROOT": str(_asset_root(tmp_path, present)),
        "GUEST_TOKEN_SECRET": SECRET,
        "ALLOWED_ORIGINS": "https://qantumlearn.academy",
        "PYTHONUNBUFFERED": "1",
        **env,
    })
    completed = subprocess.run([sys.executable, "-c", READY], cwd=API_ROOT, env=base, capture_output=True, text=True, timeout=300)
    output = completed.stdout + completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line.startswith(MARKER)]
    assert completed.returncode == 0 and len(lines) == 1, output[-2000:]
    return json.loads(lines[0][len(MARKER):]), output


def _counts(result: dict) -> tuple[int, bool, int, int]:
    body = result["body"]
    return result["status_code"], body["governance_enforced"], body["source_assets"], body["source_assets_approved"]


def test_ready_reports_equal_counts_when_no_asset_is_approved(fresh_database_url, tmp_path):
    # Today's state (D-31): nothing approved, nothing served. 0 == 0 holds, and it is vacuous.
    result, _ = _governed_ready(fresh_database_url, tmp_path, approved=[], present=BOUND_VIDEOS[:2])

    assert _counts(result) == (200, True, 0, 0)


def test_ready_reports_equal_counts_for_a_fixture_approving_k_items(fresh_database_url, tmp_path):
    approved = BOUND_VIDEOS[:3]
    # Present but not approved: served by neither count. Approved but unbound (Q-10): counted by neither.
    result, _ = _governed_ready(fresh_database_url, tmp_path, approved=[*approved, UNBOUND_VIDEO],
                                present=[*approved, BOUND_VIDEOS[3], UNBOUND_VIDEO])

    assert _counts(result) == (200, True, 3, 3)


def test_one_missing_approved_item_lowers_source_assets_only(fresh_database_url, tmp_path):
    approved = BOUND_VIDEOS[:3]
    result, _ = _governed_ready(fresh_database_url, tmp_path, approved=approved, present=approved[:2])

    assert _counts(result) == (200, True, 2, 3)


def test_ready_carries_revision_from_k_revision(fresh_database_url, tmp_path):
    result, output = _governed_ready(fresh_database_url, tmp_path, approved=[], present=[], K_REVISION="api-00042-abc")

    assert result["body"]["revision"] == "api-00042-abc"
    # A build field: the startup line carries it too (and so do the 503 bodies, which spread the same fields).
    startup = [json.loads(line) for line in output.splitlines() if line.startswith("{") and '"event": "startup"' in line]
    assert len(startup) == 1 and startup[0]["revision"] == "api-00042-abc", output[-2000:]
    unset, _ = _governed_ready(fresh_database_url, tmp_path / "unset", approved=[], present=[])
    assert unset["body"]["revision"] is None


def test_the_spec_readiness_bullet_matches_the_ready_payloads(monkeypatch):
    # revision is a build field: on /ready, its 503 bodies and the startup line. The two source-asset counts are on the
    # 200 /ready body only (the tests above); the 503 bodies and the startup line carry neither. Spec 3 says exactly that.
    from fastapi.testclient import TestClient

    import app.main as main

    class _Unavailable:
        def __enter__(self):
            raise RuntimeError("the database is unavailable")

        def __exit__(self, *exc_info):
            return False

    build = main._build_fields()
    assert "revision" in build and not {"source_assets", "source_assets_approved"} & set(build)
    monkeypatch.setattr(main, "SessionLocal", _Unavailable)
    response = TestClient(main.app).get("/ready")
    assert response.status_code == 503 and response.json()["status"] == "degraded"
    assert "revision" in response.json() and not {"source_assets", "source_assets_approved"} & set(response.json())
    spec = (REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md").read_text(encoding="utf-8")
    bullet = spec.split("- **Readiness (design E15, G6; C6, C8).**", 1)[1].split("\n", 1)[0]
    assert "`/ready`, its 503 bodies and the startup line carry `revision` (K_REVISION)." in bullet
    assert "The 200 `/ready` body alone carries `source_assets_approved`, beside `source_assets`" in bullet
    assert "the 503 bodies and the startup line carry neither count" in bullet
