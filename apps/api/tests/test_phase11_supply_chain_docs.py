"""Slice 11-E's documents (Phase 11 design E17f, E25; build plan C9, C11, C13). Offline; reads tracked docs only.

The recovery plan and execute examples repoint a bound image without an exception. The approved archive
fallback adds both flags to the same commands. Parse both forms with deploy_by_digest's own parser.

docs/security/threat-model.md's supply-chain row states the controls in place and the ones that wait on OD-3, and
infra/cloudrun/deployment.md's "### Supply chain" subsection (inside 11-A's operations-core section) states the pin rule,
the refresh path, the provenance gate with its refusal reasons and exit code read from the script, the result contract,
the owner exception and the recorded refusal; sections 1 to 3 carry the commands, flags and inputs the scripts require.
"""

import importlib.util
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[3]
DR_RUNBOOK = REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md"
DEPLOYMENT = REPO_ROOT / "infra" / "cloudrun" / "deployment.md"
OWNER_FLAGS = "--allow-unbound-provenance --owner-exception <incident reference>"
THREAT_MODEL = REPO_ROOT / "docs" / "security" / "threat-model.md"
OPERATIONS_HEADING = "## Phase 11 operations core (slice 11-A): defaults, refusals, start-up and rollback\n"
SUPPLY_CHAIN_HEADING = "### Supply chain\n"
RELEASE_FLAGS = "--allow-unbound-provenance --owner-exception <owner approval reference>"
# A positive claim that signatures verify: "signatures verify", "signature is verified", "verified signatures", ...
# ("signatures: not verified" and "signatures are not verified" do not match).
SIGNATURE_CLAIM = re.compile(
    r"\bsignatures? (?:are |is |were |was |have been |has been )?(?:verified|verify|verifies|checked)\b|\bverified signatures?\b",
    re.IGNORECASE,
)


def _deploy_module():
    spec = importlib.util.spec_from_file_location("deploy_by_digest_for_docs", REPO_ROOT / "scripts" / "deploy_by_digest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record_module():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location("deployment_record_for_docs", REPO_ROOT / "scripts" / "deployment_record.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts"))
    return module


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _supply_chain_row() -> str:
    (row,) = [line for line in _text(THREAT_MODEL).splitlines() if line.startswith("| Supply chain |")]
    return row


def _supply_chain_section() -> str:
    operations = _text(DEPLOYMENT).split(OPERATIONS_HEADING, 1)[1].split("\n## ", 1)[0]
    return operations.split(SUPPLY_CHAIN_HEADING, 1)[1]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _filled(command: str) -> list[str]:
    """A runbook command with its placeholders filled by synthetic values, as argv after the script path."""
    values = {"<serving commit>": "1" * 40, "<commit>": "1" * 40, "<serving digest>": "sha256:" + "a" * 64,
              "<digest>": "sha256:" + "a" * 64, "<project>": "example-project", "<restored-instance>": "qcai-db-restored",
              "<instance>": "qcai-db-restored", "<incident reference>": "INC-2026-12-01",
              "<owner approval reference>": "INC-2026-12-01", "<api result file>": "api-provenance.json",
              "<frontend result file>": "frontend-provenance.json"}
    for placeholder, value in values.items():
        command = command.replace(placeholder, value)
    assert "<" not in command, command
    return command.split("python scripts/deploy_by_digest.py ", 1)[1].split()


def test_dr_repoint_line_carries_the_owner_exception_flags():
    deploy = _deploy_module()
    text = DR_RUNBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    repoint = text.split("## Repoint\n", 1)[1].split("\n## ", 1)[0]
    commands = [line.strip() for line in repoint.splitlines() if line.startswith("python scripts/deploy_by_digest.py ")]
    # Recovery appends the archive flags to each literal command. A trailing comment swallows them.
    assert all("#" not in line for line in commands)
    deployment = _text(DEPLOYMENT).split("## Phase 11: disaster recovery and the migrations in the image (slice 11-A)\n", 1)[1].split("\n## ", 1)[0]
    (line,) = [line for line in deployment.splitlines() if "--update-env CLOUD_SQL_CONNECTION_NAME=" in line]
    (plan,) = re.findall(r"`(python scripts/deploy_by_digest\.py [^`]+)`", line)
    assert len(commands) == 2 and commands[1] == commands[0] + " --execute --no-pin"
    for doc, examples in ((repoint, commands), (line, [plan])):
        assert "bound image" in doc and "without an exception" in doc
        assert "Only for an approved archive" in doc and doc.count(OWNER_FLAGS) == 1
        for command in examples:
            assert "--update-env CLOUD_SQL_CONNECTION_NAME=" in command
            bound = deploy.build_parser().parse_args(_filled(command))
            assert not bound.allow_unbound_provenance and bound.owner_exception is None
            assert bound.execute == ("--execute" in command) and bound.no_pin == bound.execute
            archive = deploy.build_parser().parse_args(_filled(f"{command} {OWNER_FLAGS}"))
            assert (archive.allow_unbound_provenance, archive.owner_exception) == (True, "INC-2026-12-01")
            assert deploy.OWNER_EXCEPTION_PATTERN.fullmatch(archive.owner_exception)
    assert "passes the provenance gate of every deploy" in line
    prose = _flat(repoint)
    for needed in ("The repoint passes the same provenance gate as every deploy", "archive_source",
                   '"commit binding unverified", which is never a pass', "A refusal exits 3 before any deploy command",
                   "recorded before any retry"):
        assert needed in prose, needed


# --- C11: the threat model's supply-chain row and deployment.md's supply-chain subsection ---


def test_threat_model_names_the_hashed_python_lock_built_under_p2_12_d_11():
    # OD-5 option (a), pip only, was built (P2-12-D-11), so the row names each lock as it exists, never a generic
    # "locked dependencies" claim, and the lock it names is the one the API image installs with --require-hashes.
    row = _supply_chain_row()
    assert "locked dependencies" not in row.lower()
    in_place = row.split("In place:", 1)[1].split("Not yet in place:", 1)[0]
    for needed in ("`apps/frontend/package-lock.json`, integrity hashes", "`apps/api/requirements.lock`",
                   "`--require-hashes --no-deps` then `pip check`", "OD-5 option (a), pip only, P2-12-D-11",
                   "options (b) and (c) stay the owner's"):
        assert needed in in_place, needed
    dockerfile = _text(REPO_ROOT / "apps" / "api" / "Dockerfile")
    assert "RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock\nRUN pip check\n" in dockerfile
    assert (REPO_ROOT / "apps" / "api" / "requirements.lock").read_text(encoding="utf-8").count("--hash=sha256:") > 0
    assert (REPO_ROOT / "apps" / "frontend" / "package-lock.json").read_text(encoding="utf-8").count('"integrity": "sha512-') > 0


def test_threat_model_names_the_unmet_controls_with_their_decisions():
    row = _supply_chain_row()
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    assert len(cells) == 4 and cells[0] == "Supply chain", cells
    in_place, not_yet = cells[2].split("In place:", 1)[1].split("Not yet in place:", 1)
    # A bound source does not establish that signatures were checked.
    for needed in ("trigger-built", "binding: bound", "2026-12-24T070052Z_563573_0000.json",
                   "archive_source", '"commit binding unverified", never a pass'):
        assert needed in in_place, needed
    assert "every current build is an uploaded archive" not in row and "builder id" in in_place
    for needed in ("signature verification of provenance or image (OD-3)",
                   "image OS-package SBOM and an image vulnerability scan (OD-3)",
                   "raw provenance document of the serving digests is still needed (D-05, DI-170)",
                   "effect of `VERIFIED` and of the step-image digests needs approved build evidence (D-05, DI-171)"):
        assert needed in not_yet, needed
    # What is in place is what the code has: the checker, the proof, the audits, the SBOM check, VERIFIED and the gate.
    for needed in ("`scripts/check_supply_chain_pins.py --check`", "`git ls-remote`", "`--prove`", "`npm audit --omit=dev --audit-level=high`",
                   "`scripts/check_sbom.py`", "`requestedVerifyOption: VERIFIED`", "`scripts/deploy_by_digest.py`", "exits 3"):
        assert needed in in_place, needed
    assert "signature" not in in_place.lower() and "image/SBOM evidence" not in row
    deploy = _deploy_module()
    assert deploy.PROVENANCE_REFUSED == 3
    for name in ("test_supply_chain_pins.py", "test_check_sbom.py", "test_deployment_pipeline.py", "test_phase11_supply_chain_docs.py"):
        assert f"`{name}`" in cells[3] and (REPO_ROOT / "apps" / "api" / "tests" / name).is_file(), name


def test_deployment_md_names_every_refusal_reason_and_the_exit_code():
    deploy = _deploy_module()
    record = _record_module()
    section = _flat(_supply_chain_section())
    for reason in deploy.REFUSAL_REASONS:
        assert section.count(f"`{reason}`") >= 1, reason
    assert f"one of {['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight'][len(deploy.REFUSAL_REASONS)]} reasons" in section
    assert f"A refusal prints `refused: provenance (<reason>)` and exits {deploy.PROVENANCE_REFUSED}, with no deploy command built." in section
    assert "refused: provenance (" in (REPO_ROOT / "scripts" / "deploy_by_digest.py").read_text(encoding="utf-8")
    # The result contract: every key the script writes, and every value of its enumerations, as the record checks them.
    result = deploy.provenance_result("sha256:" + "a" * 64, "1" * 40, None, None)
    contract = section.split("**The result.**", 1)[1].split("**Owner exception.**", 1)[0]
    for key in result:
        assert f"`{key}`" in contract, key
    assert set(result) == set(record.PROVENANCE_RESULT_KEYS)
    for value in (*record.VERIFICATIONS, *record.BINDINGS, record.SIGNATURE_NOT_VERIFIED):
        assert f"`{value}`" in contract, value
    assert deploy.REFUSAL_REASONS == record.REFUSAL_REASONS
    # The read is marked a cloud read, with the verb the script runs.
    read = next(line for line in _supply_chain_section().splitlines() if line.startswith("gcloud "))
    assert read.endswith("# cloud read") and "artifacts docker images describe <image>@<digest>" in read and "--show-provenance --format=json" in read


def test_deployment_md_requires_a_recorded_refusal_before_any_retry(monkeypatch, capsys):
    deploy = _deploy_module()
    section = _supply_chain_section()
    rule = _flat(section.split("**A refusal is recorded before any retry.**", 1)[1].split("**Record fields", 1)[0])
    command = "python scripts/deployment_record.py --commit <serving commit> --provenance-result <refusal result file> --write deploy/records"
    assert command in rule
    for needed in ("The refusal goes into a committed deployment record before any retry",
                   "`--commit` is the commit the services serve now, never the refused one", "`attempts` list",
                   "`kind: refused_attempt`", "never as a deployment's evidence", "skips `refused_attempt` records"):
        assert needed in rule, needed
    # The instruction a refusal prints is the runbook's command, up to the result file it names.
    monkeypatch.setattr(deploy, "read_provenance", lambda image, digest, project: None)
    monkeypatch.setattr(deploy, "_gcloud", lambda arguments: (_ for _ in ()).throw(AssertionError(arguments)))
    code = deploy.main(["--service", "qcai-api", "--commit", "1" * 40, "--digest", "sha256:" + "a" * 64])
    (instruction,) = [line for line in capsys.readouterr().err.splitlines() if line.startswith("Record the refusal before any retry: ")]
    printed = instruction.removeprefix("Record the refusal before any retry: ")
    assert code == deploy.PROVENANCE_REFUSED
    assert printed.split(" --provenance-result ", 1)[0] == command.split(" --provenance-result ", 1)[0]
    assert printed.endswith(" --write deploy/records")


def test_deployment_md_says_the_owner_exception_is_never_a_pass():
    deploy = _deploy_module()
    section = _flat(_supply_chain_section())
    exception = section.split("**Owner exception.**", 1)[1].split("**A refusal is recorded", 1)[0]
    for needed in ("refused as `archive_source`", "admits that one reason and never overrides any other refusal",
                   "The two flags go together", "\"commit binding unverified\"", "`binding: unbound_owner_exception`",
                   "an owner-approved exception, never a pass",
                   "Every deploy of an archive-built image (section 2's commands with the two flags), every rollback "
                   "redeploy of one and the disaster-recovery repoint of one need it",
                   "is bound to `main` at its commit and needs no exception",
                   "the gate still answers `binding: bound` with `owner_exception` null"):
        assert needed in exception, needed
    # Section 2's commands are what the operator runs for a trigger-built image (P2-12-D-37): bound, so no exception;
    # each keeps its result file, and the script accepts each as written. The exception is stated for an archive image only.
    runbook = _text(DEPLOYMENT)
    deploys = runbook.split("## 2. Deploy by digest, check, then move traffic\n", 1)[1].split("\n## ", 1)[0]
    commands = [line.split("  #", 1)[0].strip() for line in deploys.splitlines() if line.startswith("python scripts/deploy_by_digest.py ")]
    assert len(commands) == 3 and sum("--execute" in command for command in commands) == 2, commands
    for command in commands:
        assert "--allow-unbound-provenance" not in command and "--owner-exception" not in command, command
        assert "--provenance-out <" in command, command
        parsed = deploy.build_parser().parse_args(_filled(command))
        assert (parsed.allow_unbound_provenance, parsed.owner_exception) == (False, None)
        assert parsed.provenance_out is not None
    prose = _flat(deploys)
    for needed in ("`verification: fields_verified` and `binding: bound`", "so these commands carry no exception",
                   f"each command also carries `{RELEASE_FLAGS}`", "an owner-approved exception, never a pass"):
        assert needed in prose, needed
    # The flags a section 2 command takes for an archive image are the ones the script accepts.
    parsed = deploy.build_parser().parse_args(_filled(commands[0] + " " + RELEASE_FLAGS))
    assert parsed.allow_unbound_provenance and deploy.OWNER_EXCEPTION_PATTERN.fullmatch(parsed.owner_exception)
    # The ordinary record still takes both services. Name the writer version in both sections.
    record = _record_module()
    assert f"**Record fields (record version {record.RECORD_VERSION}).**" in section
    records = runbook.split("## 3. Record, and commit the record\n", 1)[1].split("\n## ", 1)[0]
    (line,) = [line for line in records.splitlines() if line.startswith("python scripts/deployment_record.py ")]
    for needed in ("--backup-id <backup id>", "--provenance-result <api result file>", "--provenance-result <frontend result file>",
                   "--sbom-digest qcai-api=sha256:<python sbom sha256>", "--sbom-digest qcai-frontend=sha256:<npm sbom sha256>",
                   "--sbom-ci-run <CI run id>", "--write deploy/records"):
        assert needed in line, needed
    assert f"`record_version` ({record.RECORD_VERSION}; a record without one is version 1)" in _flat(records)


def test_deployment_md_settings_only_revision_agrees_with_the_scripts():
    """The runbook's settings-only revision of the API: it is recorded for the API alone, because section 3's command reads
    both services and the frontend may serve another commit; and an image release after a rollback by name inherits the
    changed settings, because scripts/deploy_by_digest.py cannot set them, so the runbook says what to do before it."""
    deploy, record = _deploy_module(), _record_module()
    section = _text(DEPLOYMENT).split("### A settings-only revision of the API\n", 1)[1].split("\n## ", 1)[0]
    make, keep, undo = [line for line in section.splitlines() if line.startswith("- **")]
    assert make.startswith("- **Make it**") and keep.startswith("- **Record it**") and undo.startswith("- **Roll it back by revision name only**")
    (service,) = re.findall(r"`--service ([^`]+)`", keep)
    assert service.startswith("qcai-api=") and service in record.DEFAULT_SERVICES and len(record.DEFAULT_SERVICES) == 2
    assert deploy.UPDATE_ENV_KEYS == ("CLOUD_SQL_CONNECTION_NAME",)
    assert "`scripts/deploy_by_digest.py` sets no environment variable but `CLOUD_SQL_CONNECTION_NAME`" in make
    assert "So before the next image release, make a settings-only revision that names each changed setting" in undo
    assert '"a settings change that no record holds"' in (REPO_ROOT / "scripts" / "rollback_by_digest.py").read_text(encoding="utf-8")
    assert "refuses every qcai-api plan (\"a settings change that no record holds\")" in undo


def test_deployment_md_section_1_builds_by_the_repository_triggers():
    """P2-12-D-37: a release is built by the two manual triggers on main, run at once after the merge, each build checked
    against the merged commit; the archive build stays only as the owner-exception path, and it keeps the one clone
    line the provenance gate reads its repository from."""
    deploy = _deploy_module()
    runbook = _text(DEPLOYMENT)
    build = runbook.split("## 1. Build one commit, in Cloud Build\n", 1)[1].split("\n## ", 1)[0]
    triggers, archive = build.split("**Archive build, only under an owner exception.**", 1)
    lines = [line for line in triggers.splitlines() if line.startswith("gcloud ")]
    for name, config in (("qcai-api-image-main", "infra/cloudbuild/api-image.yaml"),
                         ("qcai-frontend-image-main", "infra/cloudbuild/frontend-image.yaml")):
        (run,) = [line for line in lines if line.startswith(f"gcloud builds triggers run {name} ")]
        assert "--region us-central1" in run and "--branch main" in run and run.endswith("# cloud write, D-05 approval"), run
        assert f"`{name}` (`{config}`)" in triggers and (REPO_ROOT / config).is_file()
    (describe,) = [line for line in lines if line.startswith("gcloud builds describe ")]
    assert "substitutions.COMMIT_SHA" in describe and describe.endswith("# cloud read")
    prose = _flat(triggers)
    for needed in ("P2-12-D-37", "`_GIT_SHA=$COMMIT_SHA`", "merge nothing else until both builds have started",
                   "must be the merged commit", "`binding: bound`", "no owner exception"):
        assert needed in prose, needed
    assert "refused as `archive_source` unless the owner approves the exception" in _flat(archive)
    assert "gcloud builds submit" not in triggers and archive.count("gcloud builds submit ") == 2
    # The gate's repository still comes from exactly one clone line, the archive build's.
    assert len(deploy.CLONE_LINE.findall(runbook)) == 1 and deploy.CLONE_LINE.search(archive)
    assert deploy.source_repository() == "https://github.com/naylinnaungHoodedu/qcai-studio"


def test_deployment_md_names_the_refresh_path():
    section = _flat(_supply_chain_section())
    refresh = section.split("**Refresh.**", 1)[1].split("**Dependencies and SBOMs.**", 1)[0]
    for needed in ("Monthly, or on a security advisory", "`python scripts/check_supply_chain_pins.py --discover` with no refs reports every pinned line",
                   "`--discover <ref>`", "one-off discovery job on the change's branch", "delete the job before the pull request",
                   "cite its run id in the commit", "no registry or `docker` call from a workstation", "`--prove` proves every value again"):
        assert needed in refresh, needed
    assert "workstation has no docker" not in section.lower()
    pins = (REPO_ROOT / "scripts" / "check_supply_chain_pins.py").read_text(encoding="utf-8")
    assert '"--discover"' in pins and '"--prove"' in pins and "EXEMPTIONS: tuple[tuple[str, str, str, int, str], ...] = ()" in pins
    rule = section.split("**Pins.**", 1)[1].split("**Refresh.**", 1)[0]
    assert "its exemption list is empty" in rule and "`infra/k8s/README.md`" in rule and "not a deploy path" in rule


def test_supply_chain_text_is_a_subsection_of_the_phase_11_section():
    runbook = _text(DEPLOYMENT)
    assert runbook.count(SUPPLY_CHAIN_HEADING) == 1 and runbook.count(OPERATIONS_HEADING) == 1
    operations = runbook.split(OPERATIONS_HEADING, 1)[1].split("\n## ", 1)[0]
    assert SUPPLY_CHAIN_HEADING in operations
    # The 11-A disaster-recovery section follows operations. Later phases may append separate sections.
    headings = re.findall(r"(?m)^## .+$", runbook)
    recovery = "## Phase 11: disaster recovery and the migrations in the image (slice 11-A)"
    assert headings.count(recovery) == 1
    index = headings.index(OPERATIONS_HEADING.strip())
    assert headings[index + 1:index + 2] == [recovery]
    assert not any("supply chain" in heading.lower() for heading in headings)
    assert re.findall(r"(?m)^#{3,} .+$", operations.split(SUPPLY_CHAIN_HEADING, 1)[1]) == []
    # Every gcloud line in the subsection is marked a cloud read or a cloud write.
    for line in _supply_chain_section().splitlines():
        if line.startswith("gcloud "):
            assert line.endswith(("# cloud read", "# cloud write, D-05 approval")), line


def test_no_supply_chain_doc_says_signatures_verify():
    texts = {
        "threat-model.md supply-chain row": _supply_chain_row(),
        "deployment.md supply chain": _supply_chain_section(),
        "deployment.md section 2": _text(DEPLOYMENT).split("## 2. Deploy by digest", 1)[1].split("\n## ", 1)[0],
        "disaster-recovery.md": _text(DR_RUNBOOK),
    }
    for name, text in texts.items():
        assert not SIGNATURE_CLAIM.search(_flat(text)), (name, SIGNATURE_CLAIM.search(_flat(text)).group(0))
    assert "signatures: not verified (OD-3)" in _flat(texts["deployment.md supply chain"])
    assert "`not_verified_od3` while OD-3 is open" in _flat(texts["deployment.md supply chain"])
    assert "it says nothing about signatures, which are not verified (OD-3)" in _flat(texts["deployment.md supply chain"])
    # The guard sees each positive form.
    for sample in ("Signatures verify on every deploy", "the signature is verified", "verified signatures", "signatures were checked"):
        assert SIGNATURE_CLAIM.search(sample), sample
    for sample in ("signatures: not verified (OD-3)", "signatures are not verified", "signature verification waits on OD-3"):
        assert not SIGNATURE_CLAIM.search(sample), sample


# --- C13: the slice 11-E records (the Phase 11 spec's 11-E parts and the changed-file record) ---

PHASE11_SPEC = REPO_ROOT / "docs" / "architecture" / "phase11-implementation-spec.md"
CHANGED_FILES_11E = REPO_ROOT / "docs" / "architecture" / "phase11e_changed_files.json"
# The design's slice 11-E file list (p11_design.txt, the 11-E block, as build plan section 1 corrects it), with the hashed
# lock's three files, built under P2-12-D-11 (OD-5 option (a), pip only). A changed file outside it names an SC-11E row.
DESIGN_LIST_11E = (
    ".github/workflows/ci.yml", ".github/workflows/domain-monitor.yml", ".github/workflows/synthetic-probe.yml",
    "apps/api/Dockerfile", "apps/frontend/Dockerfile", "apps/api/requirements.txt", "infra/cloudbuild/api-image.yaml",
    "infra/cloudbuild/frontend-image.yaml", "infra/k8s/README.md", "scripts/check_supply_chain_pins.py", "scripts/check_sbom.py",
    "scripts/deploy_by_digest.py", "scripts/deployment_record.py", "docs/security/threat-model.md", "infra/cloudrun/deployment.md",
    "apps/api/tests/test_supply_chain_pins.py", "apps/api/tests/test_deployment_pipeline.py",
    "apps/api/requirements.lock", "scripts/make_requirements_lock.py", "apps/api/tests/test_boundary_scan.py",
)
SC_ROW_11E = re.compile(r"^\| (SC-11E-(\d+)) \| (.+?) \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
ACCEPTANCE_11E = "| AC or item | 11-E commits | In 11-E | Stays open after 11-E |"
AC_PASSED = re.compile(r"\bAC-11-\d+[^.\n|]*\b(?:is |are |was |has )?(?:passed|met)\b", re.IGNORECASE)


def _slice_11e_text(spec: str) -> str:
    """Every part of the spec slice 11-E wrote: each block that starts with "**Slice 11-E" at the start of a line, up to
    the next slice's block or the next heading."""
    parts = re.findall(r"(?ms)^\*\*Slice 11-E\b.*?(?=^\*\*Slice 11-|^#{2,3} |\Z)", spec)
    return "\n".join(parts)


def _acceptance_11e(spec: str) -> list[list[str]]:
    table = spec.split(ACCEPTANCE_11E, 1)[1].split("\n\n", 1)[0]
    return [[cell.strip() for cell in line.strip().strip("|").split(" | ")] for line in table.strip().splitlines()[1:]]


def _never_passed_problems(spec: str) -> list[str]:
    problems = []
    text = _slice_11e_text(spec)
    if not text:
        return ["the spec has no slice 11-E part"]
    for pattern in (AC_PASSED, re.compile(r"\bexit (?:gate )?(?:is |was )?passed\b", re.IGNORECASE), SIGNATURE_CLAIM):
        found = pattern.search(text)
        if found:
            problems.append(f"the 11-E text claims: {found.group(0)}")
    if "an owner-approved exception, never a pass" not in _flat(text):
        problems.append("the 11-E text does not say the owner exception is never a pass")
    rows = _acceptance_11e(spec)
    if [row[0].split(" ", 1)[0] for row in rows if row[0].startswith("AC-11-6")] != ["AC-11-6"]:
        problems.append("the 11-E acceptance table has no single AC-11-6 row")
    for row in rows:
        if len(row) != 4:
            problems.append(f"{row[0][:40]}: not four cells")
            continue
        if not row[2].startswith(("Mechanism proven in CI", "Not served by 11-E")):
            problems.append(f"{row[0][:40]}: the 11-E cell neither states a mechanism proven in CI nor says 11-E does not serve it")
        if row[0].startswith("AC-11-") and not re.search(r"\bDI-\d+\b", row[3]):
            problems.append(f"{row[0][:40]}: names no deferred item")
    ac6 = next((row for row in rows if row[0].startswith("AC-11-6")), None)
    if ac6 and "Signatures: UNMET in repository code until OD-3 is decided" not in ac6[3]:
        problems.append("AC-11-6: the signatures clause is not stated UNMET")
    return problems


def test_the_11e_spec_section_never_says_an_ac_passed():
    # Build plan C13 and scope fence 4: slice 11-E's parts of the spec never say an AC or the exit passed or that
    # signatures verify; its acceptance table says, row by row, what is a mechanism proven in CI and which deferred item
    # carries the rest, and states AC-11-6's signatures clause UNMET while OD-3 is open.
    spec = _text(PHASE11_SPEC)
    assert _never_passed_problems(spec) == []
    assert "**Exit.** NOT passed (DI-150)." in spec
    # Control: a claim that AC-11-6 passed, written into an 11-E paragraph, and the UNMET clause removed both fail.
    planted = spec.replace("**Slice 11-E.** ", "**Slice 11-E.** AC-11-6 passed in CI. ", 1)
    assert planted != spec and any("claims" in problem for problem in _never_passed_problems(planted))
    unmet = spec.replace("Signatures: UNMET in repository code until OD-3 is decided", "Signatures: pending", 1)
    assert "AC-11-6: the signatures clause is not stated UNMET" in _never_passed_problems(unmet)


def _in_design_list_11e(path: str) -> bool:
    return path in DESIGN_LIST_11E


def _changed_file_problems_11e(record: dict, spec: str) -> list[str]:
    """Each listed file is in the design list, or names an SC-11E row of the spec whose conflict cell names it in
    backticks. No git call: the record is the dated list of this slice's changed files."""
    rows = {match.group(1): match.group(3) for match in SC_ROW_11E.finditer(spec)}
    problems = []
    paths = [entry["path"] for entry in record["files"]]
    if paths != sorted(set(paths)):
        problems.append("the paths are not sorted and unique")
    for own in (CHANGED_FILES_11E, PHASE11_SPEC):
        if own.relative_to(REPO_ROOT).as_posix() not in paths:
            problems.append(f"the record does not list {own.relative_to(REPO_ROOT).as_posix()}")
    for entry in record["files"]:
        path, source = entry["path"], entry["source"]
        if source == "design list":
            if not _in_design_list_11e(path):
                problems.append(f"{path}: not in the design list and names no SC row")
        elif source not in rows:
            problems.append(f"{path}: {source} is not an SC-11E row of the spec")
        elif path not in re.findall(r"`([^`]+)`", rows[source]):
            problems.append(f"{path}: {source} does not name it")
    return problems


def test_every_11e_changed_file_is_in_the_design_list_or_has_an_sc_row():
    import json

    record = json.loads(_text(CHANGED_FILES_11E))
    spec = _text(PHASE11_SPEC)
    assert record["slice"] == "11-E" and re.fullmatch(r"[0-9a-f]{7,40}", record["base"])
    # Codex review of c2643e0, C4: `base` is the branch point; the files are the diff of the merge against its parent on main.
    assert (record["base"], record["merge_comparison_base"], record["merged_as"]) == ("47d9213", "2f138fc", "c2643e0")
    assert "branch point" in record["description"] and "git diff --name-only 2f138fc c2643e0" in record["description"]
    assert len(record["files"]) == 30
    assert _changed_file_problems_11e(record, spec) == []
    numbers = [int(match.group(2)) for match in SC_ROW_11E.finditer(spec)]
    assert numbers == list(range(1, len(numbers) + 1)), numbers
    # Every listed file exists (a deletion would be listed with its SC row and checked here first).
    for entry in record["files"]:
        assert (REPO_ROOT / entry["path"]).is_file(), entry["path"]
    # Control: a path outside the design list with no SC row, an unknown SC id and a row that does not name the file fail.
    planted = {**record, "files": sorted([*record["files"], {"path": "zz/outside.py", "source": "design list"}],
                                         key=lambda entry: entry["path"])}
    assert any("zz/outside.py" in problem for problem in _changed_file_problems_11e(planted, spec))
    unknown = {**record, "files": [*record["files"][:-1], {**record["files"][-1], "source": "SC-11E-999"}]}
    assert any("SC-11E-999 is not an SC-11E row" in problem for problem in _changed_file_problems_11e(unknown, spec))
    cited = next(entry for entry in record["files"] if entry["source"] != "design list")
    other = next(key for key in (f"SC-11E-{n}" for n in numbers) if f"`{cited['path']}`" not in
                 next(match.group(3) for match in SC_ROW_11E.finditer(spec) if match.group(1) == key))
    renamed = {**record, "files": [entry if entry is not cited else {**entry, "source": other} for entry in record["files"]]}
    assert any("does not name it" in problem for problem in _changed_file_problems_11e(renamed, spec))


def _placeholder_pattern() -> re.Pattern:
    # Built at run time so that this module never holds the placeholder text itself.
    return re.compile(r"\b(?:PD-11-|DI-11-|SC-11E-)" + "n" + r"\b")


def _placeholder_problems(paths: list[str], read) -> list[str]:
    pattern = _placeholder_pattern()
    problems = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if ".env" in name or name.startswith("secret"):
            continue
        found = pattern.search(read(path))
        if found:
            problems.append(f"{path}: {found.group(0)}")
    return problems


def test_no_committed_file_keeps_a_pd_11_n_or_di_11_n_placeholder():
    # Build plan scope fence 1: numbers are taken and the register rows written together at C13, so no file slice 11-E
    # changed keeps a planning placeholder. Scoped to the changed-file record's paths; this module is excluded by path.
    import json

    own = Path(__file__).resolve().relative_to(REPO_ROOT).as_posix()
    paths = [entry["path"] for entry in json.loads(_text(CHANGED_FILES_11E))["files"] if entry["path"] != own]
    assert len(paths) >= 20
    assert _placeholder_problems(paths, lambda path: (REPO_ROOT / path).read_text(encoding="utf-8", errors="replace")) == []
    # Control: each placeholder form planted in the spec is found.
    spec = PHASE11_SPEC.relative_to(REPO_ROOT).as_posix()
    for form in ("PD-11-", "DI-11-", "SC-11E-"):
        planted = _text(PHASE11_SPEC) + f"\nA row numbered {form}" + "n later.\n"
        assert _placeholder_problems([spec], lambda path: planted) == [f"{spec}: {form}n"], form
