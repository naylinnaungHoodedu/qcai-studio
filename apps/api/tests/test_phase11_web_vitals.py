"""Phase 11 slice 11-A: web-vitals ingest, the nearest-rank p75 and the budget route (Phase 11 design E6b-d; build plan C9).

AC-11-1 is judged per metric (CLS, LCP, INP) and form factor by the nearest-rank p75 of one deployed build's samples over
a rolling window (package v9 operations.vitals). These tests prove the repository mechanism on synthetic rows: a
scripted client cannot cheaply write false evidence (strict names, bounds, builds, route templates, one row per metric
id, no User-Agent and no raw path stored), legacy samples are stored as templates and never counted, and the budget's
p75 is the nearest-rank value (not the legacy summary's rounded _p75), over the window, the build and the minimum sample
count. The anonymous budget route is rate limited per client address and its reads are bounded. Production evidence (14
days of RUM on the exit build) is not here: it is a deferred item recorded in the Phase 11 spec. They run on SQLite and
on both PostgreSQL drivers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
import threading
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import sessionmaker

from app.api.routes import analytics
from app.core.config import Settings, get_settings
from app.core.config_package import get_config_package
from app.core.db import Base, SessionLocal, get_db
from app.core.rate_limit import limiter
from app.db_models import PublicWebVital
from app.main import app
from app.schemas import VITAL_BOUNDS, VITAL_NAMES
from app.services.v3.metrics import nearest_rank
from app.services.web_vitals_routes import ROUTE_TEMPLATES, nearest_rank_index, nearest_rank_p75, template_for_path

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_APP = REPO_ROOT / "apps" / "frontend" / "src" / "app"
TRUSTED_ORIGIN = "http://localhost:3000"
PREFIX = "p11wv-"
BUDGET = "/analytics/public-web-vitals/budget"
SUMMARY = "/analytics/public-web-vitals/summary"
VITALS = "/analytics/public-web-vitals"


@pytest.fixture
def client():
    yield TestClient(app)
    with SessionLocal() as db:
        db.execute(delete(PublicWebVital).where(PublicWebVital.metric_id.like(f"{PREFIX}%")))
        db.commit()


def _build() -> str:
    return uuid4().hex + uuid4().hex[:8]


def _source() -> dict[str, str]:
    # A distinct client address keeps the per-address rate limit of separate tests apart.
    return {"origin": TRUSTED_ORIGIN, "x-forwarded-for": f"198.51.100.{uuid4().int % 250 + 1}"}


def _strict(**overrides) -> dict:
    return {"metric_id": f"{PREFIX}{uuid4()}", "metric_name": "LCP", "value": 1800.0, "rating": "good", "navigation_type": "navigate",
            "build_sha": _build(), "form_factor": "desktop", "route": "/lessons/[slug]", **overrides}


def _legacy(**overrides) -> dict:
    return {"metric_id": f"{PREFIX}{uuid4()}", "metric_name": "LCP", "path": "/support", "value": 1800.0, "rating": "good", **overrides}


def _rows(build: str | None, metric: str, form: str | None, values: list[float], *, days_ago: float = 0.05, spread_days: int = 1,
          route: str = "/lessons/[slug]", path: str | None = None) -> None:
    """Insert samples directly, dated inside the window (spread over spread_days days ending days_ago ago)."""
    now = datetime.now(UTC)
    with SessionLocal() as db:
        for index, value in enumerate(values):
            created = now - timedelta(days=days_ago + index % spread_days)
            db.add(PublicWebVital(metric_id=f"{PREFIX}{uuid4()}", metric_name=metric, path=path or route, route=route, build_sha=build,
                                  form_factor=form, value=value, rating="good", created_at=created))
        db.commit()


def _full_window(build: str, *, count: int = 200, value: dict | None = None, mobile_cls: float | None = None, days: int = 14) -> None:
    """count samples per metric and form factor, spread over the last `days` days of the window (all 14 by default)."""
    value = value or {"CLS": 0.05, "LCP": 1800.0, "INP": 120.0}
    for metric in ("CLS", "LCP", "INP"):
        for form in ("desktop", "mobile"):
            sample = mobile_cls if (metric, form) == ("CLS", "mobile") and mobile_cls is not None else value[metric]
            _rows(build, metric, form, [sample] * count, spread_days=days)


def _budget(client: TestClient, build: str, **params) -> dict:
    # Each read from its own client address: the route's per-address limit is under test only where a test says so.
    response = client.get(BUDGET, params={"build": build, **params}, headers=_source())
    assert response.status_code == 200, response.text
    return response.json()


def _cell(budget: dict, metric: str, form: str) -> dict:
    return next(cell for cell in budget["cells"] if (cell["metric_name"], cell["form_factor"]) == (metric, form))


def test_vitals_post_rejects_fid_unknown_names_out_of_bound_values_bad_builds_and_non_template_routes(client):
    sha = _build()
    refused = [
        _strict(metric_name="FID"),
        _strict(metric_name="XYZ"),
        _strict(metric_name="CLS", value=10.01),
        _strict(metric_name="LCP", value=120000.5),
        _strict(metric_name="TTFB", value=1.0, delta=120001.0),
        _strict(build_sha=""),
        _strict(build_sha="unknown"),
        _strict(build_sha=sha[:39]),
        _strict(build_sha=sha.upper()),
        _strict(build_sha="ci-" + sha[:39]),
        _strict(form_factor="tablet"),
        _strict(route="/lessons/quantum-routing"),
        _strict(route="/not-a-page"),
        {key: value for key, value in _strict().items() if key != "form_factor"},
        {key: value for key, value in _strict().items() if key != "build_sha"},
        {**_legacy(), "route": "/support"},
        {key: value for key, value in _legacy().items() if key != "path"},
    ]
    for payload in refused:
        response = client.post(VITALS, json=payload, headers=_source())
        assert response.status_code == 422, (payload, response.text)
    accepted = [_strict(), _strict(build_sha="ci-" + sha, form_factor="mobile", metric_name="CLS", value=10.0),
                _strict(metric_name="INP", value=120000.0, route="/"), _strict(metric_name="fcp", value=0.0), _strict(metric_name="TTFB")]
    for payload in accepted:
        response = client.post(VITALS, json=payload, headers=_source())
        assert response.status_code == 200, (payload, response.text)
    with SessionLocal() as db:
        stored = {row.metric_id: row for row in db.scalars(select(PublicWebVital).where(PublicWebVital.metric_id.in_([p["metric_id"] for p in refused + accepted])))}
    assert set(stored) == {payload["metric_id"] for payload in accepted}
    first = stored[accepted[0]["metric_id"]]
    assert (first.build_sha, first.form_factor, first.route, first.path) == (accepted[0]["build_sha"], "desktop", "/lessons/[slug]", "/lessons/[slug]")
    # Every strict row stores its route template in path, never NULL: a pre-11-A image's summary, which sorts the stored
    # paths, keeps working over these rows after a digest rollback (deployment.md, the slice 11-A section).
    assert all(row.path is not None and row.path == row.route == payload["route"] for payload in accepted for row in [stored[payload["metric_id"]]])


def test_ingest_names_and_bounds_equal_package_v9():
    vitals = get_config_package().operations.vitals
    assert VITAL_NAMES == vitals.accepted_names and "FID" not in VITAL_NAMES
    assert {name: str(bound) for name, bound in VITAL_BOUNDS.items()} == {name: str(bound) for name, bound in vitals.bounds.items()}


def test_legacy_payload_is_stored_as_a_template_with_null_build_and_never_counted(client):
    build = _build()
    strict = [_strict(build_sha=build, metric_name="CLS", form_factor="mobile", value=value) for value in (0.01, 0.02, 0.03)]
    legacy = [_legacy(metric_name="CLS", path=path, value=9.0) for path in ("/lessons/quantum-routing", "/modules/", "/support?from=mail#top")]
    for payload in strict + legacy:
        assert client.post(VITALS, json=payload, headers=_source()).status_code == 200
    with SessionLocal() as db:
        rows = {row.metric_id: row for row in db.scalars(select(PublicWebVital).where(PublicWebVital.metric_id.in_([p["metric_id"] for p in legacy])))}
    stored = [(rows[p["metric_id"]].path, rows[p["metric_id"]].route, rows[p["metric_id"]].build_sha, rows[p["metric_id"]].form_factor) for p in legacy]
    assert stored == [("/lessons/[slug]", "/lessons/[slug]", None, None), ("/modules", "/modules", None, None), ("/support", "/support", None, None)]
    cell = _cell(_budget(client, build), "CLS", "mobile")
    # Only the three strict samples: the legacy values (9.0) would raise the p75 above them.
    assert (cell["sample_count"], cell["p75_value"]) == (3, 0.03)
    # An unmapped legacy path is rejected, not stored.
    unmapped = _legacy(path="/lessons/a/b/c")
    assert client.post(VITALS, json=unmapped, headers=_source()).status_code == 422
    with SessionLocal() as db:
        assert db.scalar(select(PublicWebVital.id).where(PublicWebVital.metric_id == unmapped["metric_id"])) is None


def test_legacy_payload_is_refused_under_reject(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "vitals_legacy_ingest", "reject")
    legacy = _legacy()
    refused = client.post(VITALS, json=legacy, headers=_source())
    assert refused.status_code == 422 and "VITALS_LEGACY_INGEST=reject" in refused.json()["detail"]
    assert client.post(VITALS, json=_strict(), headers=_source()).status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(PublicWebVital.id).where(PublicWebVital.metric_id == legacy["metric_id"])) is None


def test_no_arbitrary_path_appears_in_any_summary(client):
    build = _build()
    sentinel = f"sentinel-{uuid4().hex[:10]}"
    # Rows stored before Phase 11 carry raw paths (within the 30-day retention): one maps to a template, one to none.
    _rows(None, "LCP", None, [1500.0], route=None, path=f"/lessons/{sentinel}")
    _rows(None, "LCP", None, [1500.0], route=None, path=f"/{sentinel}/deep/path")
    _rows(build, "LCP", "desktop", [1500.0])
    assert client.post(VITALS, json=_legacy(path=f"/quiz/{sentinel}"), headers=_source()).status_code == 200
    summary = client.get(SUMMARY)
    budget = client.get(BUDGET, params={"build": build}, headers=_source())
    assert summary.status_code == budget.status_code == 200
    for response in (summary, budget):
        assert sentinel not in response.text
    body = summary.json()
    assert body["monitored_paths"] == body["monitored_routes"]
    assert set(body["monitored_routes"]) <= set(ROUTE_TEMPLATES) and {"/lessons/[slug]", "/quiz/[lessonSlug]"} <= set(body["monitored_routes"])


def test_two_concurrent_posts_with_one_metric_id_store_one_row(fresh_database_url, monkeypatch):
    # The per-address limit is not under test here, and its store is the session's shared test database (one SQLite
    # connection in memory), which two threads cannot write at once; the samples go to a fresh database of their own.
    monkeypatch.setattr(limiter, "enabled", False)
    engine = create_engine(fresh_database_url)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    both_in_flight = threading.Barrier(2, timeout=30)

    def database():
        db = sessions()
        both_in_flight.wait()   # neither request writes before both are in flight
        try:
            yield db
        finally:
            db.close()

    payload = _strict()
    results: list[int] = []

    def post() -> None:
        results.append(TestClient(app, raise_server_exceptions=False).post(VITALS, json=payload, headers=_source()).status_code)

    app.dependency_overrides[get_db] = database
    try:
        threads = [threading.Thread(target=post) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
    finally:
        app.dependency_overrides.pop(get_db, None)
    with sessions() as db:
        stored = db.scalars(select(PublicWebVital).where(PublicWebVital.metric_id == payload["metric_id"])).all()
    engine.dispose()
    assert results == [200, 200] and len(stored) == 1


def test_no_user_agent_is_stored(client):
    strict, legacy = _strict(), _legacy()
    for payload in (strict, legacy):
        response = client.post(VITALS, json=payload, headers={**_source(), "user-agent": "Mozilla/5.0 (sentinel-agent)"})
        assert response.status_code == 200
    with SessionLocal() as db:
        agents = db.scalars(select(PublicWebVital.user_agent).where(PublicWebVital.metric_id.in_([strict["metric_id"], legacy["metric_id"]]))).all()
    assert agents == [None, None]


def test_budget_p75_equals_nearest_rank_including_half_way_cases(client):
    # n = 7 and n = 15 are half-way cases for the legacy _p75 (0.75 (n - 1) = 4.5 and 10.5 round to even), which picks
    # a lower value than the nearest rank.
    for n in (1, 4, 7, 15, 203):
        build = _build()
        values = [float(value) for value in range(n, 0, -1)]
        _rows(build, "LCP", "mobile", values)
        cell = _cell(_budget(client, build), "LCP", "mobile")
        expected = sorted(values)[nearest_rank_index(n)]
        assert cell["sample_count"] == n
        assert cell["p75_value"] == expected == nearest_rank_p75(values) == nearest_rank([int(value) for value in values], 0.75), n
        if n in (7, 15):
            assert analytics._p75(values) < expected
    # No rounding before CLS is compared with 0.1: 0.0951 is within budget (it rounds to 0.1), 0.1 itself is not.
    for value, within in ((0.0951, True), (0.1, False)):
        build = _build()
        _rows(build, "CLS", "desktop", [value] * 200, spread_days=14)
        cell = _cell(_budget(client, build), "CLS", "desktop")
        assert (cell["p75_value"], cell["enough_samples"], cell["within_budget"]) == (value, True, within)


def test_budget_excludes_old_samples_other_builds_and_ci_builds(client):
    build = _build()
    _rows(build, "INP", "desktop", [100.0, 110.0])
    _rows(build, "INP", "desktop", [900.0], days_ago=20)            # outside the 14-day window
    _rows(_build(), "INP", "desktop", [900.0])                     # another build
    _rows("ci-" + build, "INP", "desktop", [900.0])                # the same commit's CI build
    _rows(None, "INP", "desktop", [900.0])                         # a legacy sample
    _rows("unknown", "INP", "desktop", [900.0])
    budget = _budget(client, build)
    assert (_cell(budget, "INP", "desktop")["sample_count"], _cell(budget, "INP", "desktop")["p75_value"]) == (2, 110.0)
    assert (budget["window_days"], budget["required_window_days"]) == (14, 14)
    wide = _budget(client, build, days=30)
    assert (_cell(wide, "INP", "desktop")["sample_count"], wide["passes"]) == (3, False)
    for bad in ("ci-" + build, "unknown", build[:39], build.upper(), build + "0"):
        assert client.get(BUDGET, params={"build": bad}, headers=_source()).status_code == 422, bad
    assert client.get(BUDGET, params={"build": build, "days": 31}, headers=_source()).status_code == 422


def test_budget_fails_below_the_minimum_sample_count(client):
    short = _build()
    _full_window(short, count=199)
    budget = _budget(client, short)
    assert budget["window_complete"] and not budget["passes"]
    assert all(cell["sample_count"] == 199 and not cell["enough_samples"] and not cell["within_budget"] for cell in budget["cells"])
    enough = _build()
    _full_window(enough, count=200)
    budget = _budget(client, enough)
    assert budget["passes"] and budget["days_with_samples"] == 14
    assert all(cell["enough_samples"] and cell["within_budget"] for cell in budget["cells"])
    assert all(len(cell["daily"]) == 14 for cell in budget["cells"])
    # A window shorter than the package's 14 days never passes, whatever its samples.
    assert not _budget(client, enough, days=7)["passes"]


def test_budget_fails_when_a_window_day_holds_no_sample(client):
    # Enough good samples everywhere, but only on 13 of the 14 days: not two weeks of evidence.
    build = _build()
    _full_window(build, count=260, days=13)
    budget = _budget(client, build)
    assert all(cell["enough_samples"] and cell["within_budget"] for cell in budget["cells"])
    assert (budget["days_with_samples"], budget["window_complete"], budget["passes"]) == (13, False, False)
    # A 13-day window holding every day of it is shorter than the package's 14 and never passes either.
    shorter = _budget(client, build, days=13)
    assert (shorter["days_with_samples"], shorter["window_complete"], shorter["passes"]) == (13, False, False)


def test_budget_fails_overall_when_only_mobile_breaches(client):
    build = _build()
    _full_window(build, mobile_cls=0.27)
    budget = _budget(client, build)
    assert not budget["passes"]
    failing = [(cell["metric_name"], cell["form_factor"]) for cell in budget["cells"] if not cell["within_budget"]]
    assert failing == [("CLS", "mobile")]
    assert _cell(budget, "CLS", "mobile")["p75_value"] == 0.27


def test_budget_reads_are_bounded_by_the_cells_and_days_that_hold_samples(client):
    # One grouped COUNT for every cell and day, then one OFFSET read per cell and per day that holds samples: here two
    # cells over three and two days of a 30-day window take 1 + 2 + 5 = 8 reads, not a COUNT and an OFFSET read per
    # cell and day (6 x 31 x 2 = 372). The daily series is still each day's own nearest-rank p75.
    build = _build()
    lcp = [1000.0, 1900.0, 1200.0, 2100.0, 1500.0, 2400.0]          # index % 3 picks the day: 0.05, 1.05, 2.05 days ago
    _rows(build, "LCP", "desktop", lcp, spread_days=3)
    _rows(build, "CLS", "mobile", [0.02, 0.08, 0.04, 0.06], spread_days=2)
    reads: list[str] = []

    def record(_connection, _cursor, statement, *_args) -> None:
        if "public_web_vitals" in statement:
            reads.append(statement)

    bound = SessionLocal.kw["bind"]
    event.listen(bound, "before_cursor_execute", record)
    try:
        budget = _budget(client, build, days=30)
    finally:
        event.remove(bound, "before_cursor_execute", record)
    assert len(reads) == 8, len(reads)
    window_start = datetime.fromisoformat(budget["window_start"])
    expected = {("LCP", "desktop"): {29: [1000.0, 2100.0], 28: [1900.0, 1500.0], 27: [1200.0, 2400.0]},
                ("CLS", "mobile"): {29: [0.02, 0.04], 28: [0.08, 0.06]}}
    for cell in budget["cells"]:
        days = expected.get((cell["metric_name"], cell["form_factor"]), {})
        assert [(datetime.fromisoformat(day["day_start"]), day["sample_count"], day["p75_value"]) for day in cell["daily"]] == [
            (window_start + timedelta(days=index), len(days[index]), nearest_rank_p75(days[index])) for index in sorted(days)], cell
        values = [value for day in days.values() for value in day]
        assert (cell["sample_count"], cell["p75_value"]) == (len(values), nearest_rank_p75(values) if values else None), cell
    assert budget["days_with_samples"] == 3


def test_budget_route_is_rate_limited_per_client_address(client, monkeypatch):
    # The route is anonymous: past PUBLIC_WEB_VITALS_BUDGET_RATE_LIMIT one address is refused (429) and another is not.
    monkeypatch.setattr(get_settings(), "public_web_vitals_budget_rate_limit", "2/minute")
    assert get_settings().public_web_vitals_budget_rate_limit == "2/minute"
    build = _build()
    address = {"x-forwarded-for": f"203.0.113.{uuid4().int % 250 + 1}"}
    assert [client.get(BUDGET, params={"build": build}, headers=address).status_code for _ in range(3)] == [200, 200, 429]
    assert client.get(BUDGET, params={"build": build}, headers={"x-forwarded-for": f"192.0.2.{uuid4().int % 250 + 1}"}).status_code == 200
    # The default bounds every deployed environment; it is a setting, not a code constant.
    assert Settings.model_fields["public_web_vitals_budget_rate_limit"].default == "30/minute"


def test_no_python_source_cites_an_unnumbered_phase11_row():
    # Scope fence 1 allows the unnumbered PD, DI and SC form (the phase, then "n") only in plans until rows are
    # numbered; a shipped source file must cite a real row or none (the pattern is built so this file does not match
    # itself).
    placeholder = re.compile(r"\b(?:PD|DI|SC)-11[A-Z]?-" + r"n\b")
    roots = [REPO_ROOT / "apps" / "api" / "app", REPO_ROOT / "apps" / "api" / "tests", REPO_ROOT / "apps" / "api" / "alembic",
             REPO_ROOT / "scripts", REPO_ROOT / "evaluation"]
    sources = [path for root in roots if root.is_dir() for path in root.rglob("*.py")]
    assert len(sources) > 100
    cited = sorted(str(path.relative_to(REPO_ROOT)) for path in sources if placeholder.search(path.read_text(encoding="utf-8")))
    assert cited == []


def _app_route(page: Path) -> str:
    parts = [part for part in page.parent.relative_to(FRONTEND_APP).parts if not (part.startswith("(") and part.endswith(")"))]
    return "/" + "/".join(parts)


def test_route_templates_match_the_frontend_app_routes():
    pages = sorted(FRONTEND_APP.rglob("page.tsx"))
    assert len(pages) > 20
    assert sorted(ROUTE_TEMPLATES) == sorted(_app_route(page) for page in pages)
    # The legacy mapper sends a raw path to its template, and the paths existing tests post (design E6b) are templates.
    assert {template_for_path(path) for path in ("/support", "/modules")} == {"/support", "/modules"}
    assert template_for_path("/simulations/subjects/finance/portfolio") == "/simulations/subjects/[subjectSlug]/[simulationSlug]"
    assert template_for_path("/modules/hardware-first") == "/modules/[slug]"
    assert template_for_path("/") == "/" and template_for_path("/lessons/x/y") is None and template_for_path("lessons") is None
    assert all(len(template) <= 64 for template in ROUTE_TEMPLATES)   # public_web_vitals.route is VARCHAR(64)


# --- Phase 11 slice 11-C (plan C5; PD-110): a repeated strict metric id keeps the greatest value -------------------------


def _stored(metric_id: str) -> list[tuple]:
    with SessionLocal() as db:
        return [tuple(row) for row in db.execute(select(PublicWebVital.value, PublicWebVital.delta, PublicWebVital.rating)
                                                 .where(PublicWebVital.metric_id == metric_id)).all()]


def _duplicate_events(caplog) -> list[dict]:
    return [record.json_fields for record in caplog.records
            if getattr(record, "json_fields", {}).get("event") == "vitals.duplicate_metric_id"]


def test_a_repeated_strict_id_keeps_the_greatest_value(client, caplog):
    caplog.set_level("INFO", logger=analytics.LOGGER.name)
    first = _strict(metric_name="CLS", value=0.05, delta=0.05, rating="good")
    for value, delta, rating in ((0.05, 0.05, "good"), (0.21, 0.16, "needs-improvement"), (0.3, 0.09, "poor")):
        response = client.post(VITALS, json={**first, "value": value, "delta": delta, "rating": rating}, headers=_source())
        assert (response.status_code, response.json()) == (200, {"status": "accepted"})
    assert _stored(first["metric_id"]) == [(0.3, 0.09, "poor")]
    # The same log event as a dropped duplicate, once per repeat, with no value in it.
    assert _duplicate_events(caplog) == [{"event": "vitals.duplicate_metric_id", "metric_name": "CLS"}] * 2


def test_a_smaller_or_equal_repeat_changes_nothing(client, caplog):
    caplog.set_level("INFO", logger=analytics.LOGGER.name)
    first = _strict(metric_name="INP", value=240.0, delta=240.0, rating="needs-improvement")
    assert client.post(VITALS, json=first, headers=_source()).status_code == 200
    for value, delta, rating in ((240.0, 0.0, "good"), (120.0, 0.0, "good")):
        response = client.post(VITALS, json={**first, "value": value, "delta": delta, "rating": rating}, headers=_source())
        assert (response.status_code, response.json()) == (200, {"status": "accepted"})
    assert _stored(first["metric_id"]) == [(240.0, 240.0, "needs-improvement")]
    assert len(_duplicate_events(caplog)) == 2


def test_a_repeat_with_another_build_route_form_or_metric_changes_nothing(client):
    first = _strict(metric_name="LCP", value=1800.0, delta=1800.0, rating="good")
    assert client.post(VITALS, json=first, headers=_source()).status_code == 200
    for change in ({"build_sha": _build()}, {"route": "/support"}, {"form_factor": "mobile"}, {"metric_name": "FCP"}):
        response = client.post(VITALS, json={**first, **change, "value": 3900.0, "delta": 2100.0, "rating": "poor"}, headers=_source())
        assert (response.status_code, response.json()) == (200, {"status": "accepted"}), change
        assert _stored(first["metric_id"]) == [(1800.0, 1800.0, "good")], change
    # Control: the same cell with a greater value is raised.
    assert client.post(VITALS, json={**first, "value": 3900.0, "delta": 2100.0, "rating": "poor"}, headers=_source()).status_code == 200
    assert _stored(first["metric_id"]) == [(3900.0, 2100.0, "poor")]


def test_a_legacy_repeat_is_dropped(client):
    first = _legacy(metric_name="CLS", value=0.02, delta=0.02, rating="good")
    assert client.post(VITALS, json=first, headers=_source()).status_code == 200
    response = client.post(VITALS, json={**first, "value": 0.4, "delta": 0.38, "rating": "poor"}, headers=_source())
    assert (response.status_code, response.json()) == (200, {"status": "accepted"})
    assert _stored(first["metric_id"]) == [(0.02, 0.02, "good")]
    # A strict sample that repeats a legacy row's id is not of its cell (its build is NULL): nothing changes either.
    strict = _strict(metric_id=first["metric_id"], metric_name="CLS", route="/support", value=0.5, delta=0.5, rating="poor")
    assert client.post(VITALS, json=strict, headers=_source()).status_code == 200
    assert _stored(first["metric_id"]) == [(0.02, 0.02, "good")]


def test_a_rotated_client_still_raises_the_value(client):
    # A scripted client that rotates its address (C4 captures the form factor once per document) cannot lower a value:
    # it can only raise one, and only with the random id of another page's sample in its own cell.
    first = _strict(metric_name="CLS", form_factor="mobile", value=0.01, delta=0.01, rating="good")
    assert client.post(VITALS, json=first, headers=_source()).status_code == 200
    assert client.post(VITALS, json={**first, "value": 0.12, "delta": 0.11, "rating": "needs-improvement"}, headers=_source()).status_code == 200
    assert client.post(VITALS, json={**first, "value": 0.0, "delta": 0.0, "rating": "good"}, headers=_source()).status_code == 200
    assert _stored(first["metric_id"]) == [(0.12, 0.11, "needs-improvement")]


def test_two_concurrent_repeats_leave_the_greatest(fresh_database_url, monkeypatch):
    # As test_two_concurrent_posts_with_one_metric_id_store_one_row: a fresh database, the limiter off, every request in
    # flight before any writes. The first sample is stored; three repeats then race, in either order the greatest stays.
    monkeypatch.setattr(limiter, "enabled", False)
    engine = create_engine(fresh_database_url)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    first = _strict(metric_name="INP", value=100.0, delta=100.0, rating="good")
    repeats = [{**first, "value": value, "delta": value - 100.0, "rating": rating}
               for value, rating in ((350.0, "needs-improvement"), (520.0, "poor"), (210.0, "needs-improvement"))]
    in_flight = threading.Barrier(len(repeats), timeout=30)
    waiting = {"barrier": False}

    def database():
        db = sessions()
        if waiting["barrier"]:
            in_flight.wait()
        try:
            yield db
        finally:
            db.close()

    results: list[int] = []

    def post(payload: dict) -> None:
        results.append(TestClient(app, raise_server_exceptions=False).post(VITALS, json=payload, headers=_source()).status_code)

    app.dependency_overrides[get_db] = database
    try:
        post(first)
        waiting["barrier"] = True
        threads = [threading.Thread(target=post, args=(payload,)) for payload in repeats]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
    finally:
        app.dependency_overrides.pop(get_db, None)
    with sessions() as db:
        stored = [tuple(row) for row in db.execute(select(PublicWebVital.value, PublicWebVital.delta, PublicWebVital.rating)
                                                   .where(PublicWebVital.metric_id == first["metric_id"])).all()]
    engine.dispose()
    assert results == [200] * 4 and stored == [(520.0, 420.0, "poor")]
