"""Guard the duration and cancellation policy of the jobs in ci.yml without running them."""

from pathlib import Path

import yaml


CI = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci.yml"


def test_every_ci_job_has_a_bounded_timeout():
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    limits = {name: job.get("timeout-minutes") for name, job in jobs.items()}
    for name, minutes in limits.items():
        assert type(minutes) is int and 0 < minutes <= 100, name
    # A new job needs an explicit budget. Keep the three existing limits and both long API runs.
    assert limits == {
        "api-and-evaluation": 100,
        "api-image-boundary-scan": 20,
        "api-postgres-driver": 100,
        "api-postgres": 10,
        "frontend": 20,
        "frontend-browser": 45,
        "frontend-browser-record": 10,
        "requirements-lock": 20,
        "release-artifacts": 30,
    }


def test_only_runs_for_the_same_pull_request_can_cancel_each_other():
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    # On the default PR events ref is refs/pull/<number>/merge. Even pending push runs
    # can replace each other in a shared group, so each push needs its own run ID.
    assert workflow["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.event_name }}-"
                 "${{ github.event_name == 'pull_request' && github.ref || github.run_id }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    for name, job in workflow["jobs"].items():
        assert "concurrency" not in job, name


def test_a_cancelled_or_failed_driver_cannot_pass_the_required_postgres_check():
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    drivers = jobs["api-postgres-driver"]
    gate = jobs["api-postgres"]
    for job in (drivers, gate):
        assert "continue-on-error" not in job
        assert all("continue-on-error" not in step for step in job["steps"])
    assert drivers["strategy"] == {"fail-fast": False, "matrix": {"driver": ["psycopg", "pg8000"]}}
    assert gate["needs"] == ["api-postgres-driver"] and gate["if"] == "always()"
    assert gate["steps"] == [{"run": 'test "${{ needs.api-postgres-driver.result }}" = "success"'}]
