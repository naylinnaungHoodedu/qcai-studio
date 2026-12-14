# Advisory exceptions of the pip-audit gate

The `api-and-evaluation` job fails on any known Python advisory (`pip-audit` over `apps/api/requirements.txt` and
`apps/api/requirements-dev.txt`, and the SBOM run over the hashed lock). An advisory may be ignored only when it is
listed in `apps/api/audit-exceptions.json`, and only while every condition below holds.

## Current exceptions

None. `apps/api/audit-exceptions.json` lists no entry and no reachability record, and neither pip-audit run passes
`--ignore-vuln`. P2-12-D-46 (below) was the only exception so far; it ended before its expiry.

## P2-12-D-46: four orjson 3.13.0 advisories (ended)

| Advisory | Aliases | Affected code |
| --- | --- | --- |
| PYSEC-2026-4403 | CVE-2026-111182, GHSA-8w9h-qcf8-jg86 | `orjson.loads`: a key-cache hash collision assigns a value to the wrong field |
| PYSEC-2026-4404 | CVE-2026-111186, GHSA-gxwc-9pfr-x84p | `orjson.dumps`: compact list or tuple serialization overflows the output buffer |
| PYSEC-2026-4405 | CVE-2026-111189, GHSA-xx49-6mph-j9xm | `orjson.loads`: a released `memoryview` is read after free |
| PYSEC-2026-4406 | CVE-2026-120506, GHSA-x24x-6cph-g679 | `orjson.dumps`: nested arrays write `]` past the output buffer |

All four affect `orjson==3.13.0`, then the lock's pin, and were published on 2026-12-08 and 2026-12-10 with no fixed
release; PYSEC-2026-4403 affects every release from 2.0.10 to 3.13.0, so no pin avoided it. The owner approved a
two-week exception, recorded 2026-12-10 and expiring 2026-12-24 at 00:00 UTC (`expires` exclusive). orjson was
installed only because `langgraph-sdk` (pinned, never imported) required it, and so did `langsmith` on CPython, a
dependency of `langchain-core`, which `langchain-text-splitters` needed. The argument that no API path reached it was an
import scan of the API image and scripts plus a test-suite guard that made `orjson.dumps` and `orjson.loads` raise.

**How it ended.** By the decision's third route, removing orjson from the runtime tree, before the expiry:

- The API used one thing of the LangChain family: `RecursiveCharacterTextSplitter(chunk_size, chunk_overlap)` in
  `app/services/spans.py` and the frozen AC-2-5 search (`app/services/retrieval_legacy_p1.py`). It is now
  `app/services/text_splitter.py`, langchain-text-splitters 1.1.2's code with the options the API uses fixed and the
  package's MIT notice kept. `scripts/record_text_splitter_fixture.py --record` split every text the API splits (the
  section bodies of every source document and of the authored item, 322 inputs at 700/120) and 304 synthetic cases with
  the package and with the copy, and wrote `apps/api/tests/data/text_splitter_langchain_1_1_2.json` only because every
  chunk of all 626 agreed (on CPython 3.13 with the lock's packages, and again on 3.14). `test_text_splitter.py`
  compares the copy with that fixture, and the check fails on a record that is not whole (no cases, no synthetic group,
  a source without its cases) or that names other sources than the corpus (a document absent from disk, a source never
  recorded); while a configured document is missing from disk `--record` refuses and the check fails, whatever the
  record names. The config packages are unchanged: their `span_identity.splitter` block names
  the algorithm (langchain-text-splitters 1.1.2, `RecursiveCharacterTextSplitter`), and `spans.check_library_versions`
  compares it with what the vendored module declares it reproduces, so span ids do not move.
- `apps/api/requirements.txt` drops `langchain`, `langchain-openai`, `langchain-core` (pinned directly: it alone would
  have kept `langsmith` and orjson), `langchain-text-splitters` and `langgraph-sdk`, and holds `websockets` at the lock's
  16.1.1, which `langgraph-sdk` had capped below 17: uvicorn serves the Arena socket with it, and moving it is a change of
  its own.
- `apps/api/requirements.lock` is the `requirements-lock` artifact of CI run 49283966205 (at `a227b13`), byte for byte:
  sha256 `1b40b5501dc431559fbebc19ecc927711e66d4cf442696259aa76ef8cb4c0a16`. It moves from 97 to 73 packages. Removed:
  `distro`, `jsonpatch`, `jsonpointer`, `langchain`, `langchain-core`, `langchain-openai`, `langchain-protocol`,
  `langchain-text-splitters`, `langgraph`, `langgraph-checkpoint`, `langgraph-prebuilt`, `langgraph-sdk`, `langsmith`,
  `openai`, `orjson`, `ormsgpack`, `regex`, `requests-toolbelt`, `tenacity`, `tiktoken`, `tqdm`, `uuid-utils`, `xxhash`
  and `zstandard`. None added. Changed, because the generator resolves every unpinned version afresh: `cryptography`
  51.0.0 to 51.0.1, `google-auth` 2.63.2 to 2.63.5, `httpcore2` and `httpx2` 2.17.0 to 2.18.1, `idna` 3.20 to 3.22,
  `opentelemetry-api` 1.45.3 to 1.46.1, `pg8000` 1.31.7 to 1.31.8 and `uvloop` 0.23.0 to 0.24.0.
- The four entries, the orjson reachability record and the `--ignore-vuln` flags of both pip-audit runs are gone. The
  test-suite guard has nothing left to keep true, so neither conftest installs it; `apps/api/tests/advisory_guard.py`
  stays as a module with no declarations, because the Phase 8 shared test baseline pins every module of that directory
  and its helper drops declarations, never a module.

**What keeps it ended.** pip-audit itself: orjson cannot come back into the lock while the advisories are unfixed
without failing the gate. `test_audit_exceptions.py` also requires that the lock and `requirements.txt` hold no
orjson, `langsmith` or LangChain package, that the API image's code and the scripts import none (the fixture
recorder's `--record` mode, which imports the package where it is still installed, is the one reference), and that a
clean interpreter which imports the application and every `app.workers` module, starts it, serves `/health`, splits
text and runs the retention and ledger jobs loads no `langsmith`, `langgraph` or LangChain module.

## What an exception needs

- An owner-approved, dated record. An entry names one advisory of one pinned package version with no fixed release,
  the date it was recorded and the date it expires, at most `max_window_days` (14) apart; a renewal is a new dated
  record, never an edit of the expiry alone.
- A reachability record for the package: why it is installed, why no API path reaches the affected code, the imports
  and names that would reach it, and a runtime guard of its own that fails any test reaching that code.
- `scripts/check_audit_exceptions.py --check`, which runs in `api-and-evaluation` before both pip-audit runs. It fails
  when an entry has expired, when its window exceeds `max_window_days`, when its version is not a nonempty string or
  its package is not the lock's pin at that version (a package the lock does not pin included), when the reachability
  record stops forbidding the package itself, when a module under `apps/api/app`,
  `apps/api/alembic`, `scripts` or `evaluation` (tests excluded) imports a module or names an attribute the record
  forbids (relative imports and `import_module`/`__import__` calls with a literal name included), or when a pip-audit
  invocation (`pip-audit` or `python -m pip_audit`, anywhere in a command, across backslash continuations) ignores
  anything but exactly the entries, abbreviates `--ignore-vuln`, cannot be parsed, or ignores anything outside
  `api-and-evaluation`. With no entry, any `--ignore-vuln` fails it.
- `apps/api/tests/test_audit_exceptions.py` holds a planted-break control for each check, exercised on a planted copy
  of the P2-12-D-46 record.
