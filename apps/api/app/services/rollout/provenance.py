"""Validate supplied build evidence without importing the process-capable deployment tools."""

import re


# The Phase 11 recorder is the authority for this result grammar. A differential test pins the
# grammar, including problem order, while keeping the stage planner free of process imports.
PROVENANCE_RESULT_KEYS = frozenset({
    "digest", "commit", "verification", "refusal_reason", "binding", "owner_exception", "signature", "builder", "source",
})
VERIFICATIONS = ("fields_verified", "refused")
BINDINGS = ("bound", "unbound_owner_exception")
REFUSAL_REASONS = (
    "missing_provenance", "unknown_shape", "wrong_builder", "wrong_repository", "wrong_branch", "wrong_commit", "archive_source",
)
SIGNATURE_NOT_VERIFIED = "not_verified_od3"
BINDING_UNVERIFIED_NOTE = "commit binding unverified"
RECORD_KINDS = ("deployment", "refused_attempt")
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
RESULT_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
OWNER_EXCEPTION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]{0,79}")
BUILDERS = ("https://cloudbuild.googleapis.com/GoogleHostedWorker@v0.3", "https://cloudbuild.googleapis.com/GoogleHostedWorker")
SOURCE_BRANCH = "main"


def provenance_result_problems(result: object) -> list[str]:
    """Return the recorder's diagnostics for a decoded JSON result, in recorder order."""
    if not isinstance(result, dict):
        return ["not a JSON object"]
    if set(result) != PROVENANCE_RESULT_KEYS:
        if not all(isinstance(key, str) for key in result):
            return ["not a JSON object"]
        return [f"keys {sorted(set(result) ^ PROVENANCE_RESULT_KEYS)} differ from the provenance result contract"]
    problems = []
    if not isinstance(result["digest"], str) or not RESULT_DIGEST_PATTERN.fullmatch(result["digest"]):
        problems.append("digest is not sha256:<64 hex>")
    if not isinstance(result["commit"], str) or not COMMIT_PATTERN.fullmatch(result["commit"]):
        problems.append("commit is not a full 40-character commit")
    if result["signature"] != SIGNATURE_NOT_VERIFIED:
        problems.append(f"signature is not {SIGNATURE_NOT_VERIFIED!r} (signatures are not verified while OD-3 is open)")
    if result["verification"] == "refused":
        if result["refusal_reason"] not in REFUSAL_REASONS:
            problems.append("a refused result names no known refusal_reason")
        if result["binding"] is not None or result["owner_exception"] is not None:
            problems.append("a refused result has no binding and no owner_exception")
    elif result["verification"] == "fields_verified":
        if result["refusal_reason"] is not None:
            problems.append("a verified result has no refusal_reason")
        if result["binding"] not in BINDINGS:
            problems.append("a verified result names no known binding")
        exception = result["owner_exception"]
        if result["binding"] == "unbound_owner_exception":
            if not isinstance(exception, str) or not OWNER_EXCEPTION_PATTERN.fullmatch(exception):
                problems.append("binding unbound_owner_exception needs an owner_exception reference matching the pattern")
        elif exception is not None:
            problems.append("an owner_exception goes with binding unbound_owner_exception, and only with it")
    else:
        problems.append("verification is neither fields_verified nor refused")
    if result["builder"] is not None and not isinstance(result["builder"], str):
        problems.append("builder is not a string")
    if result["source"] is not None and not isinstance(result["source"], dict):
        problems.append("source is not an object")
    return problems


def stage_provenance_problems(result: object, *, record_kind: str, commit: str, digest: str, repository: str) -> list[str]:
    """Check one candidate against the trusted release inputs. Other stage gates run separately."""
    if record_kind != "deployment":
        return ["refused: candidate has no deployment record"]
    if provenance_result_problems(result):
        return ["refused: malformed provenance result"]
    if result["verification"] != "fields_verified" or result["binding"] != "bound":
        return ["refused: OD-3 / unbound provenance"]
    if result["commit"] != commit or result["digest"] != digest:
        return ["refused: provenance belongs to another commit or digest"]
    if result["builder"] not in BUILDERS:
        return ["refused: unrecognised provenance builder"]
    source = result["source"]
    if not isinstance(source, dict) or source.get("kind") != "git":
        return ["refused: missing bound git source"]
    if source.get("branch") != SOURCE_BRANCH or source.get("commit") != commit:
        return ["refused: provenance source differs from the candidate on main"]
    # v0.1 and trigger v1 carry a bare git URI. Standard v1 also permits a branch suffix.
    uri = source.get("uri")
    if not isinstance(uri, str) or not uri.startswith("git+"):
        return ["refused: provenance source is not the release repository"]
    named = uri.removeprefix("git+").removesuffix(f"@refs/heads/{SOURCE_BRANCH}").removesuffix(".git")
    if not repository or named != repository:
        return ["refused: provenance source is not the release repository"]
    return []
