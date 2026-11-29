"""The domain-registration and TLS expiry monitor, offline (plan task 1.12). Real runs: the scheduled workflow."""

from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
import re
import socket
import ssl
import sys
import threading

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("domain_monitor", REPO_ROOT / "scripts" / "domain_monitor.py")
monitor = importlib.util.module_from_spec(_spec)
sys.modules["domain_monitor"] = monitor  # dataclasses looks the module up while building its classes
_spec.loader.exec_module(monitor)

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
BOOTSTRAP = {
    "services": [
        [["com", "net"], ["https://rdap.example-com.test/"]],
        [["academy", "agency"], ["http://insecure.test/", "https://rdap.identitydigital.services/rdap"]],
    ]
}
RDAP_DOCUMENT = {
    "objectClassName": "domain",
    "ldhName": "qantumlearn.academy",
    "status": ["client delete prohibited", "client transfer prohibited"],
    "events": [
        {"eventAction": "registration", "eventDate": "2026-03-27T05:16:30Z"},
        {"eventAction": "expiration", "eventDate": "2027-03-27T05:16:30Z"},
        {"eventAction": "last update of RDAP database", "eventDate": "2026-10-30T11:00:00Z"},
    ],
    "entities": [
        {"roles": ["registrant"], "handle": "REDACTED"},
        {"roles": ["registrar"], "handle": "895", "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", "Squarespace Domains II LLC"]]]},
    ],
}
CERTIFICATE = {
    "subject": ((("commonName", "qantumlearn.academy"),),),
    "issuer": ((("countryName", "US"),), (("organizationName", "Google Trust Services"),), (("commonName", "WR3"),)),
    "notBefore": "Sep  9 03:10:24 2026 GMT",
    "notAfter": "Dec  8 04:01:56 2026 GMT",
    "subjectAltName": (("DNS", "qantumlearn.academy"),),
}


def test_the_rdap_server_comes_from_the_iana_bootstrap_https_entry():
    assert monitor.rdap_base_url(BOOTSTRAP, "qantumlearn.academy") == "https://rdap.identitydigital.services/rdap/"
    with pytest.raises(LookupError):
        monitor.rdap_base_url(BOOTSTRAP, "example.org")


def test_the_registration_record_reads_expiry_status_and_registrar():
    record = monitor.parse_rdap(RDAP_DOCUMENT, "qantumlearn.academy", NOW)

    assert (record.expires_utc, record.registered_utc, record.days_left) == ("2027-03-27T05:16:30Z", "2026-03-27T05:16:30Z", 147)
    assert record.registrar == "Squarespace Domains II LLC"
    assert record.status == ["client delete prohibited", "client transfer prohibited"]


def test_a_record_without_an_expiration_event_is_an_error():
    document = {**RDAP_DOCUMENT, "events": [{"eventAction": "registration", "eventDate": "2026-03-27T05:16:30Z"}]}

    assert monitor.parse_rdap(document, "qantumlearn.academy", NOW).error == "The RDAP record has no expiration event."


def test_the_tls_record_reads_issuer_names_and_expiry():
    record = monitor.tls_record("qantumlearn.academy", CERTIFICATE, NOW)

    assert record.issuer == "Google Trust Services / WR3"
    assert (record.subject, record.names) == ("qantumlearn.academy", ["qantumlearn.academy"])
    assert (record.not_after_utc, record.days_left) == ("2026-12-08T04:01:56Z", 38)


@pytest.mark.parametrize(
    ("domain_days", "tls_days", "expected"),
    [(60, 21, 0), (147, 21, 1), (400, 21, 1), (60, 38, 1), (60, 37, 0)],
    ids=["below-thresholds", "registration-at-threshold", "registration-high-threshold", "tls-at-threshold", "tls-below"],
)
def test_alerts_fire_at_or_within_each_threshold(domain_days, tls_days, expected):
    domain = monitor.parse_rdap(RDAP_DOCUMENT, "qantumlearn.academy", NOW)
    certificate = monitor.tls_record("qantumlearn.academy", CERTIFICATE, NOW)

    assert len(monitor.alerts_for(domain, [certificate], domain_days, tls_days)) == expected


def test_a_check_that_cannot_run_is_an_alert():
    domain = monitor.DomainRecord(domain="qantumlearn.academy", error="URLError: timed out")
    certificate = monitor.TlsRecord(host="www.qantumlearn.academy", error="gaierror: getaddrinfo failed")

    alerts = monitor.alerts_for(domain, [certificate], 60, 21)

    assert len(alerts) == 2
    assert "could not be checked" in alerts[0] and "could not be checked" in alerts[1]


def test_a_certificate_that_fails_verification_is_an_alert(tmp_path):
    # A local TLS server with a self-signed certificate: the check must refuse it, not record it.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    certificate_path, key_path = tmp_path / "server.pem", tmp_path / "server.key"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certificate_path, key_path)
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve_once() -> None:
        connection, _ = listener.accept()
        try:
            with server_context.wrap_socket(connection, server_side=True):
                pass
        except (ssl.SSLError, OSError):
            pass

    server = threading.Thread(target=serve_once, daemon=True)
    server.start()
    record = monitor.check_tls("127.0.0.1", NOW, port=port)
    server.join(timeout=10)
    listener.close()

    assert record.error is not None and "CERTIFICATE_VERIFY_FAILED" in record.error
    domain = monitor.parse_rdap(RDAP_DOCUMENT, "qantumlearn.academy", NOW)
    assert monitor.alerts_for(domain, [record], 60, 21) == [f"127.0.0.1: TLS certificate could not be checked ({record.error})"]


def _offline(monkeypatch):
    monkeypatch.setattr(monitor, "check_domain", lambda domain, now: monitor.parse_rdap(RDAP_DOCUMENT, domain, NOW))
    monkeypatch.setattr(monitor, "check_tls", lambda host, now: monitor.tls_record(host, CERTIFICATE, NOW))


def test_a_run_below_the_thresholds_exits_0_and_writes_the_record_and_summary(monkeypatch, tmp_path):
    _offline(monkeypatch)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    record = tmp_path / "record.json"

    code = monitor.main(["--domain", "qantumlearn.academy", "--host", "qantumlearn.academy", "--json", str(record)])

    assert code == 0
    report = json.loads(record.read_text(encoding="utf-8"))
    assert report["alerts"] == [] and report["domain"]["days_left"] == 147
    assert "No alerts." in summary.read_text(encoding="utf-8")


def test_a_run_with_a_high_threshold_proves_the_alert_fires(monkeypatch, tmp_path, capsys):
    # The readiness assessment's validation: set the threshold high and the run must fail with an alert.
    _offline(monkeypatch)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    code = monitor.main(["--domain", "qantumlearn.academy", "--host", "qantumlearn.academy", "--domain-alert-days", "400"])

    assert code == 1
    assert "::error title=Domain or TLS expiry::qantumlearn.academy: registration expires 2027-03-27T05:16:30Z, in 147 days" in capsys.readouterr().err


WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "domain-monitor.yml"


def _workflow() -> tuple[str, dict]:
    text = WORKFLOW_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    return text, yaml.safe_load(text)


def _step(workflow: dict, job: str, name: str) -> dict:
    return next(step for step in workflow["jobs"][job]["steps"] if step.get("name") == name)


def test_the_workflow_runs_daily_with_read_only_rights_and_no_inline_expressions_in_any_run_block():
    # Phase 11 design E23 (M 5.11): the check job keeps read-only rights, and every run block, the notify job's included,
    # takes its values through env: "${{" never appears inside a shell script.
    text, workflow = _workflow()

    assert 'cron: "17 6 * * *"' in text
    assert "workflow_dispatch" in workflow[True]  # PyYAML reads the bare key `on` as True
    assert "permissions:\n  contents: read" in text and workflow["permissions"] == {"contents": "read"}
    runs = [step["run"] for job in workflow["jobs"].values() for step in job["steps"] if "run" in step]
    assert len(runs) == 2 and all("${{" not in run for run in runs), "values must reach the shell through env, not inline"
    check = _step(workflow, "check", "Check registration and certificates")["run"]
    assert "--host qantumlearn.academy" in check and "--host api.qantumlearn.academy" in check


def test_workflow_fallback_equals_the_script_default():
    # One place: the dispatch input, then vars.DOMAIN_ALERT_DAYS, then the script's default. The input carries no default
    # of its own (a default would hide the variable on every dispatch), and an empty value falls through while 0 stays 0
    # (the shell's ${A:-B}, never the expression language's `||`, which treats 0 as unset).
    text, workflow = _workflow()
    dispatch = workflow[True]["workflow_dispatch"]["inputs"]
    assert all("default" not in spec for spec in dispatch.values())
    step = _step(workflow, "check", "Check registration and certificates")
    assert step["env"]["DOMAIN_ALERT_DAYS_INPUT"] == "${{ inputs.domain_alert_days }}"
    assert step["env"]["DOMAIN_ALERT_DAYS_VARIABLE"] == "${{ vars.DOMAIN_ALERT_DAYS }}"
    assert step["env"]["TLS_ALERT_DAYS_INPUT"] == "${{ inputs.tls_alert_days }}"
    assert "||" not in text
    domain = re.search(r'domain_alert_days="\$\{DOMAIN_ALERT_DAYS_INPUT:-\$\{DOMAIN_ALERT_DAYS_VARIABLE:-(\d+)\}\}"', step["run"])
    tls = re.search(r'tls_alert_days="\$\{TLS_ALERT_DAYS_INPUT:-(\d+)\}"', step["run"])
    assert domain and int(domain.group(1)) == monitor.DEFAULT_DOMAIN_ALERT_DAYS
    assert tls and int(tls.group(1)) == monitor.DEFAULT_TLS_ALERT_DAYS
    # The thresholds appear once each, in that line only.
    assert text.count(f":-{monitor.DEFAULT_DOMAIN_ALERT_DAYS}}}") == 1 and text.count(f":-{monitor.DEFAULT_TLS_ALERT_DAYS}}}") == 1
    assert '--domain-alert-days "$domain_alert_days"' in step["run"] and '--tls-alert-days "$tls_alert_days"' in step["run"]


def test_notify_job_alone_has_issues_write():
    # Incident CA-4: a red run that reaches nobody fails silently, so a separate job opens or updates one tracking issue and
    # closes it on recovery. Only that job may write issues; the top level and the check job stay read-only.
    _, workflow = _workflow()

    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in workflow["jobs"]["check"]
    notify = workflow["jobs"]["notify"]
    assert notify["permissions"] == {"issues": "write"}
    assert notify["needs"] == "check" and notify["if"] == "always()"
    assert [name for name, job in workflow["jobs"].items() if "issues" in job.get("permissions", {})] == ["notify"]
    (step,) = notify["steps"]
    assert "uses" not in step and step["env"]["CHECK_RESULT"] == "${{ needs.check.result }}"
    run = step["run"]
    # One issue, found by its exact title; opened or commented on failure, closed on success, untouched otherwise.
    assert "gh issue list --state open" in run and 'select(.title == \\"$title\\")' in run and "head -n 1" in run
    failure = run.split("failure)", 1)[1].split(";;", 1)[0]
    success = run.split("success)", 1)[1].split(";;", 1)[0]
    assert 'gh issue comment "$number"' in failure and 'gh issue create --title "$title"' in failure
    assert 'gh issue close "$number"' in success and "gh issue create" not in success
    assert "gh issue" not in run.split("*)", 1)[1]


def test_one_transient_failure_does_not_alert_and_two_do(monkeypatch):
    # Design E23: one retry after 30 s before a fetch failure counts. The sleep is stubbed.
    sleeps: list[float] = []
    monkeypatch.setattr(monitor, "_sleep", sleeps.append)
    certificate_answers: list = []

    def fake_certificate(host, port):
        answer = certificate_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(monitor, "_fetch_certificate", fake_certificate)
    monkeypatch.setattr(monitor, "_fetch_domain", lambda domain, now: rdap_answers.pop(0)(domain, now))

    def fail(domain, now):
        raise TimeoutError("timed out")

    def succeed(domain, now):
        return monitor.parse_rdap(RDAP_DOCUMENT, domain, now)

    # One failure each, then an answer: no alert, one 30 s wait per check.
    rdap_answers = [fail, succeed]
    certificate_answers[:] = [ConnectionResetError("reset"), CERTIFICATE]
    domain = monitor.check_domain("qantumlearn.academy", NOW)
    certificate = monitor.check_tls("qantumlearn.academy", NOW)
    assert domain.error is None and certificate.error is None
    assert monitor.alerts_for(domain, [certificate], 60, 21) == []
    assert sleeps == [monitor.RETRY_DELAY_SECONDS, monitor.RETRY_DELAY_SECONDS] and monitor.RETRY_DELAY_SECONDS == 30

    # Two failures in a row: each check alerts, after exactly one wait.
    sleeps.clear()
    rdap_answers = [fail, fail]
    certificate_answers[:] = [ConnectionResetError("reset"), ConnectionResetError("reset again")]
    domain = monitor.check_domain("qantumlearn.academy", NOW)
    certificate = monitor.check_tls("qantumlearn.academy", NOW)
    assert domain.error == "TimeoutError: timed out" and certificate.error == "ConnectionResetError: reset again"
    assert len(monitor.alerts_for(domain, [certificate], 60, 21)) == 2
    assert sleeps == [30, 30] and rdap_answers == [] and certificate_answers == []

    # A certificate that fails verification is an answer: no retry, no wait.
    sleeps.clear()
    certificate_answers[:] = [ssl.SSLCertVerificationError("certificate verify failed")]
    assert monitor.check_tls("qantumlearn.academy", NOW).error is not None and sleeps == []


def test_the_record_states_the_days_to_the_r34_blocker_point(monkeypatch):
    # Design E23: the record adds the days to 2027-02-27, where R-34 becomes a release blocker (plan L604-606).
    _offline(monkeypatch)

    report = monitor.build_report("qantumlearn.academy", ["qantumlearn.academy"], 60, 21, NOW)

    # 2026-10-30 12:00 UTC to 2027-02-27 00:00 UTC: 119 whole days.
    assert (report["r34_blocker_date"], report["days_to_r34_blocker"]) == ("2027-02-27", 119)
    assert "R-34 becomes a release blocker on 2027-02-27, in 119 days." in monitor.summary_markdown(report)
