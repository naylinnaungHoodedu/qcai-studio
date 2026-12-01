"""Deploy one commit's image to Cloud Run by digest and pin traffic to that revision (plan task 1.9, AC-1-7).

Without --execute this only prints the plan; it may still resolve the digest, which is a read. With --execute
it makes Cloud Run writes, which need the Platform Owner's approval and a D-05 release approval.

1. resolve <registry>/<service>:<commit> to its digest (or take --digest);
2. gcloud run deploy <service> --image <registry>/<service>@sha256:... --no-traffic --tag c-<commit[:12]>;
3. check that the new revision's tagged URL reports the commit on /health (--no-pin stops here, for checks on
   the tagged URL before any traffic moves);
4. gcloud run services update-traffic <service> --to-revisions <revision>=100: a named revision, so traffic
   no longer follows "latest";
5. then run scripts/deployment_record.py --commit <commit> --backup-id <backup id> --write deploy/records (the Cloud SQL
   backup taken immediately before, FREEZE.md; a record without one fails) and commit that record by PR.

Rollback: gcloud run services update-traffic <service> --to-revisions <previous revision>=100
(infra/cloudrun/deployment.md).

Repoint after a restore (Phase 11 design E21; infra/cloudrun/disaster-recovery.md): --update-env
CLOUD_SQL_CONNECTION_NAME=<project>:<region>:<instance> redeploys the serving commit's digest with that one environment
variable changed (gcloud --update-env-vars), under its own tag c-<commit[:12]>-r<6 hex of the connection name>, so the
repointed revision never shares the serving revision's tag (whether gcloud would move an existing tag is INFERRED).
CLOUD_SQL_CONNECTION_NAME is the only key it accepts. As for every deploy, without --execute it only prints the plan.

Run: python scripts/deploy_by_digest.py --service qcai-api --commit <40-char commit> [--execute]
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deployment_record import COMMIT_PATTERN, DEFAULT_PROJECT, DEFAULT_REGION, fetch_health  # noqa: E402

REGISTRY = "us-central1-docker.pkg.dev/{project}/qcai-repo"
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
# NAME=secret:version: the secret's name and version, never its value (P1-D-07 onward: GUEST_TOKEN_SECRET).
SECRET_BINDING_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*=[a-z][a-z0-9-]*:(latest|[0-9]+)")
# --update-env (the disaster-recovery repoint, design E21): an allow-list of exactly one key, a plain variable that names
# the Cloud SQL instance the API's connector reaches (app/core/db.py). A value is <project>:<region>:<instance>.
UPDATE_ENV_KEYS = ("CLOUD_SQL_CONNECTION_NAME",)
CONNECTION_NAME_PATTERN = re.compile(r"[a-z][a-z0-9-]{4,61}[a-z0-9]:[a-z]+-[a-z]+[0-9]:[a-z][a-z0-9-]{0,96}[a-z0-9]")


def _gcloud(arguments: list[str]) -> str:
    completed = subprocess.run(
        [shutil.which("gcloud") or "gcloud", *arguments], capture_output=True, text=True, timeout=600, check=True
    )
    return completed.stdout


def resolve_digest(image: str, commit: str, project: str) -> str:
    output = _gcloud(["artifacts", "docker", "images", "describe", f"{image}:{commit}", "--project", project, "--format=value(image_summary.digest)"])
    digest = output.strip()
    if not DIGEST_PATTERN.fullmatch(digest):
        raise RuntimeError(f"{image}:{commit} did not resolve to a digest (got {digest!r})")
    return digest


def revision_tag(commit: str) -> str:
    return f"c-{commit[:12]}"


def repoint_tag(commit: str, connection_name: str) -> str:
    """The repointed revision's own tag: the commit's tag plus a suffix derived from the instance it now reaches."""
    return f"{revision_tag(commit)}-r{hashlib.sha256(connection_name.encode('utf-8')).hexdigest()[:6]}"


def parse_update_env(values: list[str]) -> tuple[tuple[str, str], ...]:
    """NAME=VALUE pairs for --update-env: only the keys of UPDATE_ENV_KEYS, each at most once, each a valid value."""
    pairs: list[tuple[str, str]] = []
    for value in values:
        name, separator, setting = value.partition("=")
        if not separator or name not in UPDATE_ENV_KEYS:
            raise ValueError(f"--update-env accepts only {', '.join(UPDATE_ENV_KEYS)}=<value>")
        if any(name == seen for seen, _ in pairs):
            raise ValueError(f"--update-env names {name} more than once")
        if not CONNECTION_NAME_PATTERN.fullmatch(setting):
            raise ValueError(f"--update-env {name} must be <project>:<region>:<instance>")
        pairs.append((name, setting))
    return tuple(pairs)


def deploy_command(
    service: str, image: str, digest: str, commit: str, project: str, region: str, secrets: tuple[str, ...] = (),
    env_vars: tuple[tuple[str, str], ...] = (), tag: str | None = None,
) -> list[str]:
    bindings = ["--update-secrets", ",".join(secrets)] if secrets else []
    variables = ["--update-env-vars", ",".join(f"{name}={value}" for name, value in env_vars)] if env_vars else []
    return [
        "run", "deploy", service,
        "--image", f"{image}@{digest}",
        "--project", project,
        "--region", region,
        "--no-traffic",
        "--tag", tag or revision_tag(commit),
        *bindings,
        *variables,
        "--quiet",
    ]


def pin_command(service: str, revision: str, project: str, region: str) -> list[str]:
    return ["run", "services", "update-traffic", service, "--to-revisions", f"{revision}=100", "--project", project, "--region", region, "--quiet"]


def tagged_revision(service_description: dict, tag: str) -> tuple[str, str]:
    """The revision and URL that carry `tag`, from `gcloud run services describe --format=json`."""
    for route in service_description.get("status", {}).get("traffic", []):
        if route.get("tag") == tag and route.get("revisionName") and route.get("url"):
            return route["revisionName"], route["url"]
    raise RuntimeError(f"no revision carries the tag {tag}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--service", required=True, choices=["qcai-api", "qcai-frontend"])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--digest", help="sha256:..., if already known (else resolved from the commit tag)")
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--update-secret", action="append", default=[], help="NAME=secret:version to bind on the new revision (repeatable)")
    parser.add_argument("--update-env", action="append", default=[],
                        help="CLOUD_SQL_CONNECTION_NAME=<project>:<region>:<instance>: repoint to a restored instance (the only key)")
    parser.add_argument("--no-pin", action="store_true", help="stop after the /health check, with no traffic moved")
    parser.add_argument("--execute", action="store_true", help="make the Cloud Run writes (needs owner and D-05 approval)")
    args = parser.parse_args(argv)
    if not COMMIT_PATTERN.fullmatch(args.commit):
        parser.error("--commit must be a full 40-character commit")
    if args.digest and not DIGEST_PATTERN.fullmatch(args.digest):
        parser.error("--digest must be sha256:<64 hex>; a tag is never deployed")
    if any(not SECRET_BINDING_PATTERN.fullmatch(binding) for binding in args.update_secret):
        parser.error("--update-secret must be NAME=secret:version; a secret value never goes on the command line")
    try:
        env_vars = parse_update_env(args.update_env)
    except ValueError as exc:
        parser.error(str(exc))

    image = f"{REGISTRY.format(project=args.project)}/{args.service}"
    digest = args.digest or resolve_digest(image, args.commit, args.project)
    tag = repoint_tag(args.commit, env_vars[0][1]) if env_vars else revision_tag(args.commit)
    deploy = deploy_command(args.service, image, digest, args.commit, args.project, args.region, tuple(args.update_secret), env_vars, tag)
    print("1. digest:", f"{image}@{digest}")
    print("2. deploy without traffic: gcloud", " ".join(deploy))
    print(f"3. check /health on the {tag} tagged URL reports {args.commit}")
    print("4. pin traffic: gcloud", " ".join(pin_command(args.service, "<new revision>", args.project, args.region)))
    print(f"5. record: python scripts/deployment_record.py --commit {args.commit} --backup-id <backup id> --write deploy/records")
    if not args.execute:
        print("Plan only. Nothing was changed; rerun with --execute to deploy.")
        return 0

    _gcloud(deploy)
    description = json.loads(
        _gcloud(["run", "services", "describe", args.service, "--project", args.project, "--region", args.region, "--format=json(status.traffic)"])
    )
    revision, tagged_url = tagged_revision(description, tag)
    reported = fetch_health(tagged_url).get("commit")
    if reported != args.commit:
        print(f"Stopped before any traffic moved: {tagged_url}/health reports {reported!r}, not {args.commit}.", file=sys.stderr)
        return 1
    if args.no_pin:
        print(f"{args.service}: {revision} is up at {tagged_url} with no traffic. To move traffic: gcloud", " ".join(pin_command(args.service, revision, args.project, args.region)))
        return 0
    _gcloud(pin_command(args.service, revision, args.project, args.region))
    print(f"{args.service}: 100% of traffic now on {revision} ({image}@{digest}). Next: step 5.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
