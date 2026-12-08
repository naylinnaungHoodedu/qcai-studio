"""Phase 11 slice 11-C (design E8-E10, plan C3): the frontend-browser CI job, read from ci.yml.

The job builds the frontend as the image ships it, starts it and a local API, and runs the six browser runners of
apps/frontend/scripts (Lighthouse metrics, the user flow, the web-vitals check (plan C4) and the layout check (plan
C7); axe and the scripted keyboard walk) in two matrix parts. Since plan C10 every audit gates its step; the job is
not a required check (DI-188). These tests read the workflow and the runner sources only: no workflow runs, no
browser starts and no network is used.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
import shlex

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
FRONTEND = REPO_ROOT / "apps" / "frontend"
SCRIPTS = FRONTEND / "scripts"
CONFIG = REPO_ROOT / "apps" / "api" / "app" / "core" / "config.py"

JOB = "frontend-browser"
# Plan C11 (PD-111): the job that joins both parts' reports into the dated record.
RECORD_JOB = "frontend-browser-record"
API_BASE = "http://127.0.0.1:8000"
SITE = "http://localhost:3000"
OUT = '"$RUNNER_TEMP/browser-audit"'
REQUIRED = ("api-and-evaluation", "api-postgres", "frontend")
# The six runners, by the npm script each audit step calls, and the part that runs it.
RUNNER_SCRIPTS = {
    "test:lighthouse": ("lab", "run-lighthouse-audit.mjs"),
    "test:flow": ("lab", "run-lighthouse-flow.mjs"),
    "test:axe": ("a11y", "run-axe-audit.mjs"),
    "test:keyboard": ("a11y", "run-keyboard-walk.mjs"),
    "test:vitals": ("lab", "run-vitals-check.mjs"),
    "test:layout": ("lab", "run-layout-check.mjs"),
}
# The audit-only limits (plan C3): the per-address limits of the API settings a CI client would meet (F25).
AUDIT_LIMITS = {
    "SEARCH_RATE_LIMIT": "1000/minute",
    "QA_ASK_RATE_LIMIT": "1000/minute",
    "ASSISTANT_CHAT_RATE_LIMIT": "1000/minute",
    "PUBLIC_WEB_VITALS_RATE_LIMIT": "1000/minute",
    "PUBLIC_WEB_VITALS_BUDGET_RATE_LIMIT": "1000/minute",
    "SUPPORT_REQUEST_RATE_LIMIT": "1000/minute",
}
RESOLVER_RULE = "--host-resolver-rules=MAP qantumlearn.academy ~NOTFOUND, MAP *.qantumlearn.academy ~NOTFOUND"
# Plan C10: each audit step runs in its part unless the run was cancelled, so every audit writes its report even after an
# earlier audit failed the job.
AUDIT_IF = "${{{{ !cancelled() && matrix.part == '{part}' }}}}"


def _jobs() -> dict:
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _steps(job: dict | None = None) -> list[dict]:
    return (job or _jobs()[JOB])["steps"]


def _runs(job: dict | None = None) -> list[str]:
    return [str(step.get("run", "")).strip() for step in _steps(job)]


def _audit_steps(job: dict | None = None) -> list[dict]:
    """The steps that call one of the six runner scripts (each through npm run)."""
    return [step for step in _steps(job) if re.match(r"npm run test:(?:lighthouse|flow|axe|keyboard|vitals|layout)\b", str(step.get("run", "")))]


def _build_step(job: dict | None = None) -> dict:
    found = [step for step in _steps(job) if str(step.get("run", "")).strip() == "npm run build"]
    assert len(found) == 1, found
    return found[0]


def _server_step(job: dict | None = None) -> dict:
    found = [step for step in _steps(job) if "node .next/standalone/server.js" in str(step.get("run", ""))]
    assert len(found) == 1, found
    return found[0]


def _api_step(job: dict | None = None) -> dict:
    found = [step for step in _steps(job) if "uvicorn app.main:app" in str(step.get("run", ""))]
    assert len(found) == 1, found
    return found[0]


def _source(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def test_both_api_bases_are_set_on_build_and_start():
    for step in (_build_step(), _server_step()):
        env = step.get("env") or {}
        assert env.get("API_BASE_URL") == API_BASE and env.get("NEXT_PUBLIC_API_BASE_URL") == API_BASE, step
        assert env.get("ENABLE_DEMO_AUTH") == "false" and env.get("NEXT_PUBLIC_ENABLE_DEMO_AUTH") == "false", step
        assert step.get("working-directory") == "apps/frontend"
    server = _server_step()
    # The standalone server as the image runs it: public and the static files copied beside server.js, port 3000.
    assert _runs().index(str(server["run"]).strip()) > _runs().index("npm run build")
    script = str(server["run"])
    assert "cp -r public .next/standalone/public" in script and "cp -r .next/static .next/standalone/.next/static" in script
    assert server["env"]["NODE_ENV"] == "production" and server["env"]["PORT"] == "3000"
    assert f"curl -fsS {SITE}/health" in script
    # Every audit reads the site at http://localhost:3000 (a trustworthy origin, F21) and the API at its local base.
    for step in _audit_steps():
        argv = shlex.split(str(step["run"]))
        assert argv[argv.index("--base-url") + 1] == SITE and argv[argv.index("--api-url") + 1] == API_BASE, step["run"]


def test_the_build_id_is_ci_and_the_head_commit():
    job = _jobs()[JOB]
    # The pull request head, or the pushed commit: never the merge ref GitHub builds for a pull request.
    assert job["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert _build_step()["env"]["NEXT_PUBLIC_BUILD_SHA"] == "ci-${{ env.HEAD_SHA }}"
    assert "NEXT_PUBLIC_BUILD_SHA" not in (_server_step().get("env") or {})
    for step in _audit_steps():
        argv = shlex.split(str(step["run"]).replace('"ci-$HEAD_SHA"', "ci-HEAD"))
        assert argv[argv.index("--commit") + 1] == "ci-HEAD", step["run"]
        assert argv[argv.index("--env") + 1] == "ci", step["run"]
    assert "github.sha" not in yaml.safe_dump(_steps())


def test_every_browser_command_carries_the_resolver_rule():
    # No step starts a browser itself; each audit step is one of the six runner scripts, and every runner launches
    # Chrome through audit-browser.mjs, whose one launch passes CHROME_FLAGS, which carry the resolver rule (E9).
    for run in _runs():
        assert not re.search(r"\b(?:google-chrome|chromium|chrome-launcher|npx)\b|node_modules/\.bin", run), run
    package = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
    audits = _audit_steps()
    assert sorted(re.match(r"npm run (test:\w+)", str(step["run"]))[1] for step in audits) == sorted(RUNNER_SCRIPTS)
    for step in audits:
        script = re.match(r"npm run (test:\w+)", str(step["run"]))[1]
        part, runner = RUNNER_SCRIPTS[script]
        assert step["if"] == AUDIT_IF.format(part=part), step
        assert package["scripts"][script] == f"node ./scripts/{runner}", script
        source = _source(runner)
        assert "launchAuditChrome()" in source and "chromeLauncher" not in source and "puppeteer.launch" not in source, runner
    browser = _source("audit-browser.mjs")
    assert browser.count("chromeLauncher.launch(") == 1 and "chromeLauncher.launch({ chromeFlags: [...CHROME_FLAGS] })" in browser
    lib = _source("audit-lib.mjs")
    rule = re.search(r'export const RESOLVER_RULE = "([^"]+)";', lib)[1]
    assert f"--host-resolver-rules={rule}" == RESOLVER_RULE
    assert re.search(r"export const CHROME_FLAGS = Object\.freeze\(\[[^\]]*`--host-resolver-rules=\$\{RESOLVER_RULE\}`\]\);", lib)
    # The lab part's Lighthouse metrics mode is the PD-107 measurement; the flow runs in the same part.
    lab = [step for step in audits if step["if"] == AUDIT_IF.format(part="lab")]
    assert "--mode=metrics" in str(lab[0]["run"])


def test_the_job_uploads_every_report_with_if_always_and_90_days():
    steps = _steps()
    for step in _audit_steps():
        argv = str(step["run"])
        assert f"--out {OUT}" in argv, argv
    uploads = [step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    upload = uploads[0]
    assert upload["if"] == "always()" and steps.index(upload) == len(steps) - 1
    assert upload["with"] == {"name": "browser-audit-${{ matrix.part }}", "path": "${{ runner.temp }}/browser-audit",
                              "if-no-files-found": "warn", "retention-days": 90}
    digests = [step for step in steps if str(step.get("run", "")).startswith("sha256sum")]
    assert len(digests) == 1 and digests[0]["if"] == "always()" and steps.index(digests[0]) < steps.index(upload)
    # Every runner writes inside --out only (plan C2; audit-tooling.integration.test.ts holds the source contract).
    for _part, runner in RUNNER_SCRIPTS.values():
        assert "writeReport(options.out, " in _source(runner), runner


def test_the_job_is_not_required_and_no_required_job_needs_it():
    jobs = _jobs()
    job = jobs[JOB]
    assert job["strategy"] == {"fail-fast": False, "matrix": {"part": ["lab", "a11y"]}}
    assert job["timeout-minutes"] == 45 and job["name"] == "frontend-browser (${{ matrix.part }})"
    assert "needs" not in job and "continue-on-error" not in job
    # Only the record job needs it (plan C11), and no job needs the record job.
    for name, other in jobs.items():
        needs = other.get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        assert JOB not in needs or name == RECORD_JOB, name
        assert RECORD_JOB not in needs, name
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    header = text.split(f"\n  {JOB}:\n", 1)[0].rsplit("\n\n", 1)[1]
    assert header.startswith("  # Phase 11 (web quality):")
    assert "not a required check (P1-D-12 names api-and-evaluation, api-postgres and frontend)" in " ".join(
        line.strip().lstrip("# ") for line in header.splitlines())
    # It stands after the frontend job, followed by its record job and then requirements-lock, outside every other job.
    order = list(jobs)
    assert order.index(JOB) == order.index("frontend") + 1 and order.index(RECORD_JOB) == order.index(JOB) + 1
    assert order.index("requirements-lock") == order.index(RECORD_JOB) + 1
    assert set(REQUIRED) <= set(jobs) and RECORD_JOB not in REQUIRED


def test_the_record_job_joins_both_parts_into_one_dated_record():
    # Plan C11 (PD-111): after both parts, also after a red run, one job joins their reports into
    # YYYY-MM-DD_<sha7>_ci.json, prints its sha256 and keeps it 90 days. It installs nothing.
    job = _jobs()[RECORD_JOB]
    assert job["needs"] == JOB and job["if"] == "${{ !cancelled() }}" and job["timeout-minutes"] == 10
    assert job["env"] == {"HEAD_SHA": "${{ github.event.pull_request.head.sha || github.sha }}",
                          "JOB_RESULT": "${{ needs.frontend-browser.result }}"}
    assert "strategy" not in job and "continue-on-error" not in job and "permissions" not in job
    steps = job["steps"]
    assert [str(step.get("uses", "")).split("@")[0] for step in steps] == [
        "actions/checkout", "actions/setup-node", "actions/download-artifact", "actions/download-artifact", "", "",
        "actions/upload-artifact"]
    assert steps[1]["with"] == {"node-version": "24"}
    assert [step["with"] for step in steps[2:4]] == [
        {"name": f"browser-audit-{part}", "path": f"${{{{ runner.temp }}}}/browser-audit/{part}"} for part in ("lab", "a11y")]
    build = steps[4]
    assert build["working-directory"] == "apps/frontend" and "if" not in build
    argv = shlex.split(str(build["run"]))
    assert argv[:2] == ["node", "scripts/build-ci-record.mjs"]
    assert dict(zip(argv[2::2], argv[3::2])) == {
        "--reports": "$RUNNER_TEMP/browser-audit", "--commit": "$HEAD_SHA", "--checkout": "$(git rev-parse HEAD)",
        "--run-id": "$GITHUB_RUN_ID", "--run-attempt": "$GITHUB_RUN_ATTEMPT", "--result": "$JOB_RESULT",
        "--out": "$RUNNER_TEMP/browser-audit-record"}
    assert steps[5] == {"if": "always()", "run": 'sha256sum "$RUNNER_TEMP"/browser-audit-record/*_ci.json || true'}
    assert steps[6]["if"] == "always()" and steps[6]["with"] == {
        "name": "browser-audit-record", "path": "${{ runner.temp }}/browser-audit-record", "if-no-files-found": "warn",
        "retention-days": 90}
    assert not any(re.search(r"\b(npm|pip|python)\b", str(step.get("run", ""))) for step in steps)
    # The script reads node built-ins and the two audit modules only.
    record = _source("build-ci-record.mjs") + _source("audit-record.mjs")
    imports = set(re.findall(r'^import .* from "([^"]+)";$', record, re.M))
    assert imports == {"node:crypto", "node:fs", "node:path", "./a11y-routes.mjs", "./audit-lib.mjs", "./audit-record.mjs"}


def test_audit_limits_are_set_only_on_the_audit_api_step():
    api = _api_step()
    env = api["env"]
    assert {name: env[name] for name in AUDIT_LIMITS} == AUDIT_LIMITS
    assert env["ENVIRONMENT"] == "development" and env["DATABASE_URL"] == "sqlite:///${{ runner.temp }}/audit-api.db"
    assert api["working-directory"] == "apps/api"
    assert "--host 127.0.0.1 --port 8000" in str(api["run"]) and "curl -fsS http://127.0.0.1:8000/health" in str(api["run"])
    # No other step of any workflow sets them, and no job-level environment does.
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            assert not set(AUDIT_LIMITS) & set(job.get("env") or {}), (path.name, name)
            for step in job.get("steps", []):
                if path.name == "ci.yml" and name == JOB and step == api:
                    continue
                assert not set(AUDIT_LIMITS) & set(step.get("env") or {}), (path.name, name, step)
                assert not any(limit in str(step.get("run", "")) for limit in AUDIT_LIMITS), (path.name, name, step)
    # The limits change refusal thresholds in this job only: the settings' own defaults are as the API ships them.
    config = CONFIG.read_text(encoding="utf-8")
    for setting, default in (("search_rate_limit", "10/minute"), ("qa_ask_rate_limit", "5/minute"),
                             ("assistant_chat_rate_limit", "8/minute"), ("public_web_vitals_rate_limit", "120/minute"),
                             ("public_web_vitals_budget_rate_limit", "30/minute"), ("support_request_rate_limit", "5/hour")):
        assert f'    {setting}: str = "{default}"' in config, setting


def test_the_guest_secret_is_generated_at_run_time():
    steps = _steps()
    made = [step for step in steps if "GUEST_TOKEN_SECRET" in str(step.get("run", ""))]
    assert len(made) == 1
    script = str(made[0]["run"])
    assert "secrets.token_hex(32)" in script and 'echo "::add-mask::$secret"' in script
    assert 'echo "GUEST_TOKEN_SECRET=$secret" >> "$GITHUB_ENV"' in script
    lines = [line.strip() for line in script.strip().splitlines()]
    assert lines.index('echo "::add-mask::$secret"') < lines.index('echo "GUEST_TOKEN_SECRET=$secret" >> "$GITHUB_ENV"')
    # Made before the API and the server start; never a literal in any environment of any workflow, never in a path
    # that is uploaded.
    assert steps.index(made[0]) < steps.index(_api_step()) < steps.index(_server_step())
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            for scope in [job, *job.get("steps", [])]:
                assert "GUEST_TOKEN_SECRET" not in (scope.get("env") or {}), (path.name, name)
    assert "secret" not in str(steps[-1]["with"]["path"]).lower()


def test_the_job_installs_no_browser_and_no_package_outside_npm_ci_and_the_lock():
    runs = _runs()
    assert runs.count("npm ci") == 1
    installs = [run for run in runs if re.search(r"\b(?:pip|npm|apt|apt-get|yarn|pnpm|brew|snap)\b\s+(?:install|i|add)\b", run)]
    assert installs == ["python -m pip install pip==26.3", "python -m pip install --require-hashes --no-deps -r apps/api/requirements.lock"]
    assert runs.index("python -m pip check") == runs.index(installs[1]) + 1
    for run in runs:
        for forbidden in ("npx", "puppeteer browsers", "playwright", "@puppeteer/browsers", "requirements-dev", "pytest", "apt-get",
                          "CHROME_PATH", "check_sbom.py", "docker"):
            assert forbidden not in run, (forbidden, run)
    uses = [str(step.get("uses", "")).split("@", 1)[0] for step in _steps() if step.get("uses")]
    assert uses == ["actions/checkout", "actions/setup-python", "actions/setup-node", "actions/upload-artifact"]
    setup_node = next(step for step in _steps() if str(step.get("uses", "")).startswith("actions/setup-node@"))
    assert setup_node["with"]["node-version"] == "24"


def test_report_only_is_absent():
    # Plan C10 (the gate): no audit step carries --report-only, so a finding fails its step and the job. Each runner
    # still exits 1 on a failure and 0 only when its summary passes; --report-only stays a local option of the runners.
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "--report-only" not in workflow
    audits = _audit_steps()
    assert len(audits) == 6
    for step in audits:
        assert "--report-only" not in shlex.split(str(step["run"]).replace(OUT, "OUT").replace('"ci-$HEAD_SHA"', "ci-HEAD")), step
        assert step["if"] in {AUDIT_IF.format(part="lab"), AUDIT_IF.format(part="a11y")}, step
    for _, runner in RUNNER_SCRIPTS.values():
        source = _source(runner)
        assert source.count("options.reportOnly ? 0 : 1)") == 1, runner
        assert re.search(r"process\.exit\((?:summary\.ok|ok) \|\| options\.reportOnly \? 0 : 1\);", source), runner


def test_no_audit_step_is_retried_or_continues_on_error():
    # Lead finding L81-1 (PR #81): the lab gate's answer to a slower host is the calibrated multiplier, never a retry.
    # No step of the browser job or its record job continues on error, each runner script runs in exactly one step,
    # once, with no shell loop or second attempt around it; the PD-107 bounds live in audit-lib.mjs (LAB_BUDGET,
    # audit-tooling.integration.test.ts) and no step overrides them.
    jobs = _jobs()
    for name in (JOB, RECORD_JOB):
        for step in jobs[name]["steps"]:
            assert "continue-on-error" not in step, (name, step.get("name") or step.get("run"))
    audits = _audit_steps()
    for script in RUNNER_SCRIPTS:
        steps = [step for step in audits if str(step["run"]).startswith(f"npm run {script} ")]
        assert len(steps) == 1, script
        run = str(steps[0]["run"])
        assert run.count("npm run ") == 1 and "\n" not in run.strip(), run
        assert not re.search(r"\|\||&&|;|\b(?:for|while|until|retry|rerun|attempt)\b|--(?:runs|budget|lcp|tbt|cls)\b", run), run
