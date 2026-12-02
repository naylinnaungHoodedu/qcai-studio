"""Slice 11-E's documents (Phase 11 design E17f, E25; build plan C9, C11, C13). Offline; reads tracked docs only.

The disaster-recovery repoint and the 11-A deployment runbook's repoint line pass the provenance gate of
scripts/deploy_by_digest.py: while OD-3 is open every image is built from an uploaded archive, so each repoint command
carries --allow-unbound-provenance with an owner-exception reference, and the runbook says the exception is never a pass.
"""

import importlib.util
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[3]
DR_RUNBOOK = REPO_ROOT / "infra" / "cloudrun" / "disaster-recovery.md"
DEPLOYMENT = REPO_ROOT / "infra" / "cloudrun" / "deployment.md"
OWNER_FLAGS = "--allow-unbound-provenance --owner-exception <incident reference>"


def _deploy_module():
    spec = importlib.util.spec_from_file_location("deploy_by_digest_for_docs", REPO_ROOT / "scripts" / "deploy_by_digest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _filled(command: str) -> list[str]:
    """A runbook command with its placeholders filled by synthetic values, as argv after the script path."""
    values = {"<serving commit>": "1" * 40, "<commit>": "1" * 40, "<serving digest>": "sha256:" + "a" * 64,
              "<digest>": "sha256:" + "a" * 64, "<project>": "example-project", "<restored-instance>": "qcai-db-restored",
              "<instance>": "qcai-db-restored", "<incident reference>": "INC-2026-12-01"}
    for placeholder, value in values.items():
        command = command.replace(placeholder, value)
    assert "<" not in command, command
    return command.split("python scripts/deploy_by_digest.py ", 1)[1].split()


def test_dr_repoint_line_carries_the_owner_exception_flags():
    deploy = _deploy_module()
    text = DR_RUNBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    repoint = text.split("## Repoint\n", 1)[1].split("\n## ", 1)[0]
    commands = [line.split("  #", 1)[0].strip() for line in repoint.splitlines() if line.startswith("python scripts/deploy_by_digest.py ")]
    # The plan line and the --execute line: both pass the gate, so both carry the flags, and the script accepts each.
    assert len(commands) == 2 and sum("--execute --no-pin" in command for command in commands) == 1, commands
    for command in commands:
        assert OWNER_FLAGS in command and "--update-env CLOUD_SQL_CONNECTION_NAME=" in command, command
        parsed = deploy.build_parser().parse_args(_filled(command))
        assert (parsed.allow_unbound_provenance, parsed.owner_exception) == (True, "INC-2026-12-01")
        assert deploy.OWNER_EXCEPTION_PATTERN.fullmatch(parsed.owner_exception)
    prose = " ".join(repoint.split())
    for needed in ("The repoint passes the same provenance gate as every deploy", "While OD-3 is open",
                   "\"commit binding unverified\", which is never a pass", "A refusal exits 3 before any deploy command",
                   "recorded before any retry"):
        assert needed in prose, needed
    # The 11-A deployment runbook's repoint line (deployment.md, its disaster-recovery section) carries them too.
    deployment = DEPLOYMENT.read_text(encoding="utf-8").replace("\r\n", "\n")
    section = deployment.split("## Phase 11: disaster recovery and the migrations in the image (slice 11-A)\n", 1)[1].split("\n## ", 1)[0]
    (line,) = [line for line in section.splitlines() if "--update-env CLOUD_SQL_CONNECTION_NAME=" in line]
    (command,) = re.findall(r"`(python scripts/deploy_by_digest\.py [^`]+)`", line)
    assert OWNER_FLAGS in command and "passes the provenance gate of every deploy" in line
    assert deploy.build_parser().parse_args(_filled(command)).owner_exception == "INC-2026-12-01"
