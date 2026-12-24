"""Offline rollout CLI checks through actual Windows-compatible standard input pipes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import test_phase12_canary_metrics as metrics
from test_phase12_rollback_freeze import _pin


ROOT = Path(__file__).resolve().parents[3]


def _pipe(tmp_path, script, args, packet):
    from scripts.phase12_harness_db import in_memory_child_environment

    env = in_memory_child_environment(os.environ)
    # -I ignores PYTHONIOENCODING. Isolate the search path without hiding the Windows pipe codec.
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONIOENCODING"] = "cp1252"
    proc = subprocess.run([sys.executable, "-P", "-s", "-B", str(ROOT / "scripts" / script), *args],
                          input=packet, capture_output=True, cwd=tmp_path, env=env, timeout=60)
    assert b"Traceback" not in proc.stderr
    return proc


def _stage_input(check):
    clear = {"kind": "canary_freeze_clearance", "recorded_utc": "2020-01-01T00:00:04Z",
             "service": "qcai-api", "owner_role": "Platform Owner", "decision": "synthetic \u2014 \u03b1",
             "clears": "2020-01-01T00:00:03Z.json"}
    files = {"2020-01-01T000004Z.freeze-clearance": json.dumps(clear, ensure_ascii=False)}
    args = [check, "--records-tree", _pin(files)]
    if check == "--check":
        args.extend(["--repository", "https://github.com/example/qcai-studio"])
    else:
        args.extend(["--action", "canary", "--service", "qcai-api"])
    return args, json.dumps({"record_files": files}, ensure_ascii=False).encode()


def _guard_args():
    return ["--check-metrics", "--service", "qcai-api", "--canary-revision", metrics.CANARY,
            "--canary-commit", metrics.CANARY_COMMIT, "--canary-digest", metrics.CANDIDATE[2],
            "--incumbent-revision", metrics.INCUMBENT, "--incumbent-commit", metrics.INCUMBENT_COMMIT,
            "--incumbent-digest", metrics.PREVIOUS[2], "--since", metrics.START.isoformat(),
            "--until", metrics.END.isoformat()]


@pytest.mark.parametrize("check", ["--check", "--check-freeze"])
@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_history_uses_utf8_bytes_even_on_a_cp1252_pipe(tmp_path, check, prefix):
    args, payload = _stage_input(check)
    proc = _pipe(tmp_path, "rollout_stage.py", args, prefix + payload)
    assert proc.returncode == 0
    result = json.loads(proc.stdout)
    assert result["problems"] == [] and result["promotion_authorized"] is False


@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_comparison_uses_utf8_bytes_even_on_a_cp1252_pipe(tmp_path, prefix):
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package

    pkg = load_config_package(DEFAULT_PACKAGE_PATH, governed=True)
    data = json.dumps(metrics._complete_fixture(pkg), ensure_ascii=False).encode()
    proc = _pipe(tmp_path, "rollout_guard.py", _guard_args(), prefix + data)
    assert proc.returncode == 0
    result = json.loads(proc.stdout)
    assert result["decision"] == "pass" and result["promotion_authorized"] is False


@pytest.mark.parametrize("script", ["rollout_guard.py", "rollout_stage.py"])
@pytest.mark.parametrize("fault", ["short", "repeat"])
def test_ambiguous_rollout_check_options_are_usage_errors(tmp_path, script, fault):
    args = _guard_args() if script == "rollout_guard.py" else _stage_input("--check-freeze")[0]
    if fault == "short":
        args[0] = args[0][:-1]
    else:
        args.extend(["--service=qcai-api"])
    proc = _pipe(tmp_path, script, args, b"{}")
    assert proc.returncode == 2 and not proc.stdout


@pytest.mark.parametrize("bad", [b'\x80', b'{"x":1,"x":2}', b'{"x":{"a":0,"a":1}}', b"NaN",
                                 b"Infinity", b"-Infinity", b"1e999", b"{}{}", b"\xff\xfe{\x00}\x00"])
def test_ambiguous_or_nonfinite_packets_are_refused(bad):
    from app.services.rollout.results import decode_packet

    with pytest.raises(ValueError):
        decode_packet(bad)


def test_the_packet_limit_counts_wire_bytes_including_bom(monkeypatch):
    from app.services.rollout import results

    packet = b'\xef\xbb\xbf{"value":"\xce\xb1"}'
    assert results.PACKET_LIMIT == 64 * 1024 * 1024
    monkeypatch.setattr(results, "PACKET_LIMIT", len(packet))
    assert results.decode_packet(packet) == {"value": "\u03b1"}
    with pytest.raises(ValueError):
        results.decode_packet(packet + b" ")
