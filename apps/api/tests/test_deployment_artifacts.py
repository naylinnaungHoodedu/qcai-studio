from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.services.text_utils import truncate_display_excerpt


REPO_ROOT = Path(__file__).resolve().parents[3]
API_ROOT = REPO_ROOT / "apps" / "api"


def _read_text(relative_path: str) -> str:
    return (REPO_ROOT / relative_path).read_text(encoding="utf-8")


def _run_worker_entrypoint(module_name: str, timeout: float = 6) -> tuple[bool, str]:
    # The long-running workers loop until stopped, so a short timeout ends them; a one-shot job passes a bound it must finish within.
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, "-m", module_name],
            cwd=API_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            timeout=timeout,
        )
        return False, completed.stdout
    except subprocess.TimeoutExpired as exc:
        # TimeoutExpired keeps captured output as bytes even when text=True (POSIX).
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return True, output


def test_worker_entrypoints_start_cleanly():
    # Each worker logs its start as one JSON line: a constant message, the worker's name in a field (Phase 11 design E18).
    for worker in ("ingestion", "rag", "analytics"):
        timed_out, output = _run_worker_entrypoint(f"app.workers.{worker}")
        assert "Traceback" not in output
        started = [json.loads(line) for line in output.splitlines() if line.startswith("{") and '"worker.starting"' in line]
        assert timed_out or [(entry["message"], entry["worker"]) for entry in started] == [("Worker starting", worker)]


def test_seed_demo_worker_exits_cleanly():
    # seed_demo is a one-shot job that must exit by itself: its bound is generous, because its cold start (the database and
    # Cloud SQL connector imports) alone takes about 4 s on the Windows workstation, where 6 s timed it out spuriously. A
    # hang still fails.
    timed_out, output = _run_worker_entrypoint("app.workers.seed_demo", timeout=60)

    assert timed_out is False
    assert "Traceback" not in output
    assert "seed_demo completed:" in output


def test_release_support_scripts_are_present():
    hydrate_script = _read_text("hydrate-assets.sh")
    package_release = _read_text("tools/package_release.py")

    assert "git lfs install" in hydrate_script
    assert "git lfs pull" in hydrate_script
    assert "git lfs ls-files" in hydrate_script
    # Slice 11-D (PD-120): the packager builds one code-only zip of the tracked allow-listed files, its tag from --tag
    # or the tag ref; the hydration script stays for clones, and releases carry no media and no Git LFS payloads.
    assert '"ls-files", "-z"' in package_release and "-code.zip" in package_release
    assert "part1-app-docs-media.zip" not in package_release and 'RELEASE_TAG = "v1.0.0"' not in package_release
    assert '"lfs"' not in package_release


@pytest.mark.release_artifacts
def test_release_artifacts_exist_and_describe_seeded_demo_transparency():
    # Slice 11-D (PD-120): one code-only zip, its CycloneDX SBOM, its unsigned in-toto statement, the notes and
    # SHA256SUMS.txt, read by name pattern (the tag comes from the ref).
    dist_release = REPO_ROOT / "dist" / "release"
    (code_zip,) = sorted(dist_release.glob("qcai-studio-*-code.zip"))
    tag = code_zip.name[len("qcai-studio-"):-len("-code.zip")]
    sbom = dist_release / f"qcai-studio-{tag}-code.cdx.json"
    provenance = dist_release / f"qcai-studio-{tag}-provenance.intoto.json"
    release_notes = dist_release / f"RELEASE_NOTES_{tag}.md"
    checksums = dist_release / "SHA256SUMS.txt"

    assert sbom.exists() and provenance.exists() and release_notes.exists() and checksums.exists()

    release_notes_text = release_notes.read_text(encoding="utf-8")
    checksums_text = checksums.read_text(encoding="utf-8")

    assert "Seeded demo activity" in release_notes_text
    assert "fictional audit personas" in release_notes_text
    assert "Code only; media are not released." in release_notes_text
    assert "hydrate-assets.sh" not in release_notes_text
    assert all(path.name in checksums_text for path in (code_zip, sbom, provenance, release_notes))


def test_readme_documents_demo_seed_files_ethics_and_release_paths():
    readme = _read_text("README.md")

    assert "### Ethical Transparency Addendum (2026-04-09)" in readme
    assert "Production instances start empty and grow organically" in readme
    assert "### Demo Seeding for Immediate Evaluation" in readme
    assert "seeds/demo/routing-rescue-submission.json" in readme
    assert "seeds/demo/builder-map-hybrid-loop.json" in readme
    assert "seeds/demo/arena-match-log.json" in readme
    assert "Roadmap to Full Academy (v2-Q3 2026)" in readme
    assert "dist/release/qcai-studio-<tag>-code.zip" in readme
    assert "dist/release/qcai-studio-<tag>-code.cdx.json" in readme
    assert "dist/release/qcai-studio-<tag>-provenance.intoto.json" in readme
    assert "dist/release/RELEASE_NOTES_<tag>.md" in readme
    assert "dist/release/SHA256SUMS.txt" in readme
    assert "part1-app-docs-media" not in readme and "media are not released" in readme
    # The packager has no media approval gate (PD-120): the register check is its precondition.
    assert "refuses to package while any curated asset is unapproved" not in readme
    assert "a code-only release ships no media, so it needs no media approval" in readme


def test_k8s_manifests_use_artifact_registry_images():
    expected_api_image = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo/qcai-api:latest"
    expected_frontend_image = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo/qcai-frontend:latest"

    api_manifest = _read_text("infra/k8s/api-deployment.yaml")
    frontend_manifest = _read_text("infra/k8s/frontend-deployment.yaml")
    workers_manifest = _read_text("infra/k8s/workers.yaml")

    assert "PROJECT_ID" not in api_manifest
    assert "PROJECT_ID" not in frontend_manifest
    assert "PROJECT_ID" not in workers_manifest
    assert expected_api_image in api_manifest
    assert expected_frontend_image in frontend_manifest
    assert expected_api_image in workers_manifest


def test_k8s_database_url_moves_to_secret_example():
    configmap = _read_text("infra/k8s/configmap.yaml")
    secret_example = _read_text("infra/k8s/secret.example.yaml")

    assert "DATABASE_URL" not in configmap
    assert "change-me" not in configmap
    assert 'DATABASE_URL: "postgresql+psycopg://qcai:replace-me@cloudsql/qcai_prod"' in secret_example


def test_api_cloud_run_example_disables_demo_auth_and_documents_secret_injection():
    api_env_example = _read_text("infra/cloudrun/api-production.env.example.yaml")

    assert 'ENVIRONMENT: "production"' in api_env_example
    assert 'ENABLE_DEMO_AUTH: "false"' in api_env_example
    assert "OPENAI_API_KEY" in api_env_example
    assert "PINECONE_API_KEY" in api_env_example


def test_display_excerpt_cleanup_removes_inline_reference_artifacts():
    raw_text = (
        "routing bottlenecks persist.1 Hybrid quantum-classical workflows can narrow the executable search space "
        "while keeping classical control in the loop. Edited by Shaukat Ali, Francisco Chicano, and Alberto Moraglio."
    )

    excerpt = truncate_display_excerpt(raw_text, 120)

    assert ".1" not in excerpt
    assert excerpt.startswith("Hybrid quantum-classical workflows")
    assert "Edited by Shaukat Ali" not in excerpt


def test_display_excerpt_cleanup_repairs_common_mojibake():
    raw_text = (
        "Quantum phenomena\u00e2\u0080\u0094such as superposition and "
        "entanglement\u00e2\u0080\u0094can support richer representations."
    )

    excerpt = truncate_display_excerpt(raw_text, 160)

    assert "\u00e2\u0080" not in excerpt
    assert "Quantum phenomena—such as superposition and entanglement—can support richer representations." == excerpt


def test_curated_transcript_copy_is_public_safe():
    transcripts_source = _read_text("apps/api/app/services/transcripts_legacy_curated.py")

    assert "local development" not in transcripts_source
    assert "Full transcript alignment can replace this field later." not in transcripts_source
    assert "curated_chapter_summary" in transcripts_source
