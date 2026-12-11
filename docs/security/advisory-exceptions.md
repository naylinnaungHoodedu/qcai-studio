# Advisory exceptions of the pip-audit gate

The `api-and-evaluation` job fails on any known Python advisory (`pip-audit` over `apps/api/requirements.txt` and
`apps/api/requirements-dev.txt`, and the SBOM run over the hashed lock). An advisory may be ignored only when it is
listed in `apps/api/audit-exceptions.json`, and only while every condition below holds. P2-12-D-46 (owner-approved on
2026-12-10, two weeks) is the only exception so far.

## The current exception (P2-12-D-46)

| Advisory | Aliases | Affected code |
| --- | --- | --- |
| PYSEC-2026-4403 | CVE-2026-111182, GHSA-8w9h-qcf8-jg86 | `orjson.loads`: a key-cache hash collision assigns a value to the wrong field |
| PYSEC-2026-4404 | CVE-2026-111186, GHSA-gxwc-9pfr-x84p | `orjson.dumps`: compact list or tuple serialization overflows the output buffer |
| PYSEC-2026-4405 | CVE-2026-111189, GHSA-xx49-6mph-j9xm | `orjson.loads`: a released `memoryview` is read after free |
| PYSEC-2026-4406 | CVE-2026-120506, GHSA-x24x-6cph-g679 | `orjson.dumps`: nested arrays write `]` past the output buffer |

All four affect `orjson==3.13.0`, the lock's pin, and were published on 2026-12-08 and 2026-12-10 with no fixed
release. PYSEC-2026-4403 affects every release from 2.0.10 to 3.13.0, so no pin avoids it. Recorded 2026-12-10,
expiring 2026-12-24 at 00:00 UTC: `expires` is exclusive, so the grant covers the 14 UTC dates 2026-12-10 to
2026-12-23 and the check fails from 2026-12-24.

**Why orjson is installed.** `langgraph-sdk` (pinned in `requirements.txt`, never imported) requires it, and so does
`langsmith` on CPython, a dependency of `langchain-core`, which `langchain-text-splitters` needs.

**Why no API path reaches it.** The API imports only `langchain_text_splitters` from the LangChain family.
`fastapi.responses` imports orjson optionally and calls it only inside `ORJSONResponse`, which the API never uses.
`langsmith` calls orjson from its client through its shared JSON encoder: in tracing, and also in dataset and example
operations (`langsmith/client.py` and `langsmith/_internal/_serde.py` in the pinned 0.16.6 wheel). So the claim does
not rest on tracing being off. The API and its jobs never import `langsmith` (the import scan below), and a clean
interpreter that starts the application, serves `/health`, splits text and runs the retention and ledger jobs loads no
`langsmith` module and records no orjson call. That no Cloud Run service or job sets a LangSmith or LangChain tracing
variable (environment variable names read on 2026-12-10, values not read) is one further piece of evidence only.
`langgraph-sdk` is never imported.

## What keeps the argument true

- `scripts/check_audit_exceptions.py --check` runs in `api-and-evaluation` before both pip-audit runs. It fails when an
  entry has expired, when its window from `recorded` to `expires` exceeds `max_window_days` (14, the approved two
  weeks), when its package is no longer the lock's pin at its version, when the reachability record stops forbidding
  the package itself, when a module under `apps/api/app`, `apps/api/alembic`, `scripts` or `evaluation` (tests
  excluded) imports `orjson` or any `langchain*`, `langgraph*` or `langsmith*` module other than
  `langchain_text_splitters`, or names `ORJSONResponse` (relative imports and `import_module`/`__import__` calls with a
  literal name included), or when a pip-audit invocation (`pip-audit` or `python -m pip_audit`, anywhere in a command,
  across backslash continuations) ignores anything but exactly the entries, abbreviates `--ignore-vuln`, cannot be
  parsed, or ignores anything outside `api-and-evaluation`.
- `apps/api/tests/advisory_guard.py`, installed by both `conftest.py` files (`apps/api/tests` and `evaluation/tests`)
  before the application is imported, makes `orjson.dumps` and `orjson.loads` raise and rebinds the copies that modules
  loaded earlier already hold (langsmith's pytest plugin loads `langsmith._internal._orjson` before any conftest). An
  autouse fixture in each conftest fails any test that reaches them, even when the code under test caught the error.
  A call recorded outside a test (collection, the conftest's application start-up, a teardown) fails the next test's
  setup, and one after the last test fails the session (a `pytest_sessionfinish` hook in each conftest); nothing
  recorded is discarded. The whole API and evaluation suites are the evidence.
- `test_audit_exceptions.py` also runs a clean interpreter that installs the guard before the first application import,
  imports the application and every `app.workers` module, starts the application, serves `/health`, splits text and
  runs the retention and ledger verification jobs on a scratch database. It requires zero recorded orjson calls, and
  that no `langsmith`, `langgraph` or LangChain module other than `langchain_text_splitters` and its `langchain_core`
  dependency is loaded, which covers imports whose name is computed at run time. Controls require a failure when a call
  is planted at start-up in that interpreter, and at collection and after the last test in nested pytest runs.
- `apps/api/tests/test_audit_exceptions.py` holds a planted-break control for each check and for the guard.

## When it ends

The exception ends on the first of: an orjson release that fixes the four advisories (refresh the lock, then remove
the entries and the flags in one PR; the checker fails a stale entry once the lock moves), the expiry on 2026-12-24
(CI then fails until the owner re-records it or the dependency is removed), or the removal of orjson from the runtime
tree (vendoring the text splitter and dropping the unused `langchain`, `langchain-openai` and `langgraph-sdk` pins).
A renewal is a new dated record approved by the owner, never an edit of the expiry alone.
