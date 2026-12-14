"""Retired: the test-suite guard of the P2-12-D-46 orjson exception. Not a test module, and it declares nothing.

From 2026-12-10 the pip-audit steps ignored four orjson 3.13.0 advisories (PYSEC-2026-4403 to PYSEC-2026-4406, in
orjson.loads and orjson.dumps) because no API path called orjson, and this module made those two functions raise in
every test so that the claim held for everything the suites ran. The exception ended before its 2026-12-24 expiry when
orjson left the API's runtime tree: the span splitter was vendored (app.services.text_splitter) and the LangChain pins
that brought langsmith and orjson were dropped, so apps/api/requirements.lock, which the image and every CI job install,
has no orjson, and apps/api/audit-exceptions.json lists no exception. Nothing is left for a guard to keep true, so the
conftests no longer install one.

The file stays, empty of declarations, because the Phase 8 shared test baseline pins every module of this directory and
scripts/refresh_test_baseline.py re-pins or drops declarations but never a whole module; its entry is now empty. Its
history is in docs/security/advisory-exceptions.md.
"""
